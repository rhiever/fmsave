from __future__ import annotations

import json
import struct
from datetime import date
from pathlib import Path

import pytest

import fmsave
from fmsave import cli
from tests.fixtures.career import (
    FIRST_COMPETITION_DATABASE_ID,
    FIRST_COMPETITION_ID,
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_TEAM_B,
    NORTHBRIDGE_UID,
    SECOND_COMPETITION_ID,
    career_game_db,
)
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.test_fm27_experimental import BUILD, fm27_fragment
from tests.test_player_promises import open_fm27

SCHEMA = 35
CLUB_INDEX = 1
NULL_DATE = packed_date(1, 1900)
TODAY = packed_date(190, 2032)
FUTURE = packed_date(204, 2032)
YESTERDAY = packed_date(189, 2032)
OBJECTIVE_BUILD = "27.1.1+2511875"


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
    goals: tuple[bytes, ...] | None = None,
    declared_goals: int | None = None,
) -> bytes:
    base_goal = bytearray(35)
    base_goal[2] = 1
    base_goal[15] = 2
    base_goal[18] = 1
    goal_descriptor = b"\x01\x04" + bytes(22)
    goal = b"\x01\x07" + goal_descriptor + b"\x00\x00\x01" + base_goal
    if goals is None:
        goals = (goal,)
    goal_count = len(goals) if declared_goals is None else declared_goals
    footer = bytes(1) + goal_descriptor + NULL_DATE * 3 + bytes(62)
    count = len(requests) if declared_count is None else declared_count
    return (
        b"\x01\x05"
        + struct.pack("<I", selector)
        + TODAY
        + bytes([goal_count])
        + b"".join(goals)
        + struct.pack("<I", count)
        + b"".join(requests)
        + footer
        + struct.pack("<I", senior_team)
    )


def requests_path(
    tmp_path: Path,
    data: bytes,
    *,
    schema: int = SCHEMA,
    build: str = BUILD,
    human_count: int = 1,
    humans_schema: int = 24,
) -> Path:
    humans = section_body(
        ".dat", humans_schema, struct.pack("<HI", human_count, MANAGER_SELECTOR) + bytes(8)
    )
    manager = section_body(".dat", schema, data)
    return fm27_fragment(
        tmp_path,
        build=build,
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


def test_board_requests_name_youth_facility_upgrades(tmp_path: Path) -> None:
    path = requests_path(tmp_path, club_block(request(3005, first=YESTERDAY, finish=FUTURE)))
    with open_fm27(path) as save:
        (row,) = save.board_requests()
    assert row.kind.label_text == "improve_youth_facilities"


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


def competition_goal(
    kind: int,
    competition_id: int = FIRST_COMPETITION_ID,
    *,
    target_type: int = 25,
    audience_code: int = 1,
    extended: bool = False,
) -> bytes:
    goal = bytearray(35)
    goal[2] = audience_code
    goal[15] = 2
    goal[16:18] = struct.pack("<H", kind)
    goal[18] = 1
    goal[19:23] = competition_id.to_bytes(3, "little") + bytes([target_type])
    goal[5:9] = NULL_DATE
    goal[23:31] = TODAY + FUTURE
    if extended:
        return b"\x01\x07\x00\x01\x04" + bytes(22) + b"\x00\x01" + goal
    return bytes(goal)


def test_competition_objectives_require_a_typed_target_in_the_competition_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = club_block(
        request(3018),
        goals=(
            competition_goal(2565, extended=True),
            competition_goal(1802, SECOND_COMPETITION_ID, audience_code=2),
            competition_goal(265, SECOND_COMPETITION_ID),
            competition_goal(1803, SECOND_COMPETITION_ID),
            competition_goal(1825, SECOND_COMPETITION_ID),
            competition_goal(2596),
            competition_goal(2001),
            competition_goal(2565, target_type=5),
            competition_goal(2565, competition_id=FIRST_COMPETITION_ID + (1 << 16)),
        ),
    )
    path = requests_path(tmp_path, data, build=OBJECTIVE_BUILD)
    with open_fm27(path) as save:
        table = save.competition_objectives()
        assert table is save.competition_objectives()
        assert [(row.kind.raw, row.competition_id, row.audience_code) for row in table] == [
            (2565, FIRST_COMPETITION_ID, 1),
            (1802, SECOND_COMPETITION_ID, 2),
            (265, SECOND_COMPETITION_ID, 1),
            (1803, SECOND_COMPETITION_ID, 1),
            (1825, SECOND_COMPETITION_ID, 1),
            (2596, FIRST_COMPETITION_ID, 1),
        ]
    assert (
        cli.main(
            ["export", str(path), "competition-objectives", "--managed-club", "--format", "json"]
        )
        == 0
    )
    rows = json.loads(capsys.readouterr().out)
    assert [row["kind"] for row in rows] == [
        "challenge_for_league_title",
        "reach_latter_stages",
        "challenge_for_cup",
        "reach_knockout_stage",
        "be_competitive",
        "avoid_relegation",
    ]
    assert all(row["club_uid"] == NORTHBRIDGE_UID for row in rows)
    assert rows[0]["kind_code"] == 2565


@pytest.mark.parametrize(
    "data",
    [
        club_block(goals=(competition_goal(2565),), declared_goals=2),
        club_block(goals=(competition_goal(2565),), senior_team=44),
        club_block(goals=()) * 2,
    ],
    ids=["wrong-goal-count", "wrong-senior-team", "ambiguous-club-block"],
)
def test_rejects_competition_objectives_without_an_owned_block(tmp_path: Path, data: bytes) -> None:
    with (
        open_fm27(requests_path(tmp_path, data, build=OBJECTIVE_BUILD)) as save,
        pytest.raises(fmsave.ReaderCheckError, match="competition objective"),
    ):
        save.competition_objectives()


@pytest.mark.parametrize(
    ("build", "schema", "human_count"),
    [(BUILD, 35, 1), (OBJECTIVE_BUILD, 36, 1), (OBJECTIVE_BUILD, 35, 2)],
)
def test_competition_objectives_require_a_supported_single_manager_save(
    tmp_path: Path, build: str, schema: int, human_count: int
) -> None:
    path = requests_path(
        tmp_path, club_block(), build=build, schema=schema, human_count=human_count
    )
    with (
        open_fm27(path) as save,
        pytest.raises(fmsave.UnsupportedGameError, match="competition objective"),
    ):
        save.competition_objectives()


@pytest.mark.parametrize("human_count", [0, 1])
def test_competition_objectives_can_be_empty(tmp_path: Path, human_count: int) -> None:
    path = requests_path(
        tmp_path, club_block(goals=()), build=OBJECTIVE_BUILD, human_count=human_count
    )
    with open_fm27(path) as save:
        assert not save.competition_objectives()


def test_competition_objectives_reject_unverified_humans_layout(tmp_path: Path) -> None:
    path = requests_path(tmp_path, club_block(), build=OBJECTIVE_BUILD, humans_schema=23)
    with (
        open_fm27(path) as save,
        pytest.raises(fmsave.UnsupportedGameError, match="competition objective"),
    ):
        save.competition_objectives()


def test_competition_objectives_take_names_from_the_competition_table(tmp_path: Path) -> None:
    path = requests_path(
        tmp_path, club_block(goals=(competition_goal(2565),)), build=OBJECTIVE_BUILD
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(
            path, competition_names={FIRST_COMPETITION_DATABASE_ID: "Example League"}
        )
    with save:
        (objective,) = save.competition_objectives()
        assert objective.competition_name == "Example League"
