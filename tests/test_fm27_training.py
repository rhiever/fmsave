"""Fictional FM27 calendar fragments, built independently of production offsets."""

from __future__ import annotations

import json
import struct
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

import fmsave
from fmsave import _save, cli
from fmsave._errors import ReaderCheckError, UnsupportedGameError
from fmsave._layouts.fm26_26_3_2 import TRAINING as FM26_TRAINING
from fmsave.models.common import CodedValue
from fmsave.models.training import TeamTraining, TrainingSession
from fmsave.readers.training import (
    build_training_tables,
    find_training_layout,
    walk_training_blocks,
)
from fmsave.table import Table
from tests.fixtures.career import (
    MANAGER_PERSON_UID,
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_TEAM_B,
    NORTHBRIDGE_UID,
    PLAYER_A_PINDEX,
    STAFF_CONTRACTED_PERSON_ID,
    STAFF_CONTRACTED_UID,
    career_fragment,
)
from tests.fixtures.container import length_prefixed, packed_date, section_body

LAYOUT = replace(
    FM26_TRAINING,
    block_lead_byte=2,
    block_tail_bytes=32,
    block_trailer_bytes=4,
    day_block_bytes=8,
    day_block_lead_byte=4,
    week_name_offset=62,
    week_record_fixed_bytes=80,
    group_lead_byte=2,
    group_label_marker=None,
    session_labels_supported=True,
    coach_assignments_supported=True,
    session_code_names=(),
)
TEAMS = frozenset({NORTHBRIDGE_TEAM_A})


def fm27_day(sessions: tuple[int, int, int], last: int = 0) -> bytes:
    """One eight-byte day: its lead byte, three session codes and one byte after them."""
    return b"\x04" + struct.pack("<3H", *sessions) + bytes((last,))


def fm27_week(
    day: int, name: str, sessions: tuple[tuple[int, int, int], ...] = ((11, 10, 6),) * 7
) -> bytes:
    """Seven independently encoded eight-byte days, then the week's own label."""
    days = b"".join(fm27_day(day_sessions) for day_sessions in sessions)
    return b"\x0b" + packed_date(day, 2031) + b"\x01" + days + length_prefixed(name) + bytes(14)


def fm27_header_entry(person: int) -> bytes:
    """One thirteen-byte header entry: a lead byte, a fictional id and two words."""
    return b"\x01" + struct.pack("<III", person, 11, 22)


def fm27_group(number: int, label: str, selectors: tuple[int, ...]) -> bytes:
    """One mentoring group: lead byte 2, its number, its label with no marker, its members."""
    members = struct.pack(f"<I{len(selectors)}I", len(selectors), *selectors)
    return b"\x02" + struct.pack("<I", number) + length_prefixed(label) + members


def fm27_section(
    *,
    days: tuple[int, ...] = (48, 55),
    names: tuple[str, ...] = ("Example Light", "Example Balanced"),
    header_count: int = 0,
    header_entries: tuple[bytes, ...] = (),
    group_count: int | None = None,
    groups: tuple[bytes, ...] = (),
    trailer: bytes = bytes(4),
    entry_count: int = 1,
    coach_entries: tuple[bytes, ...] | None = None,
    claimed_weeks: int | None = None,
    team_id: int = NORTHBRIDGE_TEAM_A,
    updated_calendar: bool = False,
    week_extensions: tuple[bytes, ...] = (),
    tail_extension: bytes = b"",
) -> bytes:
    stored_header_count = header_count or len(header_entries)
    payload = struct.pack("<II", 581, 1) + bytes(10) + struct.pack("<I", stored_header_count)
    payload += b"".join(header_entries) + bytes((1, 0, 0))
    entries = (b"\x05" + bytes(13),) * entry_count if coach_entries is None else coach_entries
    payload += struct.pack("<IBI", team_id, 2, len(entries)) + b"".join(entries)
    payload += struct.pack("<I", len(days) if claimed_weeks is None else claimed_weeks)
    weeks = [fm27_week(day, name) for day, name in zip(days, names, strict=True)]
    if updated_calendar:
        weeks = [b"\x0c" + week[1:] + b"\x00" for week in weeks]
    if week_extensions:
        weeks = [
            week[:-1] + bytes((bool(extension),)) + extension
            for week, extension in zip(weeks, week_extensions, strict=True)
        ]
    payload += b"".join(weeks)
    stored_group_count = len(groups) if group_count is None else group_count
    tail = b"\x0a" + bytes(32) if updated_calendar else bytes(32)
    if tail_extension:
        tail = tail[:-1] + b"\x01" + tail_extension
    payload += tail + struct.pack("<I", stored_group_count) + b"".join(groups) + trailer
    return section_body(".dat", 32, payload)


