"""Fictional extended FM27 lines: no save bytes or real identities."""

from __future__ import annotations

import dataclasses
import io
import struct
from pathlib import Path

import pytest

import fmsave
from fmsave import PlayerSeasonStats, field_status
from fmsave._errors import ReaderCheckError
from fmsave._layouts import SeasonStatsLayout
from fmsave._layouts.fm26_26_3_2 import SEASON_STATS as FM26_LAYOUT
from fmsave._layouts.fm27_27_0_0 import BUILD as BASE_BUILD
from fmsave._layouts.fm27_27_1_0 import BUILD as PATCH_BUILD
from fmsave._layouts.fm27_27_1_1 import BUILD as LATEST_BUILD
from fmsave._layouts.fm27_27_2_0 import BUILD as UPDATE_2_BUILD
from fmsave._layouts.fm27_27_2_1 import BUILD as UPDATE_2_HOTFIX_BUILD
from fmsave.export import flatten_dict, record_to_dict, write_csv
from fmsave.readers.season_stats import (
    SeasonPlayer,
    build_season_stats,
    decode_season_line,
    find_season_stats_layout,
    walk_season_stats,
)
from tests.fixtures.container import SectionFrame, section_body, zstd
from tests.fixtures.season_stats import SECTION_SCHEMA, ExampleRecord, season_stats_body, stat_line
from tests.test_fm27_experimental import UNREGISTERED_BUILD
from tests.test_fm27_player_partial import fm27_player_path

VERIFIED_FIELDS = ("player_of_the_match", "saves_held", "saves_parried", "saves_tipped")
MATCHED_SEASON_COUNTS = (
    "starts",
    "substitute_appearances",
    "minutes",
    "goals",
    "assists",
    "clean_sheets",
    "goals_allowed",
)
PRESSURE_FIELDS = (
    "pressures_attempted",
    "pressures_completed",
    "pressures_attempted_per_90",
    "pressures_completed_per_90",
)


def extended_layout() -> SeasonStatsLayout:
    return dataclasses.replace(
        FM26_LAYOUT,
        line_marker=b"\x01\x07",
        line_bytes=155,
        unsupported_fields=("goals_outside_box",),
        require_unique_keys=True,
    )


def as_extended_line(line: bytes) -> bytes:
    return b"\x01\x07" + line[2:] + bytes(range(16))


def extended_line() -> bytes:
    return as_extended_line(
        stat_line(
            starts=2,
            minutes=180,
            goals=1,
            minutes_since_last_goal=311,
            goals_outside_box=7,
            pressures_attempted=31,
            pressures_completed=19,
            expected_goals=1.25,
            passes_attempted=87,
            passes_completed=70,
        )
    )


def extended_body(*, key: int = 12) -> bytes:
    slots = (None, extended_line(), None, None, None, extended_line(), None, None)
    return season_stats_body([ExampleRecord(key=key, own_slots=slots)])


def test_extended_lines_omit_only_explicitly_unsupported_metrics() -> None:
    layout = extended_layout()
    body = extended_body()
    walk = walk_season_stats(body, layout, "example.bin")
    rows, stats = build_season_stats(
        walk, body, {11: SeasonPlayer(900001, "Alex Example", 70001, False)}, {}, {}, layout
    )
    assert len(rows) == 2
    assert stats.overall_sums_competitions == 1
    assert stats.minutes_in_range == 2
    assert [row.minutes_since_last_goal for row in rows] == [None, 311]
    for row in rows:
        assert row.goals == 1
        assert row.expected_goals == 1.25
        assert row.passes_completed == 70
        assert row.goals_outside_box is None
        assert row.pass_completion_percent == pytest.approx(70 / 87 * 100)


