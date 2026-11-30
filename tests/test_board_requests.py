from __future__ import annotations

import json
import struct
from datetime import date
from pathlib import Path

import pytest

import fmsave
from fmsave import cli
from tests.fixtures.career import (
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_TEAM_B,
    NORTHBRIDGE_UID,
    career_game_db,
)
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.test_fm27_experimental import fm27_fragment
from tests.test_player_promises import open_fm27

SCHEMA = 35
CLUB_INDEX = 1
NULL_DATE = packed_date(1, 1900)
TODAY = packed_date(190, 2032)
FUTURE = packed_date(204, 2032)
YESTERDAY = packed_date(189, 2032)


def request(
    kind: int,
    *,
    first: bytes = TODAY,
    finish: bytes = NULL_DATE,
    pending_at: bytes = NULL_DATE,
    team_id: int | None = None,
    extended: bool = False,
) -> bytes:
    row = bytearray(151 if extended else 147)
    row[:2] = b"\x08\x07"
    if team_id is not None:
        row[27:32] = b"\x01" + team_id.to_bytes(3, "little") + b"\x18"
    struct.pack_into("<H4s4s4s4s", row, 105, kind, first, finish, NULL_DATE, pending_at)
    row[125] = 1 if extended else 0xFF
    return bytes(row)


def club_block(
    *requests: bytes,
    selector: int = CLUB_INDEX,
    senior_team: int = NORTHBRIDGE_TEAM_A,
    declared_count: int | None = None,
) -> bytes:
    base_goal = bytearray(35)
    base_goal[2] = 1
    base_goal[15] = 2
    base_goal[18] = 1
    goal_descriptor = b"\x01\x04" + bytes(22)
    goal = b"\x01\x07" + goal_descriptor + b"\x00\x00\x01" + base_goal
    footer = bytes(1) + goal_descriptor + NULL_DATE * 3 + bytes(62)
    count = len(requests) if declared_count is None else declared_count
    return (
        b"\x01\x05"
        + struct.pack("<I", selector)
        + TODAY
        + b"\x01"
        + goal
        + struct.pack("<I", count)
        + b"".join(requests)
        + footer
        + struct.pack("<I", senior_team)
    )


def requests_path(tmp_path: Path, data: bytes, *, schema: int = SCHEMA) -> Path:
    humans = section_body(".dat", 24, struct.pack("<HI", 1, MANAGER_SELECTOR) + bytes(8))
    manager = section_body(".dat", schema, data)
    return fm27_fragment(
        tmp_path,
        game_db=career_game_db()[8:],
        managed_club=("Northbridge", NORTHBRIDGE_UID),
        extra_sections=(SectionFrame("humans", humans), SectionFrame("manager_manager", manager)),
    )


def test_reads_pending_and_in_progress_board_requests(tmp_path: Path) -> None:
    path = requests_path(
        tmp_path,
        club_block(
            request(3014, first=YESTERDAY, finish=FUTURE),
            request(3004, first=YESTERDAY, finish=YESTERDAY, extended=True),
            request(3018, pending_at=TODAY, team_id=NORTHBRIDGE_TEAM_B),
            request(3013, pending_at=TODAY),
        ),
    )
    with open_fm27(path) as save:
        rows = save.board_requests()
        assert rows is save.board_requests()

    assert [(row.club_uid, row.kind.raw, row.status.value) for row in rows] == [
        (NORTHBRIDGE_UID, 3014, "in_progress"),
        (NORTHBRIDGE_UID, 3018, "pending"),
        (NORTHBRIDGE_UID, 3013, "pending"),
    ]
    assert rows[0].requested_on is None and rows[0].started_on == date(2032, 7, 7)
    assert rows[0].expected_completion_on == date(2032, 7, 22)
    assert rows[1].target_team_id == NORTHBRIDGE_TEAM_B
    assert rows[1].requested_on == date(2032, 7, 8)
    assert rows[1].started_on is None and rows[1].expected_completion_on is None
    assert rows[2].kind.label_text == "cut_back_youth_recruitment"


def test_empty_board_request_list(tmp_path: Path) -> None:
    with open_fm27(requests_path(tmp_path, club_block())) as save:
        assert len(save.board_requests()) == 0


@pytest.mark.parametrize("data", [club_block(senior_team=44), club_block(declared_count=1)])
def test_rejects_unbounded_board_requests(tmp_path: Path, data: bytes) -> None:
    with (
        open_fm27(requests_path(tmp_path, data)) as save,
        pytest.raises(fmsave.ReaderCheckError, match="board request"),
    ):
        save.board_requests()


@pytest.mark.parametrize("schema, expected", [(SCHEMA, [("ok", 1)]), (36, [])])
def test_board_request_validation_only_runs_on_supported_schema(
    tmp_path: Path, schema: int, expected: list[tuple[str, int]]
) -> None:
    path = requests_path(tmp_path, club_block(request(3018, pending_at=TODAY)), schema=schema)
    with open_fm27(path) as save:
        report = fmsave.validate_save(save)
    actual = [(r.status, r.record_count) for r in report.readers if r.reader == "board_requests"]
    assert actual == expected


def test_board_requests_export_keeps_unmapped_kind(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = requests_path(tmp_path, club_block(request(3456, pending_at=TODAY)))
    assert (
        cli.main(["export", str(path), "board-requests", "--managed-club", "--format", "json"]) == 0
    )
    row = json.loads(capsys.readouterr().out)[0]
    assert (row["kind"], row["kind_code"], row["status"]) == ("unknown", 3456, "pending")
