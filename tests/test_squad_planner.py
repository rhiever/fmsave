from __future__ import annotations

import json
import os
import struct
from contextlib import nullcontext
from pathlib import Path

import pytest

import fmsave
from fmsave import cli
from tests.fixtures.career import (
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_UID,
    PLAYER_A_PINDEX,
    PLAYER_A_UID,
    PLAYER_B_PINDEX,
    PLAYER_B_UID,
    PLAYER_C_PINDEX,
    PLAYER_C_UID,
    SOUTHPORT_TEAM,
    career_fragment,
    career_game_db,
    player_b_bytes,
)
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.fixtures.game_db import contract_bytes
from tests.test_fm27_experimental import BUILD, UNREGISTERED_BUILD, fm27_fragment

OWNER = 71
OWNER_UID = 8_001
NO_PLAYER = 812
SLOTS = 27
EMPTY = bytes(SLOTS)
FIRST = b"\x03\x1b"
NEXT = b"\x1b"
SCOUTING = bytes.fromhex("40000002 0f2d0764")
SCOUTING_PLACEHOLDER = packed_date(1, 1900)
LEAD = (
    b"\x07\x1e"
    + packed_date(125, 2032)
    + SCOUTING_PLACEHOLDER * 2
    + SCOUTING
    + struct.pack("<II", 200, 100)
    + bytes.fromhex("00000000 0500 01 02000000 01020004")
)
FOOTER = bytes(26) + b"\x33\x00\x01" + bytes(62) + SCOUTING_PLACEHOLDER * 2 + SCOUTING
STANDALONE_SCOUTING = FOOTER + bytes(20) + b"\x07" + packed_date(21, 2030)
OWNER_HEADER = struct.pack("<IIIB", OWNER - 1, OWNER_UID, OWNER_UID, 9)
SECOND_OWNER = 72
SECOND_OWNER_UID = 8_002
MULTIPLAYER_BUILD = "27.1.1+2511875"
FIRST_MULTIPLAYER_LEAD = (
    b"\x01\x1e"
    + packed_date(125, 2032)
    + packed_date(123, 2032)
    + packed_date(120, 2032)
    + bytes.fromhex("48010102 0f200364")
    + struct.pack("<II", 400, 200)
    + bytes.fromhex("00000000 0500 02 02000000 01020004")
)
MANAGER_TRAILER = (
    FOOTER + bytes(20) + b"\x07" + packed_date(31, 2032) + b"\x00\x01\xd8\x0e\xff\xff\xff\xff" * 2
)


def slots(*selectors: int, slot: int = 1) -> bytes:
    return (
        bytes(slot - 1)
        + struct.pack(f"<B{len(selectors)}I", len(selectors), *selectors)
        + bytes(SLOTS - slot)
    )


def group(primary: bytes = EMPTY, second: bytes = EMPTY, third: bytes = EMPTY) -> bytes:
    return FIRST + primary + NEXT + second + NEXT + third


def planner_path(
    tmp_path: Path,
    data: bytes,
    *,
    count: int = 1,
    selector: int = OWNER,
    game_db: bytes = OWNER_HEADER,
    game_db_schema: int = 4000,
    build: str = BUILD,
    schema: int = 24,
    managed_club: tuple[str, int] | None = ("Northbridge FC", 5001),
) -> Path:
    payload = struct.pack("<HI", count, selector) + bytes(8) + data
    return fm27_fragment(
        tmp_path,
        game_db=game_db,
        game_db_schema=game_db_schema,
        extra_sections=(SectionFrame("humans", section_body(".dat", schema, payload)),),
        build=build,
        managed_club=managed_club if managed_club is not None else ("Unemployed", 0xFFFFFFFF),
    )


def open_fm27(path: Path, *, strict: bool = False) -> fmsave.Save:
    with pytest.warns(fmsave.UnknownBuildWarning):
        return fmsave.open(path, strict=strict)