@pytest.mark.parametrize("build", (BASE_BUILD, UPDATE_2_BUILD, UPDATE_2_HOTFIX_BUILD))
def test_current_fm27_clearances_are_read_for_both_roles(build: str) -> None:
    layout = find_season_stats_layout(build)
    played = as_extended_line(stat_line(starts=2, minutes=180, word_95=24, word_35=7))
    no_clearances = as_extended_line(stat_line(starts=1, minutes=90))
    unplayed = as_extended_line(stat_line())
    body = season_stats_body(
        [
            ExampleRecord(key=12, own_slots=(played, no_clearances, unplayed) + (None,) * 5),
            ExampleRecord(key=13, own_slots=(played,) + (None,) * 7),
        ]
    )
    walk = walk_season_stats(body, layout, "example.bin")
    players = {
        11: SeasonPlayer(900001, "Alex Example", 70001, True),
        12: SeasonPlayer(900002, "Sam Example", 70001, False),
    }
    rows, _ = build_season_stats(walk, body, players, {}, {}, layout)
    keeper, zero, inactive, outfield = rows
    assert (keeper.clearances, keeper.clearances_per_90, keeper.saves_held) == (24, 12.0, 7)
    exported = flatten_dict(record_to_dict(keeper, json_ready=True))
    csv_output = io.StringIO(newline="")
    write_csv((exported,), ("clearances", "clearances_per_90"), csv_output)
    assert csv_output.getvalue() == "clearances,clearances_per_90\r\n24,12.0\r\n"
    assert (zero.clearances, zero.clearances_per_90) == (0, 0.0)
    assert (inactive.clearances, inactive.clearances_per_90) == (0, None)
    assert (outfield.clearances, outfield.clearances_per_90, outfield.saves_held) == (
        24,
        12.0,
        None,
    )


@pytest.mark.parametrize("build", (UPDATE_2_HOTFIX_BUILD, UPDATE_2_BUILD, UNREGISTERED_BUILD))
def test_goalkeeper_expected_goals_prevented_on_performance_screen(build: str) -> None:
    layout = find_season_stats_layout(build)
    line = bytearray(
        as_extended_line(
            stat_line(
                starts=2, minutes=180, goals_allowed=3, word_71=425, expected_goals_prevented=-0.5
            )
        )
    )
    struct.pack_into("<H", line, 57, 250)
    zero = as_extended_line(
        stat_line(starts=1, minutes=90, goals_allowed=2, expected_goals_prevented=-0.25)
    )
    missing = as_extended_line(stat_line(starts=1, minutes=90, goals_allowed=2))
    other_detail = bytearray(missing)
    struct.pack_into("<H", other_detail, 57, 200)
    body = season_stats_body(
        [
            ExampleRecord(
                key=12,
                own_slots=(None, bytes(line), zero, missing, bytes(other_detail)) + (None,) * 3,
            ),
            ExampleRecord(key=13, own_slots=(None, bytes(line)) + (None,) * 6),
        ]
    )
    walk = walk_season_stats(body, layout, "example.bin")
    players = {
        11: SeasonPlayer(900001, "Alex Example", 70001, True),
        12: SeasonPlayer(900002, "Sam Example", 70001, False),
    }
    (keeper, detailed, unavailable, other, outfield), _ = build_season_stats(
        walk, body, players, {}, {}, layout
    )
    assert outfield.open_play_crosses_completed == 425
    assert outfield.expected_goals_prevented == -0.5
    if build == UPDATE_2_HOTFIX_BUILD:
        assert keeper.expected_goals_prevented == 1.25
        assert keeper.expected_goals_prevented_per_90 == 0.625
        assert detailed.expected_goals_prevented == -2.0
        assert detailed.expected_goals_prevented_per_90 == -2.0
        assert other.expected_goals_prevented == -2.0
        assert unavailable.expected_goals_prevented is None
        assert (
            record_to_dict(unavailable, json_ready=True)["expected_goals_prevented_per_90"] is None
        )
    else:
        assert keeper.expected_goals_prevented == -0.5
        assert detailed.expected_goals_prevented == -0.25
        assert unavailable.expected_goals_prevented == 0.0


