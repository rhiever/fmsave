"""Build-specific layouts for FM27 27.1.1+2511875."""

from dataclasses import replace

from fmsave._layouts import LayoutEntry, fm27_27_0_0, fm27_27_1_0

BUILD = "27.1.1+2511875"
KNOWN_BUILDS: tuple[str, ...] = ()

MATCH_RECORDS = replace(
    fm27_27_0_0.MATCH_RECORDS,
    position_bits=(
        (0, "GOALKEEPER"),
        (2, "DEFENDER_RIGHT"),
        (3, "DEFENDER_LEFT"),
        (4, "DEFENDER_CENTRE"),
        (5, "WING_BACK_RIGHT"),
        (6, "WING_BACK_LEFT"),
        (7, "DEFENSIVE_MIDFIELDER"),
        (8, "MIDFIELDER_RIGHT"),
        (9, "MIDFIELDER_LEFT"),
        (10, "MIDFIELDER_CENTRE"),
        (11, "ATTACKING_MIDFIELDER_RIGHT"),
        (12, "ATTACKING_MIDFIELDER_LEFT"),
        (13, "ATTACKING_MIDFIELDER_CENTRE"),
        (14, "STRIKER_CENTRE"),
    ),
)

LAYOUTS = (
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_0.CLUB_TABLE),
    LayoutEntry("game_db", 4000, BUILD, fm27_27_0_0.FINANCE_CHAINS),
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_0.SPONSOR_CHAINS),
    LayoutEntry("game_db", 4000, BUILD, MATCH_RECORDS),
    LayoutEntry("training_man", 32, BUILD, fm27_27_0_0.TRAINING),
    LayoutEntry("match_stats_cfg", 6, BUILD, fm27_27_0_0.MATCH_REPORTS),
)