def test_planner_keeps_numbered_slots_and_depth_order(tmp_path: Path) -> None:
    data = (
        FIRST
        + EMPTY
        + NEXT
        + LEAD
        + group(slots(PLAYER_C_PINDEX + 1, NO_PLAYER, PLAYER_A_PINDEX + 1), slots(NO_PLAYER))
        + group(slots(PLAYER_A_PINDEX + 1, slot=27), third=slots(NO_PLAYER))
        + group()
        + group(slots(NO_PLAYER))
        + FOOTER
    )
    path = planner_path(tmp_path, data, game_db=career_game_db()[8:] + OWNER_HEADER)
    with open_fm27(path, strict=True) as save:
        rows = save.squad_planner()
        assert rows is save.squad_planner()

    assert [(row.season_offset, row.slot) for row in rows] == [
        (season, slot) for season in range(3) for slot in range(1, 28)
    ]
    assert rows[0].player_uids == (PLAYER_C_UID, None, PLAYER_A_UID)
    assert rows[53].player_uids == (PLAYER_A_UID,)
    assert all(row.player_uids == () for index, row in enumerate(rows) if index not in (0, 53))


@pytest.mark.parametrize("strict", [False, True])
def test_planner_leaves_colliding_player_references_unresolved(
    tmp_path: Path, strict: bool
) -> None:
    original = player_b_bytes()
    header = struct.pack("<III", PLAYER_B_PINDEX, PLAYER_B_UID, PLAYER_B_UID)
    duplicate = original.replace(
        header, struct.pack("<III", PLAYER_B_PINDEX, PLAYER_A_UID, PLAYER_A_UID), 1
    )
    game_db = career_game_db()[8:]
    assert game_db.count(original) == 1 and duplicate != original
    data = (
        LEAD
        + group(slots(PLAYER_A_PINDEX + 1, PLAYER_B_PINDEX + 1, PLAYER_C_PINDEX + 1))
        + group() * 3
        + FOOTER
    )
    path = planner_path(
        tmp_path, data, game_db=game_db.replace(original, duplicate, 1) + OWNER_HEADER
    )
    with open_fm27(path, strict=strict) as save:
        if strict:
            with pytest.raises(
                fmsave.ReaderCheckError, match="player_records_with_duplicate_uids=2"
            ):
                save.squad_planner()
        else:
            with pytest.warns(
                fmsave.ReaderCheckWarning, match="player_records_with_duplicate_uids=2"
            ):
                rows = save.squad_planner()
            assert rows[0].player_uids == (None, None, PLAYER_C_UID)

            report = fmsave.validate_save(save)
            planner = next(reader for reader in report.readers if reader.reader == "squad_planner")
            assert (planner.status, planner.record_count) == ("failed", 81)
            for field in ("season_offset", "slot", "player_uids"):
                assert report.field_statuses[f"SquadPlannerSlot.{field}"] == "unconfirmed"


@pytest.mark.parametrize("scouting_date", [SCOUTING_PLACEHOLDER, packed_date(251, 2031)])
def test_an_explicitly_empty_planner_needs_no_player_records(
    tmp_path: Path, scouting_date: bytes
) -> None:
    lead = LEAD.replace(SCOUTING_PLACEHOLDER, scouting_date)
    path = planner_path(tmp_path, lead + group() * 3 + group(slots(NO_PLAYER)) + FOOTER)
    with open_fm27(path) as save:
        rows = save.squad_planner()

    assert len(rows) == 81
    assert all(row.player_uids == () for row in rows)


def test_no_human_means_no_planner_rows(tmp_path: Path) -> None:
    path = planner_path(tmp_path, b"", count=0, game_db=b"")
    with open_fm27(path) as save:
        assert len(save.squad_planner()) == 0


@pytest.mark.parametrize("budget", [0, 0x1B03], ids=("empty-budget", "marker-in-budget"))
def test_matching_fm27_unmanaged_human_can_lack_a_planner(tmp_path: Path, budget: int) -> None:
    scouting = FOOTER + struct.pack("<I", budget) + STANDALONE_SCOUTING[len(FOOTER) + 4 :]
    path = planner_path(
        tmp_path,
        scouting + STANDALONE_SCOUTING,
        game_db=career_game_db()[8:] + OWNER_HEADER,
        managed_club=None,
    )
    with open_fm27(path, strict=True) as save:
        assert len(save.managed_clubs()) == 0
        assert len(save.squad_planner()) == 0
        report = fmsave.validate_save(save)
    planner = next(reader for reader in report.readers if reader.reader == "squad_planner")
    assert (planner.status, planner.record_count) == ("ok", 0)