def test_fm27_calendar_pairs_each_name_with_its_own_date() -> None:
    body = fm27_section()
    blocks, counts = walk_training_blocks(body, TEAMS, LAYOUT, "fictional.bin")

    assert len(blocks) == 1
    assert blocks[0].team_id == NORTHBRIDGE_TEAM_A
    assert [(week.week_start, week.schedule_name) for week in blocks[0].weeks] == [
        (date(2031, 2, 17), "Example Light"),
        (date(2031, 2, 24), "Example Balanced"),
    ]
    assert blocks[0].groups == ()
    assert counts.weeks == 2
    assert counts.week_steps == counts.seven_day_steps == 1
    assert counts.undated_weeks == 0
    assert counts.blocks_end == len(body)


def test_fm27_multiple_team_blocks_consume_variable_length_week_names() -> None:
    first = fm27_section(days=(48,), names=("Example Light",))
    second = fm27_section(
        days=(55,), names=("Example Récovery " + "E" * 40,), team_id=NORTHBRIDGE_TEAM_B
    )
    # Both builders independently place their first block after the 33-byte section header.
    body = first + b"\x00" + second[33:]
    blocks, counts = walk_training_blocks(
        body, frozenset({NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B}), LAYOUT, "fictional.bin"
    )
    assert [block.team_id for block in blocks] == [NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B]
    assert blocks[1].weeks[0].schedule_name == "Example Récovery " + "E" * 40
    assert counts.blocks_end == len(body)
    assert counts.weeks == 2
    assert counts.week_steps == 0


@pytest.mark.parametrize("build", ["27.2.0+2531741", "27.2.1+2536568"])
def test_fm27_27_2_training_reads_consecutive_named_weeks_and_team_blocks(build: str) -> None:
    first = fm27_section(updated_calendar=True)
    second = fm27_section(
        days=(62,), names=("Example Recovery",), team_id=NORTHBRIDGE_TEAM_B, updated_calendar=True
    )
    body = first + b"\x00" + second[33:]
    layout = find_training_layout(32, build)
    blocks, counts = walk_training_blocks(
        body, frozenset({NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B}), layout, "fictional.bin"
    )

    assert [block.team_id for block in blocks] == [NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B]
    assert [(week.week_start, week.schedule_name) for block in blocks for week in block.weeks] == [
        (date(2031, 2, 17), "Example Light"),
        (date(2031, 2, 24), "Example Balanced"),
        (date(2031, 3, 3), "Example Recovery"),
    ]
    assert [block.groups for block in blocks] == [(), ()]
    assert counts.blocks_end == len(body)


def test_fm27_claimed_entry_count_is_bounded_by_fragment() -> None:
    body = bytearray(fm27_section())
    struct.pack_into("<I", body, 38, 2**32 - 1)
    with pytest.raises(ReaderCheckError, match="entries"):
        walk_training_blocks(bytes(body), TEAMS, LAYOUT, "fictional.bin")


def test_fm27_nonseven_day_step_is_not_counted_as_verified() -> None:
    _blocks, counts = walk_training_blocks(
        fm27_section(days=(48, 56)), TEAMS, LAYOUT, "fictional.bin"
    )
    assert counts.week_steps == 1
    assert counts.seven_day_steps == 0


