from __future__ import annotations

import json
import struct
from datetime import date
from pathlib import Path
from pickle import dumps as pickle_dumps
from pickle import loads as pickle_loads

import pytest

import fmsave
from fmsave import cli
from tests.fixtures.career import (
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_UID,
    PLAYER_A_PINDEX,
    PLAYER_A_UID,
    SOUTHPORT_TEAM,
    career_game_db,
)
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.test_fm27_experimental import BUILD, fm27_fragment

SCHEMA = 47
PREFERRED_ROLE_BUILD = "27.1.1+2511875"
CONVERSATION_END = bytes.fromhex("05 8c 0c 00 ff")
MADE_ON = packed_date(181, 2032)
DEADLINE = packed_date(210, 2032)


def promise_row(
    *,
    player: int = PLAYER_A_PINDEX + 1,
    manager: int = MANAGER_SELECTOR,
    team: int = NORTHBRIDGE_TEAM_A,
    kind: int = 1,
    role_code: int = 0,
    position_mask: int = 0,
    extended: bool = False,
) -> bytes:
    row = struct.pack(
        "<IH4s4sIIBIBIB2xII16x",
        31,
        10,
        MADE_ON,
        DEADLINE,
        player,
        manager,
        0,
        team,
        0,
        team,
        kind,
        role_code,
        position_mask,
    )
    if extended:
        return row[:5] + b"\x01" + bytes(range(16)) + row[6:]
    return row


def interaction_body(
    *rows: bytes,
    conversations: bool = True,
    claimed_count: int | None = None,
    suffix: bytes = b"",
) -> bytes:
    prefix = (
        struct.pack("<II", 2, 1) + CONVERSATION_END + bytes(16) + CONVERSATION_END
        if conversations
        else bytes(8)
    )
    count = len(rows) if claimed_count is None else claimed_count
    footer = struct.pack("<III4s", 0, 1, 987, MADE_ON)
    return prefix + struct.pack("<I", count) + b"".join(rows) + footer + suffix


def promises_path(
    tmp_path: Path,
    body: bytes,
    *,
    schema: int = SCHEMA,
    human_count: int = 1,
    build: str = BUILD,
) -> Path:
    humans = SectionFrame(
        "humans",
        section_body(".dat", 24, struct.pack("<HI", human_count, MANAGER_SELECTOR) + bytes(8)),
    )
    interaction = SectionFrame("interaction_manager", section_body(".dat", schema, body))
    return fm27_fragment(
        tmp_path,
        build=build,
        game_db=career_game_db()[8:],
        managed_club=("Northbridge", NORTHBRIDGE_UID),
        extra_sections=(humans, interaction),
    )


def open_fm27(path: Path) -> fmsave.Save:
    with pytest.warns(fmsave.UnknownBuildWarning):
        return fmsave.open(path)


def test_player_promises_keep_only_the_managed_clubs_human_promises(tmp_path: Path) -> None:
    path = promises_path(
        tmp_path,
        interaction_body(
            promise_row(manager=MANAGER_SELECTOR + 1),
            promise_row(team=SOUTHPORT_TEAM),
            promise_row(),
            promise_row(player=707, kind=93),
        ),
    )
    with open_fm27(path) as save:
        promises = save.player_promises()
        assert promises is save.player_promises()

    assert len(promises) == 2
    assert (promises[0].club_uid, promises[0].player_uid) == (NORTHBRIDGE_UID, PLAYER_A_UID)
    assert promises[0].made_on == date(2032, 6, 29)
    assert promises[0].deadline == date(2032, 7, 28)
    assert (promises[0].kind.label.name, promises[0].kind.raw) == ("PLAYING_TIME", 1)
    assert promises[1].player_uid is None
    assert (promises[1].kind.label.name, promises[1].kind.raw) == ("UNKNOWN", 93)


def test_mixed_promise_row_sizes_keep_following_rows_aligned(tmp_path: Path) -> None:
    path = promises_path(
        tmp_path,
        interaction_body(
            promise_row(),
            promise_row(extended=True, kind=93),
            promise_row(kind=19),
        ),
        human_count=2,
    )
    with open_fm27(path) as save:
        promises = save.player_promises()

    assert [(row.player_uid, row.kind.raw) for row in promises] == [
        (PLAYER_A_UID, 1),
        (PLAYER_A_UID, 93),
        (PLAYER_A_UID, 19),
    ]
    assert promises[1].made_on == date(2032, 6, 29)
    assert promises[1].deadline == date(2032, 7, 28)


@pytest.mark.parametrize("conversations", [False, True])
def test_empty_promise_list(tmp_path: Path, conversations: bool) -> None:
    path = promises_path(tmp_path, interaction_body(conversations=conversations))
    with open_fm27(path) as save:
        assert len(save.player_promises()) == 0


@pytest.mark.parametrize(
    "body",
    [
        interaction_body(promise_row(), claimed_count=2),
        interaction_body(promise_row(), suffix=b"x"),
        interaction_body(promise_row(extended=True)[:-16]),
    ],
)
def test_rejects_promise_rows_with_inconsistent_bounds(tmp_path: Path, body: bytes) -> None:
    path = promises_path(tmp_path, body)
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="promise list"):
        save.player_promises()


def test_refuses_unchecked_interaction_schema(tmp_path: Path) -> None:
    path = promises_path(tmp_path, interaction_body(), schema=49)
    with open_fm27(path) as save, pytest.raises(fmsave.UnsupportedGameError, match="promise"):
        save.player_promises()