@pytest.mark.parametrize(
    ("managed_club", "prefix", "schema"),
    [
        (("Northbridge", NORTHBRIDGE_UID), b"", 24),
        (None, group() * 4, 24),
        (None, b"", 25),
    ],
    ids=("managed_club", "framed_groups", "borrowed_schema"),
)
def test_scouting_records_alone_do_not_hide_other_planner_failures(
    tmp_path: Path, managed_club: tuple[str, int] | None, prefix: bytes, schema: int
) -> None:
    path = planner_path(
        tmp_path,
        prefix + STANDALONE_SCOUTING * 2,
        game_db=career_game_db()[8:] + OWNER_HEADER,
        managed_club=managed_club,
        schema=schema,
    )
    warning = (
        pytest.warns(fmsave.UnknownBuildWarning, match="save schema 25")
        if schema == 25
        else nullcontext()
    )
    with open_fm27(path) as save, warning:
        assert len(save.managed_clubs()) == int(managed_club is not None)
        with pytest.raises(fmsave.ReaderCheckError, match="no squad planner lead was found"):
            save.squad_planner()


def test_truncated_standalone_scouting_date_is_not_a_recognized_absence(tmp_path: Path) -> None:
    path = planner_path(
        tmp_path,
        STANDALONE_SCOUTING + STANDALONE_SCOUTING[:-1],
        game_db=career_game_db()[8:] + OWNER_HEADER,
        managed_club=None,
    )
    with (
        open_fm27(path) as save,
        pytest.raises(fmsave.ReaderCheckError, match="no squad planner lead was found"),
    ):
        save.squad_planner()


@pytest.mark.parametrize("team_id", [None, NORTHBRIDGE_TEAM_A])
def test_fm26_planner_layout_is_unsupported(tmp_path: Path, team_id: int | None) -> None:
    path = career_fragment().write(tmp_path / "example.bin")
    with fmsave.open(path) as save, pytest.raises(fmsave.UnsupportedGameError, match="planner"):
        save.squad_planner(team_id=team_id)


def test_planner_layout_lends_to_another_fm27_build(tmp_path: Path) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER, build=UNREGISTERED_BUILD)
    with open_fm27(path) as save:
        assert len(save.squad_planner()) == 81


def test_planner_tries_an_unregistered_humans_schema(tmp_path: Path) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER, schema=25)
    with (
        open_fm27(path) as save,
        pytest.warns(fmsave.UnknownBuildWarning, match="save schema 25"),
    ):
        assert len(save.squad_planner()) == 81


def test_borrowed_planner_does_not_treat_an_unreadable_owner_as_empty(tmp_path: Path) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER, count=0, schema=25)
    with (
        open_fm27(path) as save,
        pytest.warns(fmsave.UnknownBuildWarning, match="save schema 25"),
        pytest.raises(fmsave.ReaderCheckError, match="planner owner could not be located"),
    ):
        save.squad_planner()


def test_a_cached_planner_stays_usable_after_close(tmp_path: Path) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER)
    with open_fm27(path) as save:
        rows = save.squad_planner()

    assert len(rows) == 81
    with pytest.raises(fmsave.SaveClosedError):
        save.squad_planner()


def test_a_replaced_save_cannot_supply_planner_data(tmp_path: Path) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER)
    replacement_folder = tmp_path / "replacement"
    replacement_folder.mkdir()
    replacement = planner_path(replacement_folder, b"", count=0, game_db=b"")
    with open_fm27(path) as save:
        os.replace(replacement, path)
        with pytest.raises(fmsave.SaveChangedError):
            save.squad_planner()


