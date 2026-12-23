"""Build-specific layouts for FM27 27.2.0+2531741."""

from dataclasses import replace

from fmsave._layouts import LayoutEntry, fm26_26_3_2, fm27_27_0_0, fm27_27_1_0, fm27_27_1_1

BUILD = "27.2.0+2531741"
KNOWN_BUILDS: tuple[str, ...] = ()

STADIUM_TABLE = replace(
    fm26_26_3_2.STADIUM_TABLE,
    row_bytes=184,
    closing_alias_entries=True,
    optional_block_flag_offset=79,
    optional_block_bytes=66,
    pitch_min_length_offset=70,
    pitch_min_width_offset=72,
    pitch_max_length_offset=74,
    pitch_max_width_offset=76,
    flags_offset=159,
    name_length_offset=161,
    name_offset=165,
)

# The split between the tail and trailer is inferred from the changed tail lead byte.
TRAINING = replace(
    fm27_27_0_0.TRAINING,
    week_lead_byte=0x0C,
    week_record_fixed_bytes=81,
    block_tail_bytes=33,
    week_extension_bytes=1,
    block_tail_extension_bytes=9,
)

COMPETITION_ID_PAIRS = replace(fm27_27_0_0.COMPETITION_ID_PAIRS, compact_tail_stride=191)

LAYOUTS = (
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_0.CLUB_TABLE),
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_0.SPONSOR_CHAINS),
    LayoutEntry("game_db", 4000, BUILD, COMPETITION_ID_PAIRS),
    LayoutEntry("game_db", 4000, BUILD, STADIUM_TABLE),
    LayoutEntry("game_db", 4000, BUILD, fm27_27_1_1.MATCH_RECORDS),
    LayoutEntry("training_man", 32, BUILD, TRAINING),
    LayoutEntry("tactics_man", 27, BUILD, fm27_27_0_0.TACTICS),
)
