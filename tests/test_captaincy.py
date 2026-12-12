from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

import fmsave
from fmsave import cli
from fmsave.readers.tactics import find_tactics_layout, read_tactics_header
from tests.fixtures.career import (
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_UID,
    PLAYER_A_PINDEX,
    PLAYER_A_UID,
    PLAYER_B_PINDEX,
    PLAYER_B_UID,
    PLAYER_C_PINDEX,
    PLAYER_C_UID,
    career_fragment,
    career_game_db,
)
from tests.fixtures.container import SectionFrame, section_body
from tests.fixtures.tactics import (
    NO_SELECTOR,
    NO_TACTICS_VALUE,
    selection_part_bytes,
    tactics_man_body,
)
from tests.test_fm27_experimental import fm27_fragment
from tests.test_player_promises import open_fm27

BUILD = "27.1.1+2511875"
CAPTAIN = PLAYER_A_PINDEX + 1
VICE = PLAYER_B_PINDEX + 1
REPLACEMENT = PLAYER_C_PINDEX + 1


def captaincy_path(
    tmp_path: Path,
    ordered: tuple[int, ...],
    *,
    captain: int = CAPTAIN,
    build: str = BUILD,
    tactics_schema: int = 26,
    human_count: int = 1,
    tactics_manager: int = MANAGER_SELECTOR,
    copies: int = 1,
    malformed_order: bool = False,
    declared_blocks: int | None = None,
) -> Path:
    selection = selection_part_bytes(
        team_id=NORTHBRIDGE_TEAM_A,
        label="Example selection",
        slots=(),
        list_a=ordered,
        list_b=(REPLACEMENT, CAPTAIN),
        single=captain,
        tactics_value=NO_TACTICS_VALUE,
        tactic_count=0,
        selection_end_marker=b"\x44\x00" if build.startswith("27.") else b"\x42\x00",
    )
    if malformed_order:
        first_list = 6 + 4 + len("Example selection") + 26 * 4 + 2
        selection = (
            selection[:first_list] + struct.pack("<I", 2**32 - 1) + selection[first_list + 4 :]
        )
    tactics = tactics_man_body(
        selector=tactics_manager,
        blocks=(selection,) * copies,
        schema=tactics_schema,
        stored_block_count=declared_blocks,
    )
    if build == "26.3.2+2329565":
        return career_fragment(tactics_section=tactics).write(tmp_path / "example.bin")
    humans = section_body(".dat", 24, struct.pack("<HI", human_count, MANAGER_SELECTOR) + bytes(8))
    return fm27_fragment(
        tmp_path,
        build=build,
        game_db=career_game_db()[8:],
        managed_club=("Northbridge", NORTHBRIDGE_UID),
        extra_sections=(SectionFrame("tactics_man", tactics), SectionFrame("humans", humans)),
    )


@pytest.mark.parametrize(
    ("ordered", "captain", "expected"),
    [
        ((CAPTAIN, VICE, REPLACEMENT), CAPTAIN, (PLAYER_A_UID, PLAYER_B_UID)),
        ((CAPTAIN, REPLACEMENT, VICE), CAPTAIN, (PLAYER_A_UID, PLAYER_C_UID)),
        ((CAPTAIN,), CAPTAIN, (PLAYER_A_UID, None)),
        ((CAPTAIN, NO_SELECTOR, VICE), CAPTAIN, (PLAYER_A_UID, None)),
        ((CAPTAIN, 400, VICE), CAPTAIN, (PLAYER_A_UID, None)),
        ((CAPTAIN, CAPTAIN, VICE), CAPTAIN, (PLAYER_A_UID, None)),
        ((CAPTAIN, VICE), NO_SELECTOR, (None, None)),
        ((VICE, CAPTAIN), CAPTAIN, (None, None)),
        ((), NO_SELECTOR, (None, None)),
    ],
)
def test_reads_captain_and_vice_from_their_original_places(
    tmp_path: Path, ordered: tuple[int, ...], captain: int, expected: tuple[int | None, int | None]
) -> None:
    with open_fm27(captaincy_path(tmp_path, ordered, captain=captain)) as save:
        table = save.captaincy()
        assert table is save.captaincy()
        (row,) = table
    assert (row.club_uid, row.team_id) == (NORTHBRIDGE_UID, NORTHBRIDGE_TEAM_A)
    assert (row.captain_uid, row.vice_captain_uid) == expected


