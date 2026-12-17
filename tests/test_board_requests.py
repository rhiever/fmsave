from __future__ import annotations

import json
import struct
from contextlib import AbstractContextManager
from datetime import date
from pathlib import Path

import pytest

import fmsave
from fmsave import cli
from fmsave._context import SaveContext
from fmsave.readers.board_requests import read_board_requests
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
FM27_27_2_BUILD = "27.2.0+2531741"
NEWS_SCHEMA = 2964
CHAIR_SELECTOR = 991
REQUEST_DIALOGUE = 851
REPLY_AT = packed_date(190, 2032, 12)
REJECTION_TEMPLATE = b"tacn\x01\x12\x52\x04tcsn\x01\x02"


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
    summary_date: bytes = TODAY,
    news: bytes | None = None,
    news_schema: int = NEWS_SCHEMA,
) -> Path:
    humans = section_body(
        ".dat", humans_schema, struct.pack("<HI", human_count, MANAGER_SELECTOR) + bytes(8)
    )
    manager = section_body(".dat", schema, data)
    sections = [SectionFrame("humans", humans), SectionFrame("manager_manager", manager)]
    if news is not None:
        sections.append(SectionFrame("news", section_body(".dat", news_schema, news)))
    return fm27_fragment(
        tmp_path,
        build=build,
        summary_date=summary_date,
        game_db=career_game_db()[8:],
        managed_club=("Northbridge", NORTHBRIDGE_UID),
        extra_sections=tuple(sections),
    )


def pending_training_request(when: bytes = REPLY_AT, *, kind: int = 3004) -> bytes:
    row = bytearray(request(kind, first=YESTERDAY, pending_at=when))
    for offset, person in ((2, CHAIR_SELECTOR), (12, MANAGER_SELECTOR)):
        row[offset : offset + 10] = (
            b"\x01"
            + person.to_bytes(3, "little")
            + b"\x01\x01"
            + NORTHBRIDGE_TEAM_A.to_bytes(3, "little")
            + b"\x18"
        )
    struct.pack_into("<I", row, 37, REQUEST_DIALOGUE)
    return bytes(row)


def board_reply(
    *,
    kind: int = 233,
    when: bytes = REPLY_AT,
    article: int = 31,
    manager: int = MANAGER_SELECTOR,
    chair: int = CHAIR_SELECTOR,
    team: int = NORTHBRIDGE_TEAM_A,
    dialogue: int = REQUEST_DIALOGUE,
    request_kind: int = 3004,
    template: bytes = REJECTION_TEMPLATE,
    response: bool = False,
) -> bytes:
    header = struct.pack("<H4sIBBB", kind, when, article, 0x12, 0xC2, response)
    return (
        header
        + (b"\x01ocrbpser" + bytes(29) if response else b"")
        + struct.pack("<2xI19x", chair)
        + template
        + bytes(12)
        + struct.pack("<BB2xI2x", 0x46, 7, team)
        + struct.pack("<IHB", manager, request_kind, 2)
        + struct.pack("<I6xI", chair, dialogue)
        + bytes(8)
    )


def board_news(
    *stories: bytes,
    owner: int = MANAGER_SELECTOR,
    club: int = CLUB_INDEX,
    world: bytes = b"",
    repeat_trailer: bool = False,
    declared_count: int | None = None,
) -> bytes:
    trailer = b"\xff\xff" + b"\x00\x00\xff\xff" * 5
    return (
        struct.pack("<6xIH", 900, len(stories) if declared_count is None else declared_count)
        + b"".join(stories)
        + trailer
        + (trailer if repeat_trailer else b"")
        + struct.pack("<I", bool(world))
        + world
        + struct.pack("<14xIBI16x", owner, 0, club)
    )


@pytest.mark.parametrize("response", [False, True])
def test_board_requests_omit_a_pending_request_after_its_delivered_rejection(
    tmp_path: Path, response: bool
) -> None:
    path = requests_path(
        tmp_path,
        club_block(
            pending_training_request(),
            request(3004, first=YESTERDAY, finish=FUTURE),
        ),
        build=OBJECTIVE_BUILD,
        summary_date=packed_date(190, 2032, 12),
        news=board_news(board_reply(response=response)),
    )
    with open_fm27(path) as save:
        assert [row.status.value for row in save.board_requests()] == ["in_progress"]


@pytest.mark.parametrize(
    "news",
    [
        None,
        b"truncated",
        board_news(),
        board_news(board_reply(article=0)),
        board_news(board_reply(article=900)),
        board_news(board_reply(kind=234)),
        board_news(
            board_reply(kind=115, template=REJECTION_TEMPLATE.replace(b"\x52\x04", b"\x59\x02"))
        ),
        board_news(board_reply(template=REJECTION_TEMPLATE.replace(b"\x52\x04", b"\x59\x02"))),
        board_news(board_reply(when=packed_date(190, 2032, 13))),
        board_news(board_reply(manager=992)),
        board_news(board_reply(chair=992)),
        board_news(board_reply(team=NORTHBRIDGE_TEAM_B)),
        board_news(board_reply(dialogue=REQUEST_DIALOGUE + 1)),
        board_news(board_reply(request_kind=3005)),
        board_news(board_reply(), owner=992),
        board_news(board_reply(), club=CLUB_INDEX + 1),
        board_news(board_reply(), board_reply(article=32)),
        board_news(board_reply(), repeat_trailer=True),
        board_news(world=board_reply()),
    ],
)
def test_board_requests_keep_pending_when_rejection_is_unproven(
    tmp_path: Path, news: bytes | None
) -> None:
    path = requests_path(
        tmp_path,
        club_block(pending_training_request()),
        build=OBJECTIVE_BUILD,
        summary_date=packed_date(190, 2032, 12),
        news=news,
    )
    with open_fm27(path) as save:
        assert [row.status.value for row in save.board_requests()] == ["pending"]