def test_the_registered_layout_is_the_one_these_fragments_are_built_for() -> None:
    assert find_training_layout(32, "27.0.0+2486695") == LAYOUT


def test_fm27_header_entries_are_stepped_over_to_the_first_block() -> None:
    entries = tuple(fm27_header_entry(person) for person in (101, 102, 103))
    blocks, counts = walk_training_blocks(
        fm27_section(header_entries=entries), TEAMS, LAYOUT, "fictional.bin"
    )
    plain_blocks, _counts = walk_training_blocks(fm27_section(), TEAMS, LAYOUT, "fictional.bin")
    assert counts.header_entries == 3
    assert blocks == plain_blocks


@pytest.mark.parametrize("missing_bytes", (1, 4))
def test_fm27_header_list_one_entry_short_parses_no_block(missing_bytes: int) -> None:
    entries = (fm27_header_entry(101), fm27_header_entry(102)[:-missing_bytes])
    blocks, _counts = walk_training_blocks(
        fm27_section(header_count=2, header_entries=entries), TEAMS, LAYOUT, "fictional.bin"
    )
    assert blocks == ()


@pytest.mark.parametrize("header_count", (1, 2**32 - 1))
def test_a_layout_without_header_support_rejects_it_before_its_shape(header_count: int) -> None:
    layout = replace(LAYOUT, header_entries_supported=False)
    with pytest.raises(UnsupportedGameError, match="header"):
        walk_training_blocks(
            fm27_section(header_count=header_count), TEAMS, layout, "fictional.bin"
        )


@pytest.mark.parametrize("group_count", (1, 2**32 - 1))
def test_a_layout_without_mentoring_support_rejects_it_before_its_shape(group_count: int) -> None:
    layout = replace(LAYOUT, mentoring_groups_supported=False)
    with pytest.raises(UnsupportedGameError, match="mentoring"):
        walk_training_blocks(fm27_section(group_count=group_count), TEAMS, layout, "fictional.bin")


@pytest.mark.parametrize("build", ("27.2.0+2531741", "27.2.1+2536568"))
def test_fm27_updated_calendar_walks_flagged_extensions(build: str) -> None:
    layout = find_training_layout(32, build)
    first = fm27_section(
        updated_calendar=True,
        week_extensions=(b"\x07", b"\x04"),
        tail_extension=b"\x03" + bytes(range(8)),
        groups=(fm27_group(1, "Example Group", (4,)),),
    )
    second = fm27_section(updated_calendar=True, team_id=NORTHBRIDGE_TEAM_B)
    body = first + b"\x00" + second[33:]

    blocks, counts = walk_training_blocks(
        body, frozenset({NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B}), layout, "fictional.bin"
    )

    assert [block.team_id for block in blocks] == [NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B]
    assert [week.schedule_name for week in blocks[0].weeks] == [
        "Example Light",
        "Example Balanced",
    ]
    assert [block.groups for block in blocks] == [((1, "Example Group", (4,)),), ()]
    assert (counts.weeks, counts.seven_day_steps, counts.blocks_end) == (4, 2, len(body))


def test_fm27_mentoring_groups_read_with_labels_and_members_before_the_trailer() -> None:
    groups = (fm27_group(1, "Example Group 1", (7, 3, 12)), fm27_group(2, "Example Group 2", (5,)))
    body = fm27_section(groups=groups)
    blocks, counts = walk_training_blocks(body, TEAMS, LAYOUT, "fictional.bin")

    assert blocks[0].groups == ((1, "Example Group 1", (7, 3, 12)), (2, "Example Group 2", (5,)))
    assert [week.schedule_name for week in blocks[0].weeks] == [
        "Example Light",
        "Example Balanced",
    ]
    assert counts.blocks_end == len(body)