def test_planner_layout_does_not_guess_a_multi_manager_owner(tmp_path: Path) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER, count=2)
    with open_fm27(path) as save:
        with pytest.raises(fmsave.UnsupportedGameError, match="planner"):
            save.squad_planner()
        assert save.info.game == "FM27"


def multiplayer_path(
    tmp_path: Path,
    *,
    second_selector: int = SECOND_OWNER,
    second_contracts: tuple[int, ...] = (SOUTHPORT_TEAM,),
    first_contract_end: bytes = packed_date(130, 2034),
    contract_placement: str = "within-owner",
    second_header_kind: int = 9,
    second_header_uid: int = SECOND_OWNER_UID,
    first_selector: int = OWNER,
    second_lead: bytes = LEAD,
    duplicate_header: bool = False,
    first_lead: bytes = FIRST_MULTIPLAYER_LEAD,
    last_trailer: bytes = MANAGER_TRAILER,
    manager_count: int = 2,
    terminal_selector: int = 0,
    terminal_count: int = 2,
    build: str = MULTIPLAYER_BUILD,
    schema: int = 24,
    game_db_schema: int = 4000,
) -> Path:
    def manager_contract(selector: int, team: int) -> tuple[bytes, int]:
        record, tag = contract_bytes(
            selector=selector,
            team_id=team,
            wage=4_000,
            start=packed_date(10, 2030),
            tail={"end": first_contract_end if selector == OWNER else packed_date(130, 2034)},
            head={"type": 1},
            events=2,
        )
        job_at = tag + 4 + 16
        return record[:job_at] + b"\x10" + record[job_at + 1 :], tag

    second_header = struct.pack(
        "<IIIB", SECOND_OWNER - 1, second_header_uid, second_header_uid, second_header_kind
    )
    data = (
        first_lead
        + group(slots(PLAYER_A_PINDEX + 1))
        + group() * 3
        + MANAGER_TRAILER
        + struct.pack("<I", second_selector)
        + bytes(8)
        + second_lead
        + group(slots(PLAYER_B_PINDEX + 1), slots(PLAYER_C_PINDEX + 1))
        + group() * 3
        + last_trailer
        + struct.pack("<II", terminal_selector, terminal_count)
    )
    first_contract, tag_at = manager_contract(OWNER, NORTHBRIDGE_TEAM_A)
    first_owner = OWNER_HEADER
    if contract_placement == "before-owner-header":
        header_at = tag_at - 55
        first_owner = b""
        first_contract = (
            first_contract[:header_at]
            + OWNER_HEADER
            + first_contract[header_at + len(OWNER_HEADER) :]
        )
    if contract_placement == "after-next-owner-header":
        first_owner += second_header
        second_header = b""
    game_db = (
        career_game_db()[8:]
        + first_owner
        + first_contract
        + second_header
        + b"".join(manager_contract(SECOND_OWNER, team)[0] for team in second_contracts)
        + (second_header if duplicate_header else b"")
    )
    return planner_path(
        tmp_path,
        data,
        count=manager_count,
        selector=first_selector,
        game_db=game_db,
        build=build,
        schema=schema,
        game_db_schema=game_db_schema,
    )