def test_board_requests_keep_duplicate_pending_request_identities(tmp_path: Path) -> None:
    path = requests_path(
        tmp_path,
        club_block(pending_training_request(), pending_training_request()),
        build=OBJECTIVE_BUILD,
        summary_date=packed_date(190, 2032, 12),
        news=board_news(board_reply()),
    )
    with open_fm27(path) as save:
        assert [row.status.value for row in save.board_requests()] == ["pending", "pending"]


@pytest.mark.parametrize("declared_count", [0, 0xFFFF])
def test_board_requests_ignore_rejections_outside_a_plausible_news_group(
    tmp_path: Path, declared_count: int
) -> None:
    path = requests_path(
        tmp_path,
        club_block(pending_training_request()),
        build=OBJECTIVE_BUILD,
        summary_date=packed_date(190, 2032, 12),
        news=board_news(board_reply(), declared_count=declared_count),
    )
    with open_fm27(path) as save:
        assert [row.status.value for row in save.board_requests()] == ["pending"]


@pytest.mark.parametrize(
    ("build", "news_schema", "human_count", "summary_date", "request_kind"),
    [
        (BUILD, NEWS_SCHEMA, 1, packed_date(190, 2032, 12), 3004),
        (OBJECTIVE_BUILD, NEWS_SCHEMA + 1, 1, packed_date(190, 2032, 12), 3004),
        (OBJECTIVE_BUILD, NEWS_SCHEMA, 2, packed_date(190, 2032, 12), 3004),
        (OBJECTIVE_BUILD, NEWS_SCHEMA, 1, packed_date(190, 2032, 11), 3004),
        (OBJECTIVE_BUILD, NEWS_SCHEMA, 1, packed_date(190, 2032, 12), 3005),
    ],
)
def test_board_requests_skip_news_outside_the_supported_expired_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: str,
    news_schema: int,
    human_count: int,
    summary_date: bytes,
    request_kind: int,
) -> None:
    path = requests_path(
        tmp_path,
        club_block(pending_training_request(kind=request_kind)),
        build=build,
        summary_date=summary_date,
        news=board_news(board_reply(request_kind=request_kind)),
        news_schema=news_schema,
        human_count=human_count,
    )
    with open_fm27(path) as save:
        original = type(save._context).section

        def guarded_section(context: SaveContext, name: str) -> AbstractContextManager[bytes]:
            assert name != "news"
            return original(context, name)

        monkeypatch.setattr(type(save._context), "section", guarded_section)
        assert [row.status.value for row in save.board_requests()] == ["pending"]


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


@pytest.mark.parametrize(
    ("clock_slot", "due_slot", "live"),
    [(33, 34, True), (34, 34, False), (35, 34, False), (0, 0, False)],
)
def test_facility_work_on_its_scheduled_finish_day(
    tmp_path: Path, clock_slot: int, due_slot: int, live: bool
) -> None:
    finish = packed_date(190, 2032, due_slot)
    path = requests_path(
        tmp_path,
        club_block(
            request(3004, first=YESTERDAY, finish=finish),
            request(3005, first=YESTERDAY, finish=finish),
            request(3014, first=YESTERDAY, finish=finish),
        ),
        summary_date=packed_date(190, 2032, clock_slot),
    )
    with open_fm27(path) as save:
        assert [row.kind.raw for row in save.board_requests()] == (
            [3004, 3005, 3014] if live else [3014]
        )


def test_facility_work_keeps_the_finish_day_when_only_the_date_is_known() -> None:
    rows = read_board_requests(
        club_block(request(3004, first=YESTERDAY, finish=TODAY)),
        NORTHBRIDGE_UID,
        CLUB_INDEX,
        NORTHBRIDGE_TEAM_A,
        (NORTHBRIDGE_TEAM_A,),
        date(2032, 7, 8),
        "example.bin",
    )
    assert [row.status for row in rows] == [fmsave.BoardRequestStatus.IN_PROGRESS]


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


@pytest.mark.parametrize("build", [OBJECTIVE_BUILD, FM27_27_2_BUILD, "27.2.1+2536568"])
def test_competition_objectives_require_a_typed_target_in_the_competition_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], build: str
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
            competition_goal(2002, target_type=5),
            competition_goal(2003, competition_id=FIRST_COMPETITION_ID + (1 << 16)),
            competition_goal(2565, target_type=5),
            competition_goal(2565, competition_id=FIRST_COMPETITION_ID + (1 << 16)),
        ),
    )
    path = requests_path(tmp_path, data, build=build)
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
            (2001, FIRST_COMPETITION_ID, 1),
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
        "unknown",
    ]
    assert all(row["club_uid"] == NORTHBRIDGE_UID for row in rows)
    assert rows[0]["kind_code"] == 2565
    assert rows[-1]["kind_code"] == 2001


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
    [
        (BUILD, 35, 1),
        (OBJECTIVE_BUILD, 36, 1),
        (OBJECTIVE_BUILD, 35, 2),
        (FM27_27_2_BUILD, 36, 1),
        (FM27_27_2_BUILD, 35, 2),
        ("27.2.1+2536568", 36, 1),
        ("27.2.1+2536568", 35, 2),
        ("27.2.2+2537000", 35, 1),
    ],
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
