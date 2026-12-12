from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from struct import pack, pack_into

import pytest

import fmsave
from fmsave import cli
from tests.fixtures.career import (
    MANAGER_SELECTOR,
    NORTHBRIDGE_UID,
    PLAYER_A_PINDEX,
    PLAYER_A_UID,
    PLAYER_B_PINDEX,
    PLAYER_B_UID,
    career_game_db,
)
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.test_fm27_experimental import fm27_fragment

BUILD = "27.1.1+2511875"
CURRENT_BUILD = "27.2.0+2531741"
DISCUSSED = packed_date(190 | (8 << 9), 2032)
PROPOSED_END = packed_date(181, 2035)


def discussion_record(
    *,
    club_index: int = 1,
    person: int = PLAYER_A_PINDEX + 1,
    lower: int = 13_740,
    upper: int = 20_120,
    playing_time: int = 1,
    kind: int = 12,
    kind_bytes: bytes | None = None,
    wages_from_end: int = 67,
    optional_items: int | None = None,
    size: int = 325,
) -> bytes:
    record = bytearray(size)
    parties = pack("<II", person, club_index)
    record[:34] = (
        pack("<HI", 18, 25110)
        + parties
        + (pack("<BHH", 1, 0, kind) if kind_bytes is None else kind_bytes)
        + DISCUSSED
        + b"\x07\x08\x00"
        + parties
    )
    wages_at = size - wages_from_end
    if optional_items is not None:
        wages_at = size - 67 - 19 * optional_items
        record[wages_at - 12 : wages_at - 4] = b"\xff" * 8
        pack_into("<I", record, wages_at + 22, optional_items)
        for item_at in range(wages_at + 26, size - 41, 19):
            record[item_at] = 5
    pack_into("<IIIIH", record, wages_at, lower, upper, lower, upper, playing_time)
    record[-24:] = DISCUSSED + PROPOSED_END + bytes(5) + b"\x7d\x02" + PROPOSED_END + b"\x01abcd"
    return bytes(record)


def career(
    folder: Path,
    *records: bytes,
    build: str = BUILD,
    schema: int = 24,
    humans: int = 1,
    manager: int = MANAGER_SELECTOR,
    club: tuple[str, int] = ("Northbridge", NORTHBRIDGE_UID),
    preceding_lists: bytes = b"",
    list_ending: bytes = bytes(8) + b"\x07\x1e",
    declared_count: int | None = None,
) -> Path:
    count = len(records) if declared_count is None else declared_count
    body = pack("<HI", humans, manager) + bytes(8) + preceding_lists
    if records or declared_count is not None:
        body += b"\xff\xff\xff\xff\xff\x00\xff\xff\x00\x03"
        body += pack("<I", count) + b"".join(records) + list_ending
    return fm27_fragment(
        folder,
        build=build,
        game_db=career_game_db()[8:],
        managed_club=club,
        extra_sections=(SectionFrame("humans", section_body(".dat", schema, body)),),
    )