def test_multiplayer_planners_are_selected_by_team(tmp_path: Path) -> None:
    with open_fm27(multiplayer_path(tmp_path), strict=True) as save:
        southport = save.squad_planner(team_id=SOUTHPORT_TEAM)
        northbridge = save.squad_planner(team_id=NORTHBRIDGE_TEAM_A)
        assert len(southport) == len(northbridge) == 81
        assert southport[0].player_uids == (PLAYER_B_UID,)
        assert northbridge[0].player_uids == (PLAYER_A_UID,)
        assert all(not row.player_uids for row in southport[1:])
        assert southport is save.squad_planner(team_id=SOUTHPORT_TEAM)
        with pytest.raises(ValueError, match="team"):
            save.squad_planner(team_id=NORTHBRIDGE_TEAM_A + 1)
        with pytest.raises(fmsave.UnsupportedGameError, match="planner"):
            save.squad_planner()


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"first_lead": LEAD}, id="wrong-first-lead"),
        pytest.param(
            {"second_lead": LEAD + group() * 4 + FOOTER + LEAD}, id="ambiguous-second-lead"
        ),
        pytest.param(
            {"last_trailer": MANAGER_TRAILER[:-20] + bytes(4) + MANAGER_TRAILER[-16:]},
            id="bad-terminal-date",
        ),
        pytest.param({"last_trailer": MANAGER_TRAILER[:-1]}, id="truncated-footer"),
        pytest.param({"terminal_count": 1}, id="wrong-count-echo"),
        pytest.param({"terminal_selector": SECOND_OWNER + 1}, id="unterminated-owner-list"),
        pytest.param({"second_selector": 0}, id="missing-owner-selector"),
        pytest.param({"second_selector": OWNER}, id="repeated-owner"),
        pytest.param({"second_header_kind": 1}, id="wrong-owner-kind"),
        pytest.param({"duplicate_header": True}, id="ambiguous-owner"),
        pytest.param({"first_selector": 0}, id="missing-first-owner"),
        pytest.param({"second_header_uid": OWNER_UID}, id="shared-owner-uid"),
        pytest.param({"first_contract_end": bytes(4)}, id="invalid-contract-end"),
        pytest.param({"contract_placement": "before-owner-header"}, id="terms-before-owner-header"),
        pytest.param(
            {"contract_placement": "after-next-owner-header"}, id="tag-after-next-owner-header"
        ),
        pytest.param({"second_contracts": ()}, id="missing-current-team"),
        pytest.param({"second_contracts": (NORTHBRIDGE_TEAM_A,)}, id="same-team"),
        pytest.param(
            {"second_contracts": (SOUTHPORT_TEAM, NORTHBRIDGE_TEAM_A)}, id="ambiguous-team"
        ),
    ],
)
def test_multiplayer_planner_rejects_unproved_ownership(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    path = multiplayer_path(tmp_path, **overrides)  # type: ignore[arg-type]
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="planner"):
        save.squad_planner(team_id=NORTHBRIDGE_TEAM_A)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"manager_count": 3}, id="three-managers"),
        pytest.param({"build": BUILD}, id="unmeasured-build"),
        pytest.param({"schema": 25}, id="unmeasured-humans-schema"),
        pytest.param({"game_db_schema": 4001}, id="unmeasured-game-db-schema"),
    ],
)
def test_multiplayer_planner_requires_the_observed_layout(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    path = multiplayer_path(tmp_path, **overrides)  # type: ignore[arg-type]
    with open_fm27(path) as save, pytest.raises(fmsave.UnsupportedGameError, match="planner"):
        save.squad_planner(team_id=NORTHBRIDGE_TEAM_A)


@pytest.mark.parametrize(
    ("selector", "game_db"),
    [
        (0, OWNER_HEADER),
        (0xFFFFFFFF, OWNER_HEADER),
        (OWNER, OWNER_HEADER[:-1] + b"\x01"),
        (OWNER, struct.pack("<IIIB", OWNER - 1, OWNER_UID, OWNER_UID + 1, 9)),
        (OWNER, OWNER_HEADER * 2),
    ],
)
def test_planner_requires_a_unique_human_owner(
    tmp_path: Path, selector: int, game_db: bytes
) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER, selector=selector, game_db=game_db)
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="owner"):
        save.squad_planner()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        group() * 4 + FOOTER,
        (LEAD + group() * 4 + FOOTER) * 2,
        LEAD + group() * 3 + FIRST + EMPTY + b"\x00" + EMPTY + NEXT + EMPTY + FOOTER,
        LEAD + group() * 3 + group(third=EMPTY[:-1] + b"\xff"),
        LEAD + group() * 4 + FOOTER[:-1],
        LEAD + group() * 4 + bytes(len(FOOTER)),
    ],
    ids=[
        "absent",
        "unanchored",
        "ambiguous",
        "broken_extra_set",
        "truncated_extra_set",
        "truncated_footer",
        "wrong_footer",
    ],
)
def test_unreadable_planner_does_not_return_an_empty_table(tmp_path: Path, data: bytes) -> None:
    path = planner_path(tmp_path, data)
    with open_fm27(path) as save:
        with pytest.raises(fmsave.FmsaveError, match="planner"):
            save.squad_planner()
        assert save.info.game == "FM27"