@pytest.mark.parametrize("build", (UPDATE_2_HOTFIX_BUILD, UPDATE_2_BUILD, UNREGISTERED_BUILD))
def test_current_goalkeeper_penalties_are_distinct_from_outfield_tackles(build: str) -> None:
    layout = find_season_stats_layout(build)
    line = as_extended_line(
        stat_line(starts=2, minutes=180, tackles_attempted=6, tackles_completed=4)
    )
    body = season_stats_body(
        [
            ExampleRecord(key=12, own_slots=(line,) + (None,) * 7),
            ExampleRecord(key=13, own_slots=(line,) + (None,) * 7),
            ExampleRecord(key=14, own_slots=(as_extended_line(stat_line()),) + (None,) * 7),
        ]
    )
    walk = walk_season_stats(body, layout, "example.bin")
    players = {
        11: SeasonPlayer(900001, "Alex Example", 70001, True),
        12: SeasonPlayer(900002, "Sam Example", 70001, False),
        13: SeasonPlayer(900003, "Lee Example", 70001, True),
    }
    (keeper, outfield, unplayed), _ = build_season_stats(walk, body, players, {}, {}, layout)
    assert (outfield.tackles_attempted, outfield.tackles_completed) == (6, 4)
    assert (outfield.penalties_faced, outfield.penalties_saved) == (None, None)
    if build == UPDATE_2_HOTFIX_BUILD:
        assert (keeper.penalties_faced, keeper.penalties_saved) == (6, 4)
        assert (unplayed.penalties_faced, unplayed.penalties_saved) == (0, 0)
        assert (keeper.tackles_attempted, keeper.tackles_completed) == (None, None)
        assert keeper.tackle_completion_percent is None
        assert keeper.tackles_completed_per_90 is None
        assert record_to_dict(keeper, json_ready=True)["penalties_saved"] == 4
    else:
        assert (keeper.penalties_faced, keeper.penalties_saved) == (None, None)
        assert (keeper.tackles_attempted, keeper.tackles_completed) == (6, 4)


def test_fm26_goalkeeper_clearances_remain_unavailable() -> None:
    line = stat_line(starts=1, minutes=90, word_95=24)
    body = season_stats_body([ExampleRecord(key=12, own_slots=(line,) + (None,) * 7)])
    walk = walk_season_stats(body, FM26_LAYOUT, "example.bin")
    (row,), _ = build_season_stats(
        walk, body, {11: SeasonPlayer(900001, "Alex Example", 70001, True)}, {}, {}, FM26_LAYOUT
    )
    assert row.clearances is None
    assert row.clearances_per_90 is None


def season_stats_span(body: bytes) -> SectionFrame:
    return SectionFrame(
        "non_pl_hist_ls",
        section_body(".dat", 5, bytes(16)),
        unlisted_frames_after=(zstd.compress(body),),
    )


def test_fm27_season_stats_exports_pressure_counts_and_rates(tmp_path: Path) -> None:
    played = as_extended_line(
        stat_line(
            starts=2,
            minutes=180,
            pressures_attempted=314,
            pressures_completed=315,
            goals_outside_box=3,
        )
    )
    played_without_pressures = as_extended_line(stat_line(starts=1, minutes=90))
    unplayed = as_extended_line(stat_line(starts=0, minutes=0))
    body = season_stats_body(
        [
            ExampleRecord(
                key=101,
                own_slots=(
                    None,
                    played,
                    played_without_pressures,
                    unplayed,
                    None,
                    None,
                    None,
                    None,
                ),
            )
        ]
    )
    path = fm27_player_path(tmp_path, build=LATEST_BUILD, extra_sections=(season_stats_span(body),))
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"), fmsave.open(path) as save:
        played_row, zero_row, unplayed_row = save.player_season_stats().to_dicts(json_ready=True)
    assert all(row["goals_outside_box"] is None for row in (played_row, zero_row, unplayed_row))
    assert tuple(played_row[field] for field in PRESSURE_FIELDS) == (314, 315, 157.0, 157.5)
    assert tuple(zero_row[field] for field in PRESSURE_FIELDS) == (0, 0, 0.0, 0.0)
    assert tuple(unplayed_row[field] for field in PRESSURE_FIELDS) == (0, 0, None, None)