def test_fm27_blocks_after_one_with_groups_are_still_walked() -> None:
    first = fm27_section(days=(48,), names=("Example Light",), groups=(fm27_group(1, "G", (4,)),))
    second = fm27_section(days=(55,), names=("Example Balanced",), team_id=NORTHBRIDGE_TEAM_B)
    body = first + b"\x00" + second[33:]
    blocks, counts = walk_training_blocks(
        body, frozenset({NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B}), LAYOUT, "fictional.bin"
    )
    assert [block.team_id for block in blocks] == [NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B]
    assert [block.groups for block in blocks] == [((1, "G", (4,)),), ()]
    assert counts.blocks_end == len(body)


@pytest.mark.parametrize("trailer", (b"\x05\x00\x00\x00", b"\x00\x00\x00\x80"))
def test_fm27_block_trailer_that_is_not_zero_is_stepped_over_and_counted(trailer: bytes) -> None:
    first = fm27_section(
        days=(48,), names=("Example Light",), groups=(fm27_group(1, "G", (4,)),), trailer=trailer
    )
    second = fm27_section(days=(55,), names=("Example Balanced",), team_id=NORTHBRIDGE_TEAM_B)
    body = first + b"\x00" + second[33:]
    blocks, counts = walk_training_blocks(
        body, frozenset({NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B}), LAYOUT, "fictional.bin"
    )
    assert [block.team_id for block in blocks] == [NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B]
    assert [block.groups for block in blocks] == [((1, "G", (4,)),), ()]
    assert (counts.nonzero_trailers, counts.blocks_end) == (1, len(body))


def test_fm27_zero_block_trailers_count_none() -> None:
    _, counts = walk_training_blocks(fm27_section(), TEAMS, LAYOUT, "fictional.bin")
    assert counts.nonzero_trailers == 0


@pytest.mark.parametrize("trailer_bytes", (0, 3))
def test_fm27_block_trailer_cut_short_is_rejected(trailer_bytes: int) -> None:
    body = fm27_section(trailer=bytes(trailer_bytes))
    with pytest.raises(ReaderCheckError, match="trailer"):
        walk_training_blocks(body, TEAMS, LAYOUT, "fictional.bin")


def test_fm27_group_with_the_fm26_lead_byte_is_rejected() -> None:
    group = b"\x01" + fm27_group(1, "Example Group 1", (7,))[1:]
    with pytest.raises(ReaderCheckError, match="mentoring group starts"):
        walk_training_blocks(fm27_section(groups=(group,)), TEAMS, LAYOUT, "fictional.bin")


def test_fm27_group_with_an_fm26_label_marker_is_rejected() -> None:
    group = fm27_group(1, "Example Group 1", (7,))
    marked = group[:5] + b"\x04" + group[5:]
    with pytest.raises(ReaderCheckError, match="label"):
        walk_training_blocks(fm27_section(groups=(marked,)), TEAMS, LAYOUT, "fictional.bin")


def test_fm27_group_claiming_more_members_than_the_cap_is_rejected() -> None:
    group = bytearray(fm27_group(1, "Example Group 1", (7,)))
    struct.pack_into("<I", group, 5 + 4 + len("Example Group 1"), LAYOUT.most_members_per_group + 1)
    with pytest.raises(ReaderCheckError, match="members"):
        walk_training_blocks(fm27_section(groups=(bytes(group),)), TEAMS, LAYOUT, "fictional.bin")


@pytest.mark.parametrize("offset", (42, 60, 65, 66))
def test_fm27_bad_entry_week_marker_or_day_lead_is_rejected(offset: int) -> None:
    # First entry starts at42, first week at60, marker at65, first day at66.
    body = bytearray(fm27_section())
    body[offset] ^= 0x01
    with pytest.raises(ReaderCheckError):
        walk_training_blocks(bytes(body), TEAMS, LAYOUT, "fictional.bin")


def test_fm27_wrong_block_lead_never_yields_a_calendar() -> None:
    body = bytearray(fm27_section())
    body[37] = 1
    blocks, counts = walk_training_blocks(bytes(body), TEAMS, LAYOUT, "fictional.bin")
    assert blocks == ()
    assert counts.blocks_end == 33