@pytest.mark.parametrize("table_name", ["squad-planner", "squad_planner"])
def test_planner_cli_exports_numbered_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], table_name: str
) -> None:
    path = planner_path(tmp_path, LEAD + group() * 4 + FOOTER)
    assert cli.main(["export", str(path), table_name, "--all", "--format", "json"]) == 0

    rows = json.loads(capsys.readouterr().out)
    assert rows[0] == {"season_offset": 0, "slot": 1, "player_uids": []}
    assert rows[-1] == {"season_offset": 2, "slot": 27, "player_uids": []}


@pytest.mark.parametrize(
    ("build", "schema", "game_db_schema", "frame_status", "uid_status"),
    [
        (BUILD, 24, 4000, "verified", "verified"),
        (UNREGISTERED_BUILD, 24, 4000, "verified", "verified"),
        (UNREGISTERED_BUILD, 25, 4000, "unconfirmed", "unconfirmed"),
        (UNREGISTERED_BUILD, 24, 4001, "verified", "unconfirmed"),
    ],
    ids=("exact-layout", "same-schema-borrow", "borrowed-humans-schema", "borrowed-player-schema"),
)
def test_validation_uses_the_source_schema_for_each_planner_field(
    tmp_path: Path,
    build: str,
    schema: int,
    game_db_schema: int,
    frame_status: str,
    uid_status: str,
) -> None:
    data = LEAD + group(slots(PLAYER_A_PINDEX + 1)) + group() * 3 + FOOTER
    path = planner_path(
        tmp_path,
        data,
        game_db=career_game_db()[8:] + OWNER_HEADER,
        game_db_schema=game_db_schema,
        build=build,
        schema=schema,
    )
    warning = (
        pytest.warns(fmsave.UnknownBuildWarning, match="save schema (25|4001)")
        if (schema, game_db_schema) != (24, 4000)
        else nullcontext()
    )
    with open_fm27(path) as save, warning:
        report = fmsave.validate_save(save)
        assert save.squad_planner()[0].player_uids == (PLAYER_A_UID,)

    planner = next(reader for reader in report.readers if reader.reader == "squad_planner")
    assert (planner.status, planner.record_count) == ("ok", 81)
    for field, status in (
        ("season_offset", frame_status),
        ("slot", frame_status),
        ("player_uids", uid_status),
    ):
        assert report.field_statuses[f"SquadPlannerSlot.{field}"] == status
        assert fmsave.field_status(fmsave.SquadPlannerSlot, field) == "unconfirmed"


@pytest.mark.parametrize(
    ("data", "manager_count", "status", "record_count"),
    [
        (b"", 0, "ok", 0),
        (LEAD + group() * 4 + FOOTER, 1, "ok", 81),
        (LEAD + group(slots(NO_PLAYER)) + group() * 3 + FOOTER, 1, "ok", 81),
        (LEAD + group(slots(PLAYER_A_PINDEX + 1)) + group() * 3, 1, "failed", None),
    ],
    ids=("ownerless", "empty-depth-chart", "unresolved-only", "failed-reader"),
)
def test_validation_leaves_unavailable_planner_fields_unconfirmed(
    tmp_path: Path, data: bytes, manager_count: int, status: str, record_count: int | None
) -> None:
    path = planner_path(
        tmp_path, data, count=manager_count, game_db=career_game_db()[8:] + OWNER_HEADER
    )
    with open_fm27(path) as save:
        report = fmsave.validate_save(save)

    planner = next(reader for reader in report.readers if reader.reader == "squad_planner")
    assert (planner.status, planner.record_count) == (status, record_count)
    for field in ("season_offset", "slot", "player_uids"):
        assert report.field_statuses[f"SquadPlannerSlot.{field}"] == "unconfirmed"