def test_fm26_season_stats_report_fields_confirmed_in_fm26(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as save:
        report = fmsave.validate_save(save)
    assert report.game == "FM26"
    for field_name in (*VERIFIED_FIELDS, "substitute_appearances"):
        assert field_status(PlayerSeasonStats, field_name) == "verified"
        assert report.field_statuses[f"PlayerSeasonStats.{field_name}"] == "verified"
    assert field_status(PlayerSeasonStats, "shots_on_target_faced") == "unconfirmed"
    assert report.field_statuses["PlayerSeasonStats.shots_on_target_faced"] == "unconfirmed"


@pytest.mark.parametrize(
    (
        "build",
        "game_db_schema",
        "season_schema",
        "reader_status",
        "row_count",
        "field_status_expected",
    ),
    (
        (LATEST_BUILD, 4000, SECTION_SCHEMA, "ok", 2, "verified"),
        (LATEST_BUILD, 4000, SECTION_SCHEMA, "ok", 0, "verified"),
        (UPDATE_2_BUILD, 4000, SECTION_SCHEMA, "ok", 2, "verified"),
        (UPDATE_2_HOTFIX_BUILD, 4000, SECTION_SCHEMA, "ok", 2, "verified"),
        (UPDATE_2_HOTFIX_BUILD, 4000, SECTION_SCHEMA, "ok", 0, "verified"),
        (UPDATE_2_HOTFIX_BUILD, 4001, SECTION_SCHEMA, "ok", 2, "unconfirmed"),
        (BASE_BUILD, 4000, SECTION_SCHEMA, "ok", 2, "verified"),
        (PATCH_BUILD, 4000, SECTION_SCHEMA, "ok", 2, "verified"),
        (UNREGISTERED_BUILD, 4000, SECTION_SCHEMA, "ok", 2, "verified"),
        (LATEST_BUILD, 4001, SECTION_SCHEMA, "ok", 2, "unconfirmed"),
        (LATEST_BUILD, 4000, SECTION_SCHEMA + 1, "failed", None, "unconfirmed"),
    ),
)
def test_fm27_season_stat_statuses_require_matching_schemas(
    tmp_path: Path,
    build: str,
    game_db_schema: int,
    season_schema: int,
    reader_status: str,
    row_count: int | None,
    field_status_expected: str,
) -> None:
    season_body = bytearray(extended_body(key=102 if row_count == 0 else 101))
    struct.pack_into("<H", season_body, 6, season_schema)
    path = fm27_player_path(
        tmp_path,
        build=build,
        game_db_schema=game_db_schema,
        extra_sections=(season_stats_span(bytes(season_body)),),
    )
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"), fmsave.open(path) as save:
        report = fmsave.validate_save(save)
    assert report.game == "FM27"
    (season_stats,) = [
        reader for reader in report.readers if reader.reader == "player_season_stats"
    ]
    assert season_stats.status == reader_status
    assert season_stats.record_count == row_count
    for field_name in VERIFIED_FIELDS:
        assert report.field_statuses[f"PlayerSeasonStats.{field_name}"] == field_status_expected
    match_status = (
        field_status_expected
        if build in (LATEST_BUILD, UPDATE_2_BUILD) and row_count
        else "unconfirmed"
    )
    for field_name in MATCHED_SEASON_COUNTS:
        assert report.field_statuses[f"PlayerSeasonStats.{field_name}"] == match_status
        assert report.field_statuses[f"PlayerSeasonHistory.{field_name}"] == "unconfirmed"
    for field_name in ("average_rating", "clearances"):
        expected = (
            field_status_expected if build == UPDATE_2_HOTFIX_BUILD and row_count else "unconfirmed"
        )
        assert report.field_statuses[f"PlayerSeasonStats.{field_name}"] == expected
        assert report.field_statuses[f"PlayerSeasonHistory.{field_name}"] == "unconfirmed"
    for field_name in ("expected_assists", "clearances_per_90"):
        assert report.field_statuses[f"PlayerSeasonStats.{field_name}"] == "unconfirmed"
    for field_name in PRESSURE_FIELDS:
        assert field_status(PlayerSeasonStats, field_name) == "verified"
        expected = (
            field_status_expected if build in (LATEST_BUILD, UPDATE_2_BUILD) else "unconfirmed"
        )
        assert report.field_statuses[f"PlayerSeasonStats.{field_name}"] == expected
        assert report.field_statuses[f"PlayerSeasonHistory.{field_name}"] == "unconfirmed"
    assert report.field_statuses["PlayerSeasonStats.shots_on_target_faced"] == "unconfirmed"
    assert report.field_statuses["PlayerSeasonStats.goals_outside_box"] == "unconfirmed"


def test_fm26_keeps_its_pressures_and_withholds_goals_outside_box() -> None:
    line = stat_line(
        minutes=90,
        goals=0,
        shots=3,
        shots_outside_box=2,
        goals_outside_box=1,
        pressures_attempted=7,
        pressures_completed=5,
    )
    body = season_stats_body([ExampleRecord(key=12, own_slots=(line,) + (None,) * 7)])
    rows, _ = build_season_stats(
        walk_season_stats(body, FM26_LAYOUT, "example.bin"),
        body,
        {11: SeasonPlayer(900001, "Alex Example", 70001, False)},
        {},
        {},
        FM26_LAYOUT,
    )
    assert FM26_LAYOUT.unsupported_fields == ("goals_outside_box",)
    assert rows[0].pressures_attempted == 7
    assert rows[0].pressures_completed == 5
    assert rows[0].pressures_attempted_per_90 == 7
    assert rows[0].pressures_completed_per_90 == 5
    assert rows[0].shots_outside_box == 2
    assert rows[0].goals_outside_box is None
    assert record_to_dict(rows[0], json_ready=True)["goals_outside_box"] is None


@pytest.mark.parametrize(
    "name", ["not_a_statistic", "player_uid", "average_rating", "minutes", "expected_goals"]
)
def test_omission_names_must_be_stored_statistic_fields(name: str) -> None:
    layout = dataclasses.replace(extended_layout(), unsupported_fields=(name,))
    with pytest.raises(ValueError, match="unsupported"):
        decode_season_line(extended_line(), 0, False, layout)


def test_duplicate_keys_fail_closed_in_the_fm27_walk_only() -> None:
    body = season_stats_body([ExampleRecord(key=12), ExampleRecord(key=12)])
    with pytest.raises(ReaderCheckError, match="repeat"):
        walk_season_stats(body, extended_layout(), "example.bin")
    assert len(walk_season_stats(body, FM26_LAYOUT, "example.bin").records) == 2


@pytest.mark.parametrize("damage", ["truncated", "extra-byte", "old-marker", "huge-count"])
def test_extended_record_damage_is_rejected(damage: str) -> None:
    data = bytearray(extended_body())
    if damage == "truncated":
        del data[-1:]
    elif damage == "extra-byte":
        data.append(0)
    elif damage == "old-marker":
        at = data.index(b"\x01\x07")
        data[at + 1] = 6
    else:
        # Own slots follow the independent 8-byte section and 21-byte record headers.
        other_count_at = 8 + 21 + 6 + 2 * 155 + 20
        struct.pack_into("<I", data, other_count_at, 0xFFFFFFFF)
    with pytest.raises(ReaderCheckError):
        walk_season_stats(bytes(data), extended_layout(), "example.bin")


def test_fm26_minutes_since_last_goal_requires_an_overall_row_with_a_goal() -> None:
    scorer = stat_line(goals=1, minutes_since_last_goal=311)
    goalless = stat_line(goals=0, minutes_since_last_goal=521)
    body = season_stats_body(
        [
            ExampleRecord(key=12, own_slots=(None, scorer, None, None, None, scorer, None, None)),
            ExampleRecord(key=13, own_slots=(None,) * 5 + (goalless, None, None)),
        ]
    )
    rows, _ = build_season_stats(
        walk_season_stats(body, FM26_LAYOUT, "example.bin"),
        body,
        {
            11: SeasonPlayer(900001, "Alex Example", 70001, False),
            12: SeasonPlayer(900002, "Sam Example", 70001, False),
        },
        {},
        {},
        FM26_LAYOUT,
    )
    assert [row.minutes_since_last_goal for row in rows] == [None, 311, None]
    flat_row = flatten_dict(record_to_dict(rows[1], json_ready=True))
    csv_output = io.StringIO(newline="")
    write_csv((flat_row,), ("minutes_since_last_goal",), csv_output)
    assert csv_output.getvalue() == "minutes_since_last_goal\r\n311\r\n"
