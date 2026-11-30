"""Build-specific layouts for FM27 27.1.1+2511875."""

from fmsave._layouts import LayoutEntry, fm27_27_0_0, fm27_27_1_0

BUILD = "27.1.1+2511875"
KNOWN_BUILDS: tuple[str, ...] = ()

LAYOUTS = (
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_0.CLUB_TABLE),
    LayoutEntry("game_db", 4000, BUILD, fm27_27_0_0.FINANCE_CHAINS),
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_0.SPONSOR_CHAINS),
    LayoutEntry("training_man", 32, BUILD, fm27_27_0_0.TRAINING),
    LayoutEntry("match_stats_cfg", 6, BUILD, fm27_27_0_0.MATCH_REPORTS),
)