@pytest.mark.parametrize("claimed_weeks", (3, 2**32 - 1))
def test_fm27_week_count_cannot_run_beyond_fragment(claimed_weeks: int) -> None:
    with pytest.raises(ReaderCheckError):
        walk_training_blocks(
            fm27_section(claimed_weeks=claimed_weeks), TEAMS, LAYOUT, "fictional.bin"
        )


@pytest.mark.parametrize("length", (0, 29, 42, 61, 125, 145))
def test_fm27_truncated_header_entry_or_week_is_rejected(length: int) -> None:
    with pytest.raises(ReaderCheckError):
        walk_training_blocks(fm27_section()[:length], TEAMS, LAYOUT, "fictional.bin")


def test_unknown_library_exports_null_with_zero_coverage(tmp_path: Path) -> None:
    blocks, counts = walk_training_blocks(fm27_section(), TEAMS, LAYOUT, "fictional.bin")
    path = career_fragment().write(tmp_path / "fictional.bin")
    with fmsave.open(path) as save:
        rows, groups, stats = build_training_tables(
            blocks,
            None,
            save._context.club_index(),
            save._context.player_records(),
            save.players(),
            NORTHBRIDGE_UID,
            counts,
        )
    table = Table(rows, TeamTraining)
    assert len(table) == 1
    assert table[0].schedule_library is None
    assert groups == ()
    assert stats.library_entries == 0
    assert table.coverage["schedule_library"] == 0.0
    assert table.to_dicts(json_ready=True)[0]["schedule_library"] is None
    output = tmp_path / "training.json"
    table.write_json(output)
    assert json.loads(output.read_text())[0]["schedule_library"] is None


def test_known_empty_library_stays_distinct_from_unsupported() -> None:
    row = TeamTraining(NORTHBRIDGE_TEAM_A, NORTHBRIDGE_UID, "Northbridge FC", 0, (), ())
    table = Table((row,), TeamTraining)
    assert table.to_dicts(json_ready=True)[0]["schedule_library"] == []
    assert table.coverage["schedule_library"] == 1.0


# A fictional week in the shape the Training screen shows: training, a match, travel and rest,
# and two codes the enum does not name, which keep their raw number.
FICTIONAL_FM27_WEEK = (
    (304, 6, 1),
    (302, 5, 0),
    (300, 500, 300),
    (301, 300, 300),
    (200, 7, 2),
    (402, 500, 402),
    (303, 104, 300),
)


def test_fm27_sessions_carry_their_names_and_unnamed_codes_keep_their_raw_number() -> None:
    week = fm27_week(48, "Example Light", FICTIONAL_FM27_WEEK)
    payload = struct.pack("<II", 581, 1) + bytes(10) + struct.pack("<I", 0) + bytes((1, 0, 0))
    payload += struct.pack("<IBI", NORTHBRIDGE_TEAM_A, 2, 0) + struct.pack("<I", 1) + week
    payload += bytes(32) + struct.pack("<I", 0) + bytes(4)
    blocks, _counts = walk_training_blocks(
        section_body(".dat", 32, payload), TEAMS, LAYOUT, "fictional.bin"
    )

    days = blocks[0].weeks[0].days
    assert [day.day for day in days] == [date(2031, 2, 17 + offset) for offset in range(7)]
    assert [tuple(session.raw for session in day.sessions) for day in days] == list(
        FICTIONAL_FM27_WEEK
    )
    assert days[2].sessions == (
        CodedValue(TrainingSession.REST, 300),
        CodedValue(TrainingSession.MATCH, 500),
        CodedValue(TrainingSession.REST, 300),
    )
    assert [session.label for session in days[5].sessions] == [
        TrainingSession.TRAVEL,
        TrainingSession.MATCH,
        TrainingSession.TRAVEL,
    ]
    assert [session.label for session in days[6].sessions] == [
        TrainingSession.CONDITIONING,
        TrainingSession.UNKNOWN,
        TrainingSession.REST,
    ]
    assert days[6].sessions[1].raw == 104
    assert days[0].sessions[0] == CodedValue(TrainingSession.UNKNOWN, 304)