def test_saved_discussions_keep_the_managed_club_history_and_export_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = career(
        tmp_path,
        discussion_record(kind=0),
        discussion_record(),
        discussion_record(club_index=2),
        discussion_record(person=PLAYER_B_PINDEX + 1, playing_time=2, lower=11_510, upper=15_440),
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        table = save.agent_contract_discussions()
        assert save.agent_contract_discussions() is table
        assert [row.player_uid for row in table] == [PLAYER_A_UID, PLAYER_B_UID]
        assert all(row.club_uid == NORTHBRIDGE_UID for row in table)
        assert [row.discussed_on for row in table] == [date(2032, 7, 8)] * 2
        assert [row.proposed_end for row in table] == [date(2035, 6, 30)] * 2
        assert [(row.weekly_wage_min, row.weekly_wage_max) for row in table] == [
            (13_740, 20_120),
            (11_510, 15_440),
        ]
        assert [row.playing_time.label for row in table] == [
            fmsave.SquadStatus.STAR_PLAYER,
            fmsave.SquadStatus.IMPORTANT_PLAYER,
        ]

    assert (
        cli.main(
            [
                "export",
                str(path),
                "agent-contract-discussions",
                "--managed-club",
                "--format",
                "json",
            ]
        )
        == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert [row["weekly_wage_min"] for row in rows] == [13_740, 11_510]
    assert [row["playing_time"] for row in rows] == ["star_player", "important_player"]


def test_other_conversation_can_end_a_mixed_list(tmp_path: Path) -> None:
    other = bytearray(discussion_record(kind=0))
    other[-24:-20] = packed_date(191, 2032)
    path = career(tmp_path, discussion_record(), bytes(other))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert [row.player_uid for row in save.agent_contract_discussions()] == [PLAYER_A_UID]


@pytest.mark.parametrize("with_discussion", [False, True])
def test_discussion_layout_with_a_preceding_list(tmp_path: Path, with_discussion: bool) -> None:
    other = bytearray(discussion_record(kind_bytes=b"\x00\x00\x00\x28\x00"))
    other[-24:-16] = bytes(8)
    records = [bytes(other)]
    if with_discussion:
        records.append(
            discussion_record(kind=4, person=PLAYER_B_PINDEX, wages_from_end=86, playing_time=11)
        )
    path = career(
        tmp_path,
        *records,
        preceding_lists=b"\xff\xff\xff\xff\xff\x00\xff\xff\x00\x03"
        + pack("<I", 1)
        + b"\x04\x00"
        + bytes(32),
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        rows = save.agent_contract_discussions()
    if with_discussion:
        (row,) = rows
        assert row.player_uid == PLAYER_B_UID
        assert row.proposed_end == date(2035, 6, 30)
        assert (row.weekly_wage_min, row.weekly_wage_max) == (13_740, 20_120)
        assert row.playing_time.label_text == "future_prospect"
    else:
        assert len(rows) == 0


def test_discussion_wages_follow_the_counted_terms(tmp_path: Path) -> None:
    path = career(
        tmp_path,
        discussion_record(optional_items=0),
        discussion_record(person=PLAYER_B_PINDEX + 1, optional_items=2, lower=5_120),
        build=CURRENT_BUILD,
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        rows = save.agent_contract_discussions()
        assert [(row.player_uid, row.weekly_wage_min) for row in rows] == [
            (PLAYER_A_UID, 13_740),
            (PLAYER_B_UID, 5_120),
        ]


def test_discussion_rejects_inconsistent_optional_item_count(tmp_path: Path) -> None:
    record = bytearray(discussion_record(optional_items=1))
    pack_into("<I", record, len(record) - 64, 2)
    path = career(tmp_path, bytes(record), build=CURRENT_BUILD)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="conflicting terms"):
        save.agent_contract_discussions()


def test_alternate_renewal_layout_rejects_conflicting_wages(tmp_path: Path) -> None:
    record = bytearray(discussion_record(kind=4, person=PLAYER_B_PINDEX, wages_from_end=86))
    pack_into("<I", record, len(record) - 78, 7000)
    path = career(tmp_path, bytes(record))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="conflicting terms"):
        save.agent_contract_discussions()


@pytest.mark.parametrize(
    "list_ending", [b"", bytes(8) + b"\x07\x1e"], ids=["eof", "bare-list-suffix"]
)
def test_terminal_other_conversation_requires_its_footer(
    tmp_path: Path, list_ending: bytes
) -> None:
    path = career(
        tmp_path, discussion_record(), discussion_record(kind=0)[:34], list_ending=list_ending
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="discussion"):
        save.agent_contract_discussions()


@pytest.mark.parametrize("records", [(), (discussion_record(kind=0),)])
def test_no_renewal_discussions_returns_empty_table(
    tmp_path: Path, records: tuple[bytes, ...]
) -> None:
    path = career(tmp_path, *records)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert len(save.agent_contract_discussions()) == 0


@pytest.mark.parametrize(
    ("build", "schema", "humans"),
    [("27.0.0+2486695", 24, 1), (BUILD, 25, 1), (BUILD, 24, 2)],
)
def test_discussions_reject_unobserved_layouts(
    tmp_path: Path, build: str, schema: int, humans: int
) -> None:
    path = career(tmp_path, discussion_record(), build=build, schema=schema, humans=humans)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.UnsupportedGameError, match="discussion"):
        save.agent_contract_discussions()


@pytest.mark.parametrize("bad_count", [True, False], ids=["count", "conflicting-wages"])
def test_discussions_reject_conflicting_framing(tmp_path: Path, bad_count: bool) -> None:
    record = bytearray(discussion_record())
    if not bad_count:
        pack_into("<I", record, len(record) - 59, 40_430)
    path = career(tmp_path, bytes(record), declared_count=2 if bad_count else 1)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="discussion"):
        save.agent_contract_discussions()