@pytest.mark.parametrize("schema, checked", [(SCHEMA, True), (49, False)])
def test_validation_only_runs_supported_player_promises_schema(
    tmp_path: Path, schema: int, checked: bool
) -> None:
    path = promises_path(tmp_path, interaction_body(promise_row()), schema=schema)
    with open_fm27(path) as save:
        report = fmsave.validate_save(save)
    results = [
        (reader.status, reader.record_count)
        for reader in report.readers
        if reader.reader == "player_promises"
    ]
    assert results == ([("ok", 1)] if checked else [])


def test_exports_player_promises_for_managed_club(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = promises_path(
        tmp_path, interaction_body(promise_row(), promise_row(kind=208), promise_row(kind=93))
    )
    assert (
        cli.main(["export", str(path), "player-promises", "--managed-club", "--format", "json"])
        == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["player_uid"] == PLAYER_A_UID
    assert rows[0]["deadline"] == "2032-07-28"
    assert [(row["kind"], row["kind_code"]) for row in rows] == [
        ("playing_time", 1),
        ("preferred_position_and_role", 208),
        ("unknown", 93),
    ]


def test_export_names_preferred_position_and_role_and_keeps_unmapped_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = interaction_body(
        promise_row(kind=208, role_code=24, position_mask=16),
        promise_row(kind=208, role_code=45, position_mask=4096, extended=True),
        promise_row(kind=208, role_code=24, position_mask=4096),
        promise_row(kind=208, role_code=56, position_mask=4112),
        promise_row(kind=208),
        promise_row(kind=1, role_code=24, position_mask=16),
    )
    path = promises_path(tmp_path, body, build=PREFERRED_ROLE_BUILD)
    with open_fm27(path) as save:
        promises = save.player_promises()
    assert pickle_loads(pickle_dumps(promises)) == promises
    assert promises[0].position == fmsave.CodedValue(fmsave.TacticPosition.DEFENDER_CENTRE, 16)
    assert promises[1].position == fmsave.CodedValue(
        fmsave.TacticPosition.ATTACKING_MIDFIELDER_LEFT, 4096
    )

    assert (
        cli.main(["export", str(path), "player-promises", "--managed-club", "--format", "json"])
        == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert [
        (row["position"], row["position_code"], row["role"], row["role_code"]) for row in rows
    ] == [
        ("defender_centre", 16, "Ball-Playing Centre-Back", 24),
        ("attacking_midfielder_left", 4096, "Wide Forward", 45),
        ("attacking_midfielder_left", 4096, None, 24),
        ("unknown", 4112, None, 56),
        ("unknown", 0, None, 0),
        (None, None, None, None),
    ]


def test_preferred_promise_fields_require_the_evidenced_build(tmp_path: Path) -> None:
    body = interaction_body(promise_row(kind=208, role_code=24, position_mask=16))
    path = promises_path(tmp_path, body)
    with open_fm27(path) as save:
        (promise,) = save.player_promises()
    assert promise.kind.label is fmsave.PromiseKind.PREFERRED_POSITION_AND_ROLE
    assert (promise.position, promise.role, promise.role_code) == (None, None, None)


def test_player_promise_table_pickled_by_v0_16_restores_optional_fields() -> None:
    # Pickle protocol 4 output from fmsave v0.16.0 for a fictional one-row table.
    data = (
        b"\x80\x04\x95\xc2\x00\x00\x00\x00\x00\x00\x00\x8c\x0cfmsave.table\x94\x8c\x05T"
        b"able\x94\x93\x94\x8c\x16fmsave.models.promis"
        b"es\x94\x8c\rPlayerPromise\x94\x93\x94)\x81\x94]\x94(K\xaa"
        b"MT\x01\x8c\x14fmsave.models.common\x94\x8c\nC"
        b"odedValue\x94\x93\x94)\x81\x94]\x94(h\x03\x8c\x0bPromise"
        b"Kind\x94\x93\x94K\x01\x85\x94R\x94K\x01eb\x8c\x08datetime\x94\x8c"
        b"\x04date\x94\x93\x94C\x04\x07\xf0\x06\x1d\x94\x85\x94R\x94Neb\x85\x94h\x05\x86\x94R"
        b"\x94."
    )
    table = pickle_loads(data)
    assert isinstance(table, fmsave.Table)
    assert table.record_type is fmsave.PlayerPromise
    assert table.to_columns() == {
        "club_uid": [170],
        "player_uid": [340],
        "kind": ["playing_time"],
        "kind_code": [1],
        "made_on": [date(2032, 6, 29)],
        "deadline": [None],
        "position": [None],
        "position_code": [None],
        "role": [None],
        "role_code": [None],
    }


def test_no_human_manager_returns_no_promises(tmp_path: Path) -> None:
    path = promises_path(tmp_path, interaction_body(promise_row()), human_count=0)
    with open_fm27(path) as save:
        assert len(save.player_promises()) == 0


def test_rejects_an_ambiguous_promise_list(tmp_path: Path) -> None:
    # Both counted regions fit the footer when an embedded conversation marker is accepted.
    first = promise_row()[:50] + CONVERSATION_END + struct.pack("<I", 1)
    path = promises_path(tmp_path, interaction_body(first, promise_row()))
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="ambiguous"):
        save.player_promises()