def test_fm27_byte_after_a_days_sessions_is_not_read_as_a_session() -> None:
    plain = fm27_section()
    marked = bytearray(plain)
    # The first week's first day starts at 66; its byte after the three codes is at 73.
    marked[73] = 0xFF
    plain_blocks, _counts = walk_training_blocks(plain, TEAMS, LAYOUT, "fictional.bin")
    marked_blocks, _counts = walk_training_blocks(bytes(marked), TEAMS, LAYOUT, "fictional.bin")

    assert marked_blocks[0].weeks[0].days == plain_blocks[0].weeks[0].days
    assert [session.raw for session in plain_blocks[0].weeks[0].days[0].sessions] == [11, 10, 6]


def coach_entry(selector: int, flags: tuple[int, ...]) -> bytes:
    return struct.pack("<BI9B", 5, selector, *flags)


@pytest.mark.parametrize("enabled", (True, False))
def test_training_export_keeps_coach_assignments_by_team(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    # Reuse the synthetic career's clubs, person headers and manager, varying only the
    # training layout and section. The Save reader and CLI do the real joins and export.
    monkeypatch.setattr(_save, "find_training_layout", lambda _schema, _build: LAYOUT)
    selector = STAFF_CONTRACTED_PERSON_ID + 1
    player_selector = PLAYER_A_PINDEX + 1
    entry = coach_entry(selector, (0, 0, 1, 0, int(enabled), 1, 0, 0, 0))
    unmatched = coach_entry(player_selector, (0,) * 9)
    first = fm27_section(coach_entries=(entry, unmatched))
    second = fm27_section(
        team_id=NORTHBRIDGE_TEAM_B,
        coach_entries=(coach_entry(MANAGER_SELECTOR, (1,) * 9),),
    )
    section = first + bytes(1) + second[33:]
    path = career_fragment(training_section=section).write(tmp_path / "fictional.bin")

    output = tmp_path / "training.json"
    assert (
        cli.main(
            [
                "export",
                str(path),
                "training",
                "--managed-club",
                "--format",
                "json",
                "-o",
                str(output),
            ]
        )
        == cli.EXIT_OK
    )

    rows = json.loads(output.read_text())
    assert [row["team_id"] for row in rows] == [NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B]
    categories = ["defending_tactical", "possession_tactical", "possession_technical"]
    codes = [2, 4, 5]
    if not enabled:
        del categories[1]
        del codes[1]
    assert rows[0]["coach_assignments"] == [
        {
            "staff_uid": STAFF_CONTRACTED_UID,
            "person_selector": selector,
            "categories": categories,
            "categories_code": codes,
        },
        {
            "staff_uid": None,
            "person_selector": player_selector,
            "categories": [],
            "categories_code": [],
        },
    ]
    assert rows[1]["coach_assignments"] == [
        {
            "staff_uid": MANAGER_PERSON_UID,
            "person_selector": MANAGER_SELECTOR,
            "categories": [
                "fitness",
                "goalkeeping",
                "defending_tactical",
                "defending_technical",
                "possession_tactical",
                "possession_technical",
                "attacking_tactical",
                "attacking_technical",
                "set_pieces",
            ],
            "categories_code": list(range(9)),
        },
    ]


def test_empty_and_unsupported_assignment_lists_are_distinct() -> None:
    good = coach_entry(301, (0, 0, 1, 0, 1, 0, 0, 0, 0))
    invalid_flag = coach_entry(302, (0, 0, 1, 0, 2, 0, 0, 0, 0))
    for entries, expected in (((), ()), ((good, invalid_flag), None), ((good, good), None)):
        section = fm27_section(coach_entries=entries)
        blocks, counts = walk_training_blocks(section, TEAMS, LAYOUT, "fictional.bin")
        assert blocks[0].coach_entries == expected
        assert counts.weeks == 2

    unsupported = replace(LAYOUT, coach_assignments_supported=False)
    section = fm27_section(coach_entries=(good,))
    blocks, _ = walk_training_blocks(section, TEAMS, unsupported, "fictional.bin")
    assert blocks[0].coach_entries is None