def test_captaincy_requires_the_human_managers_tactics(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), tactics_manager=MANAGER_SELECTOR + 1)
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="manager"):
        save.captaincy()


def test_fm26_26_1_tactics_header_uses_its_own_marker() -> None:
    section = tactics_man_body(selector=MANAGER_SELECTOR, blocks=(), header_marker=12)
    layout = find_tactics_layout(26, "26.1.0+2245540")
    assert read_tactics_header(section, layout, "example.bin") == (MANAGER_SELECTOR, 0)


def test_captaincy_requires_one_senior_team_block(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), copies=0)
    with open_fm27(path) as save:
        assert not save.captaincy()
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), copies=2)
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="ambiguous"):
        save.captaincy()


def test_captaincy_reports_a_present_but_malformed_senior_block(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), malformed_order=True)
    with (
        open_fm27(path) as save,
        pytest.raises(fmsave.ReaderCheckError, match="first selector list"),
    ):
        save.captaincy()


def test_captaincy_checks_the_declared_team_blocks(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), declared_blocks=0)
    with open_fm27(path) as save, pytest.raises(fmsave.ReaderCheckError, match="block count"):
        save.captaincy()


def test_captaincy_requires_a_supported_build_and_one_manager(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), build="27.9.0+3000001")
    with open_fm27(path) as save, pytest.raises(fmsave.UnsupportedGameError):
        save.captaincy()
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), human_count=2)
    with open_fm27(path) as save, pytest.raises(fmsave.UnsupportedGameError):
        save.captaincy()


@pytest.mark.parametrize(
    ("build", "tactics_schema"),
    [
        ("26.3.2+2329565", 26),
        ("27.0.0+2486695", 26),
        ("27.0.1+2494687", 26),
        ("27.1.0+2505117", 26),
        ("27.2.0+2531741", 27),
    ],
)
def test_captaincy_preserves_assignments_across_builds(
    tmp_path: Path, build: str, tactics_schema: int
) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), build=build, tactics_schema=tactics_schema)
    open_save = open_fm27 if build.startswith("27.") else fmsave.open
    with open_save(path) as save:
        assert save.info.build == build
        (row,) = save.captaincy()
        (reader,) = (r for r in fmsave.validate_save(save).readers if r.reader == "captaincy")
    assert (row.captain_uid, row.vice_captain_uid) == (PLAYER_A_UID, PLAYER_B_UID)
    assert (reader.status, reader.record_count) == ("ok", 1)


def test_captaincy_does_not_borrow_a_mismatched_schema_on_27_2(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), build="27.2.0+2531741", tactics_schema=26)
    with open_fm27(path) as save:
        with pytest.raises(fmsave.UnsupportedGameError, match="tactics schema 26"):
            save.captaincy()
        assert "captaincy" not in {reader.reader for reader in fmsave.validate_save(save).readers}


def test_captaincy_cli_exports_the_senior_team(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    save = captaincy_path(tmp_path, (CAPTAIN, VICE))
    assert cli.main(["export", str(save), "captaincy", "--managed-club", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {
            "club_uid": NORTHBRIDGE_UID,
            "team_id": NORTHBRIDGE_TEAM_A,
            "captain_uid": PLAYER_A_UID,
            "vice_captain_uid": PLAYER_B_UID,
        }
    ]


def test_validation_counts_captaincy_without_player_ids(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE))
    with open_fm27(path) as save:
        report = fmsave.validate_save(save)
    (reader,) = (reader for reader in report.readers if reader.reader == "captaincy")
    assert reader.status == "ok"
    assert reader.record_count == 1
