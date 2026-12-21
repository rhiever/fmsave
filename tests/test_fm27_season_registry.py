"""The production whitelist must use the independently tested FM27 season shape."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

import fmsave
from fmsave._layouts import SeasonHistoryLayout, SeasonStatsLayout, find_layout
from fmsave._layouts.fm27_27_1_1 import BUILD as LATEST_BUILD
from fmsave.readers.season_history import walk_history_index
from fmsave.readers.season_stats import SeasonPlayer, build_season_stats, walk_season_stats
from tests.fixtures.container import SectionFrame, section_body
from tests.fixtures.season_history import history_index, history_unit
from tests.test_fm27_player_partial import fm27_player_path
from tests.test_fm27_season_stats import extended_body, season_stats_span

BUILD = "27.0.0+2486695"
REGION = "unlisted_after_non_pl_hist_ls"


def test_fm27_season_whitelist_keeps_unmapped_metrics_unknown() -> None:
    layout = find_layout(SeasonStatsLayout, REGION, None, BUILD).layout
    assert layout.require_unique_keys
    assert layout.unsupported_fields == ("goals_outside_box",)
    assert len(walk_season_stats(extended_body(), layout, "example.bin").records) == 1
    body = extended_body()
    rows, _ = build_season_stats(
        walk_season_stats(body, layout, "example.bin"),
        body,
        {11: SeasonPlayer(900001, "Alex Example", 70001, False)},
        {},
        {},
        layout,
    )
    assert rows[0].goals == 1
    assert rows[0].expected_goals == 1.25
    assert rows[0].goals_outside_box is None
    assert rows[0].pressures_attempted == 31
    assert rows[0].pressures_completed == 19


@pytest.mark.parametrize("build", (BUILD, LATEST_BUILD))
@pytest.mark.parametrize("goalkeeper", (False, True))
def test_fm27_history_uses_new_unit_size_and_role_specific_fields(
    tmp_path: Path, build: str, goalkeeper: bool
) -> None:
    layout = find_layout(SeasonHistoryLayout, REGION, None, build).layout
    body = history_index(((0,),))
    body = body[:-6] + struct.pack("<I", 168) + b"\x07\x00"
    index = walk_history_index(body, "example.bin", layout)
    assert index.lists == ((0,),)

    unit = history_unit(
        starts=2,
        minutes=180,
        word_35=7,
        word_95=24,
        pressures_attempted=378,
        pressures_completed=282,
    )
    archive = SectionFrame(
        "player_stats_hist_dt", section_body(".cmt", 7, unit + bytes(16)), ".cmt"
    )
    path = fm27_player_path(
        tmp_path,
        build=build,
        history_selector=0,
        goalkeeper=goalkeeper,
        extra_sections=(season_stats_span(body), archive),
    )
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"), fmsave.open(path) as save:
        (row,) = save.player_season_history()
    assert row.minutes == 180
    assert (row.pressures_attempted, row.pressures_completed) == (None, None)
    assert (row.pressures_attempted_per_90, row.pressures_completed_per_90) == (None, None)
    assert row.clearances == (None if goalkeeper else 24)
    assert row.clearances_per_90 == (None if goalkeeper else 12.0)
    assert row.saves_held == (7 if goalkeeper else None)