@pytest.mark.parametrize(
    ("offset", "replacement"),
    [(19, 0), (26, PLAYER_A_PINDEX + 2), (0, None)],
    ids=["invalid-discussion-date", "conflicting-player-reference", "invalid-first-row-tag"],
)
def test_malformed_only_discussion_is_not_treated_as_empty(
    tmp_path: Path, offset: int, replacement: int | None
) -> None:
    record = bytearray(discussion_record())
    if replacement is None:
        record[offset] = 0x13
    else:
        pack_into("<I", record, offset, replacement)
    path = career(tmp_path, bytes(record))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="discussion list"):
        save.agent_contract_discussions()


def test_checks_declared_count_with_only_other_conversation_kinds(tmp_path: Path) -> None:
    path = career(tmp_path, discussion_record(kind=219), declared_count=2)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="discussion list"):
        save.agent_contract_discussions()


@pytest.mark.parametrize(
    ("build", "humans", "kind", "expected"),
    [
        (BUILD, 1, 12, [("ok", 1)]),
        (CURRENT_BUILD, 1, 12, [("ok", 1)]),
        (BUILD, 1, 219, [("ok", 0)]),
        (BUILD, 2, 12, []),
        ("27.0.0+2486695", 1, 12, []),
    ],
    ids=["renewal", "current-build", "other-kind", "multiple-managers", "other-build"],
)
def test_validation_only_runs_agent_discussions_on_the_supported_single_manager_layout(
    tmp_path: Path, build: str, humans: int, kind: int, expected: list[tuple[str, int]]
) -> None:
    record = discussion_record(kind=kind, optional_items=0 if build == CURRENT_BUILD else None)
    path = career(tmp_path, record, build=build, humans=humans)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        rows = fmsave.validate_save(save).readers
    assert [
        (row.status, row.record_count) for row in rows if row.reader == "agent_contract_discussions"
    ] == expected


@pytest.mark.parametrize("valid", [True, False], ids=["valid-empty-list", "malformed-empty-footer"])
@pytest.mark.parametrize("preceded", [False, True], ids=["alone", "preceded-by-another-list"])
def test_empty_anchored_list_requires_its_footer(
    tmp_path: Path, valid: bool, preceded: bool
) -> None:
    ending = bytes(8) + (b"\x07\x1e" if valid else b"\x07\x1f")
    prefix = b"\xff\xff\xff\xff\xff\x00\xff\xff\x00\x03" + pack("<I", 1) + b"\x04\x00" + bytes(32)
    path = career(
        tmp_path, list_ending=ending, declared_count=0, preceding_lists=prefix if preceded else b""
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        if valid:
            assert len(save.agent_contract_discussions()) == 0
        else:
            with pytest.raises(fmsave.ReaderCheckError, match="discussion list"):
                save.agent_contract_discussions()


def test_two_explicit_empty_discussion_lists_are_still_ambiguous(tmp_path: Path) -> None:
    empty = b"\xff\xff\xff\xff\xff\x00\xff\xff\x00\x03" + bytes(12) + b"\x07\x1e"
    path = career(tmp_path, declared_count=0, preceding_lists=empty)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="discussion list"):
        save.agent_contract_discussions()


def test_unemployed_manager_does_not_read_discussion_payloads(tmp_path: Path) -> None:
    record = bytearray(discussion_record())
    pack_into("<I", record, 19, 0)
    path = career(tmp_path, bytes(record), manager=38478, club=("", 0))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert not save.managed_clubs()
        assert len(save.agent_contract_discussions()) == 0
        assert all(
            row.reader != "agent_contract_discussions" for row in fmsave.validate_save(save).readers
        )
