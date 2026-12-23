from __future__ import annotations

import copy
import dataclasses
import pickle
import struct
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as strategy

import fmsave
from fmsave import _context as context_module
from fmsave._checks import (
    SET_PIECES_READER,
    TACTICS_READER,
    GateResult,
    check_tactics,
    evaluate_set_pieces,
    evaluate_tactics,
)
from fmsave._container import ContainerIndex
from fmsave._errors import FmsaveError, SaveClosedError
from fmsave._layouts import GateBounds, find_layout
from fmsave._reader_stats import TacticStats
from fmsave.export import column_names, record_to_dict
from fmsave.models.common import CodedValue
from fmsave.models.tactics import (
    Mentality,
    SetPieceRoutine,
    Tactic,
    TacticPosition,
    TacticSettingUnit,
)
from fmsave.readers._common import GAME_DB_SECTION, TACTICS_SECTION
from fmsave.readers.tactics import (
    RawTacticBlock,
    TacticWalkCounts,
    _routine_tail_pattern,  # pyright: ignore[reportPrivateUsage]
    build_tactic_tables,
    find_tactics_layout,
    read_tactics_header,
    walk_tactic_blocks,
)
from tests.fixtures.career import (
    FIRST_ROUTINE_NAME,
    FIRST_TACTIC_NAME,
    FOURTH_ROUTINE_NAME,
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_TEAM_B,
    NORTHBRIDGE_UID,
    SECOND_TACTIC_NAME,
    TACTIC_STYLE_NAME,
    career_fragment,
    career_routine_names,
    career_tactic_records,
    career_tactic_slots,
    career_tactics_body,
    manager_region_bytes,
)
from tests.fixtures.tactics import (
    HAS_TACTICS_VALUE,
    NO_SELECTOR,
    NO_TACTICS_VALUE,
    ROUTINE_COUNT,
    USER_SIGNATURE,
    selection_part_bytes,
    set_piece_area_bytes,
    setting_unit_bytes,
    slot_block_bytes,
    tactic_record_bytes,
    tactics_man_body,
)

GAME_DB_SCHEMA = 4000
TACTICS_SCHEMA = 26
MEBIBYTE = 1024 * 1024
FULL_SIZE_GAME_DB_BYTES = 100 * MEBIBYTE
SMALL_GAME_DB_BYTES = 1 * MEBIBYTE
BOUNDS = find_layout(GateBounds, GAME_DB_SECTION, GAME_DB_SCHEMA, "").layout
LAYOUT = find_tactics_layout(TACTICS_SCHEMA, "")
FILE_NAME = "career.bin"

SELECTOR_GATE_NAME = "tactics_manager_selector_matches"
BLOCKS_GATE_NAME = "tactics_team_blocks_match_club"
SLOT_WALK_GATE_NAME = "tactic_slot_walks_complete"
INDEX_GATE_NAME = "tactic_oop_index_permutations"
RESOLVED_GATE_NAME = "tactic_selection_selectors_resolved"
AT_CLUB_GATE_NAME = "tactic_selection_selectors_at_club"
ROUTINE_GATE_NAME = "set_piece_blocks_complete"

# The career fragment's two blocks hold seven selectors, of which three name the one player
# registered with the managed club.
CAREER_SELECTORS = 7
CAREER_SELECTORS_AT_CLUB = 3
CAREER_STYLE_CODE = 1_347_246_149
CAREER_TEAM_IDS = (NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B)


@pytest.fixture
def career_path(tmp_path: Path) -> Path:
    return career_fragment().write(tmp_path / "career.bin")


def failed_gate_names(results: Sequence[GateResult]) -> list[str]:
    return [result.name for result in results if result.applied and not result.passed]


def healthy_stats(**overrides: object) -> TacticStats:
    """Counts as the largest save measured reports them, before any override."""
    fields: dict[str, object] = {
        "managed_club_exists": True,
        "club_team_count": 5,
        "header_blocks": 5,
        "stored_blocks": 5,
        "stored_club_blocks": 5,
        "blocks_found": 5,
        "selector_matches": True,
        "selection_selectors": 1069,
        "selection_selectors_resolved": 1069,
        "selection_selectors_at_club": 1069,
        "tactic_blocks": 3,
        "tactic_blocks_count_matching": 3,
        "stored_tactics": 6,
        "preset_tactics": 1,
        "slot_walks_complete": 6,
        "oop_index_permutations": 6,
        "routine_blocks": 5,
        "routine_blocks_complete": 5,
        "routines": 100,
        "named_routines": 10,
    }
    return TacticStats(**(fields | overrides))  # type: ignore[arg-type]


def tactics_path(tmp_path: Path, body: bytes) -> Path:
    return career_fragment(tactics_section=body).write(tmp_path / "career.bin")


def decoded_tactics(
    save_path: Path, *, human_selector: int | None = MANAGER_SELECTOR
) -> tuple[tuple[Tactic, ...], tuple[SetPieceRoutine, ...], TacticStats]:
    """The two tables and the counts, from the reader functions the save method calls."""
    with fmsave.open(save_path) as save:
        managed_clubs = save.managed_clubs()
        save.clubs()
        players = save.players()
        context = save._context
        with context.section(TACTICS_SECTION) as section:
            header_selector, _header_blocks = read_tactics_header(section, LAYOUT, FILE_NAME)
            with context.section(GAME_DB_SECTION):
                club_index = context.club_index()
                player_records = context.player_records()
            managed_club_uid = managed_clubs[0].club_uid
            club_team_ids = [
                team.team_id for team in club_index.club_by_uid[managed_club_uid].teams
            ]
            blocks, counts = walk_tactic_blocks(section, club_team_ids, LAYOUT, FILE_NAME)
        return build_tactic_tables(
            blocks,
            club_index,
            player_records,
            players,
            managed_club_uid,
            header_selector,
            human_selector,
            counts,
        )


def test_each_stored_tactic_of_each_team_is_one_row(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        tactics = save.tactics()

    assert [(row.team_id, row.index) for row in tactics] == [
        (NORTHBRIDGE_TEAM_A, 0),
        (NORTHBRIDGE_TEAM_A, 1),
    ]
    assert [row.club_uid for row in tactics] == [NORTHBRIDGE_UID, NORTHBRIDGE_UID]
    assert [row.club_name for row in tactics] == ["Northbridge FC", "Northbridge FC"]
    assert [row.team_slot for row in tactics] == [0, 0]
    assert [row.name for row in tactics] == [FIRST_TACTIC_NAME, SECOND_TACTIC_NAME]
    assert [row.style_name for row in tactics] == [TACTIC_STYLE_NAME, TACTIC_STYLE_NAME]


def test_the_mentality_is_named_and_the_team_instructions_ship_as_raw_numbers(
    career_path: Path,
) -> None:
    with fmsave.open(career_path) as save:
        first, second = save.tactics()

    assert first.mentality.label is Mentality.ATTACKING
    assert first.mentality.raw == 6
    assert second.mentality.label is Mentality.BALANCED
    assert second.mentality.raw == 4
    assert first.unknown["team_instruction_02"] == 6
    assert first.unknown["team_instruction_11"] == 84
    assert first.unknown["team_instruction_18"] == 255
    assert first.unknown["style_code"] == CAREER_STYLE_CODE


def test_a_tactic_holds_eleven_slots_with_both_phases_of_each(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        first = save.tactics()[0]

    assert [slot.number for slot in first.slots] == list(range(11))
    goalkeeper = first.slots[0]
    assert goalkeeper.in_possession_positions == (CodedValue(TacticPosition.GOALKEEPER, 0),)
    assert goalkeeper.in_possession_mask == 1
    assert goalkeeper.in_possession_setting_count == 2
    assert goalkeeper.out_of_possession_setting_count == 1
    assert goalkeeper.unknown == {
        "in_possession_role_bits": 16,
        "in_possession_trail_bits": 0,
        "out_of_possession_role_bits": 8,
        "out_of_possession_trail_bits": 0,
        "out_of_possession_position_index": 0,
    }


def test_a_column_flag_is_not_a_position_and_the_index_byte_is_per_slot(
    career_path: Path,
) -> None:
    with fmsave.open(career_path) as save:
        first = save.tactics()[0]

    assert first.slots[2].in_possession_mask == 1_048_584
    assert first.slots[2].in_possession_positions == (CodedValue(TacticPosition.DEFENDER_LEFT, 3),)
    assert first.slots[10].unknown["out_of_possession_position_index"] == 10


def test_the_defending_slot_index_is_optional_for_legacy_records(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        slot = save.tactics()[0].slots[0]

    assert slot.out_of_possession_position_index == 0
    assert dataclasses.replace(slot, unknown={}).out_of_possession_position_index is None


def test_only_position_bits_a_screen_showed_are_named(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        first = save.tactics()[0]

    labels = [[position.label for position in slot.in_possession_positions] for slot in first.slots]
    assert labels == [
        [TacticPosition.GOALKEEPER],
        [TacticPosition.UNKNOWN],
        [TacticPosition.DEFENDER_LEFT],
        [TacticPosition.DEFENDER_LEFT],
        [TacticPosition.UNKNOWN],
        [TacticPosition.MIDFIELDER_CENTRE],
        [TacticPosition.DEFENSIVE_MIDFIELDER],
        [TacticPosition.DEFENSIVE_MIDFIELDER],
        [TacticPosition.ATTACKING_MIDFIELDER_LEFT],
        [TacticPosition.STRIKER_CENTRE],
        [TacticPosition.STRIKER_CENTRE],
    ]
    assert [position.raw for position in first.slots[1].in_possession_positions] == [5]


@pytest.mark.parametrize(
    ("bit", "label"),
    (
        (0, TacticPosition.GOALKEEPER),
        (2, TacticPosition.DEFENDER_RIGHT),
        (3, TacticPosition.DEFENDER_LEFT),
        (4, TacticPosition.DEFENDER_CENTRE),
        (7, TacticPosition.DEFENSIVE_MIDFIELDER),
        (8, TacticPosition.MIDFIELDER_RIGHT),
        (9, TacticPosition.MIDFIELDER_LEFT),
        (10, TacticPosition.MIDFIELDER_CENTRE),
        (11, TacticPosition.ATTACKING_MIDFIELDER_RIGHT),
        (12, TacticPosition.ATTACKING_MIDFIELDER_LEFT),
        (13, TacticPosition.ATTACKING_MIDFIELDER_CENTRE),
        (14, TacticPosition.STRIKER_CENTRE),
        (1, TacticPosition.UNKNOWN),
        (5, TacticPosition.UNKNOWN),
        (6, TacticPosition.UNKNOWN),
    ),
)
def test_each_position_bit_reads_its_screen_label_or_unknown(
    bit: int, label: TacticPosition
) -> None:
    assert CodedValue.from_raw(TacticPosition, bit) == CodedValue(label, bit)


def test_a_slots_setting_units_ship_as_their_head_byte_and_bit_words(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        first = save.tactics()[0]

    assert first.slots[0].in_possession_settings == (
        TacticSettingUnit(0, 1, 0, 2, 0),
        TacticSettingUnit(10, 258, 0, 0, 64),
    )


def test_every_routine_slot_of_every_team_is_one_row(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        routines = save.set_pieces()

    assert len(routines) == 2 * ROUTINE_COUNT
    assert [row.team_id for row in routines[:ROUTINE_COUNT]] == [NORTHBRIDGE_TEAM_A] * ROUTINE_COUNT
    assert [row.team_id for row in routines[ROUTINE_COUNT:]] == [NORTHBRIDGE_TEAM_B] * ROUTINE_COUNT
    assert [row.slot for row in routines[:ROUTINE_COUNT]] == list(range(ROUTINE_COUNT))
    assert routines[0].name == FIRST_ROUTINE_NAME
    assert routines[3].name == FOURTH_ROUTINE_NAME
    assert [row.name for row in routines if row.name is not None] == [
        FIRST_ROUTINE_NAME,
        FOURTH_ROUTINE_NAME,
    ]
    assert routines[0].club_uid == NORTHBRIDGE_UID
    assert routines[0].club_name == "Northbridge FC"
    assert routines[ROUTINE_COUNT].team_slot == 1


def test_the_walk_counts_the_blocks_the_records_and_the_selectors(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        save.tactics()
        reader_check = save._reader_check(TACTICS_READER)
        routine_check = save._reader_check(SET_PIECES_READER)
    _tactics, _routines, stats = decoded_tactics(career_path)

    assert stats.header_blocks == 2
    assert stats.stored_blocks == 2
    assert stats.stored_club_blocks == 2
    assert stats.blocks_found == 2
    assert stats.club_team_count == 2
    assert stats.selector_matches is True
    assert stats.stored_tactics == 2
    assert stats.slot_walks_complete == 2
    assert stats.oop_index_permutations == 2
    assert stats.routine_blocks == 2
    assert stats.routine_blocks_complete == 2
    assert stats.named_routines == 2
    assert stats.selection_selectors == CAREER_SELECTORS
    assert stats.selection_selectors_resolved == CAREER_SELECTORS
    assert stats.selection_selectors_at_club == CAREER_SELECTORS_AT_CLUB
    assert reader_check is not None
    assert reader_check.record_count == 2
    assert routine_check is not None
    assert routine_check.record_count == 2 * ROUTINE_COUNT


@pytest.mark.parametrize("marker", (b"\x08\x05\x02", b"\x09\x05\x02", b"\x0a\x05\x02"))
def test_set_piece_marker_variants_keep_the_full_tactic_and_routine_walk(marker: bytes) -> None:
    records = career_tactic_records()
    selection = selection_part_bytes(
        team_id=NORTHBRIDGE_TEAM_A,
        label="Example Selection",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        taker_marker=marker,
        taker_lists=((3, 5),) + ((),) * 9,
        tactics_value=HAS_TACTICS_VALUE,
        tactic_count=len(records),
    )
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(selection + b"".join(records) + set_piece_area_bytes(career_routine_names()),),
    )
    blocks, counts = walk_tactic_blocks(body, (NORTHBRIDGE_TEAM_A,), LAYOUT, FILE_NAME)
    assert len(blocks[0].tactics) == len(records)
    assert all(
        tactic.walk_complete and tactic.oop_index_permutation for tactic in blocks[0].tactics
    )
    assert blocks[0].routine_names == career_routine_names()
    assert blocks[0].selectors == (3, 5)
    assert counts.routine_blocks_complete == 1

    # Recognising the marker must not permit a selector list that runs past the block.
    broken = body.replace(marker + b"\x02\x00\x00\x00", marker + b"\xff" * 4, 1)
    with pytest.raises(FmsaveError, match="section ends first"):
        walk_tactic_blocks(broken, (NORTHBRIDGE_TEAM_A,), LAYOUT, FILE_NAME)


@pytest.mark.parametrize("marker", (b"\x0b\x05\x02", b"\x09\x04\x02", b"\x09\x05\x03"))
def test_unknown_set_piece_markers_remain_errors(marker: bytes) -> None:
    selection = selection_part_bytes(
        team_id=NORTHBRIDGE_TEAM_A,
        label="Example Selection",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        taker_marker=marker,
        tactics_value=HAS_TACTICS_VALUE,
        tactic_count=0,
    )
    body = tactics_man_body(selector=MANAGER_SELECTOR, blocks=(selection,))
    with pytest.raises(FmsaveError, match="set-piece marker"):
        walk_tactic_blocks(body, (NORTHBRIDGE_TEAM_A,), LAYOUT, FILE_NAME)


@pytest.mark.parametrize(
    ("position_bits", "in_code", "out_code", "in_label", "out_label"),
    (
        ((0,), 0x401000, 0x800002, "Ball-Playing Goalkeeper", "Sweeper Keeper"),
        ((2,), 0x400008, 0x200200, "Wing-Back", "Full-Back"),
        ((3,), 0x400004, 0x200200, "Full-Back", "Full-Back"),
        ((4,), 0x200002, 0x200008, "Centre-Back", "Centre-Back"),
        ((4,), 0x1200000, 0x200010, "Ball-Playing Centre-Back", "Stopping Centre-Back"),
        ((4,), 0x204000, 0x200020, "Advanced Centre-Back", "Covering Centre-Back"),
        ((4,), 0x20200000, 0x200002, "No-Nonsense Centre-Back", None),
        ((7,), 0x200010, 0x208000, "Defensive Midfielder", "Defensive Midfielder"),
        ((7,), 0x408000, 0x420000, "Deep-Lying Playmaker", "Pressing Defensive Midfielder"),
        ((7,), 0x1200000, 0x200020, None, None),
        ((8,), None, 0x400000, None, "Wide Midfielder"),
        ((9,), None, 0x400000, None, "Wide Midfielder"),
        ((10,), 0x8800000, 0x8800000, None, "Pressing Central Midfielder"),
        ((10,), None, 0x500000, None, "Central Midfielder"),
        ((11,), 0x400000, 0x400000, "Inverted Winger", "Winger"),
        ((12,), 0x8800000, 0x400000, "Inside Forward", "Winger"),
        ((13,), 0x800000, 0x40400000, None, "Attacking Midfielder"),
        ((13,), 0x820000, 0x820000, "Advanced Playmaker", None),
        ((14,), 0x80800000, 0x400000, "Channel Forward", "Centre Forward"),
        ((14,), 0x880000, 0x880000, "Poacher", None),
        ((13,), 0x880000, None, None, None),
        ((4, 7), 0x200002, 0x200008, None, None),
        ((4,), None, None, None, None),
    ),
)
def test_tactic_role_labels_use_position_phase_and_final_setting(
    tmp_path: Path,
    position_bits: tuple[int, ...],
    in_code: int | None,
    out_code: int | None,
    in_label: str | None,
    out_label: str | None,
) -> None:
    def units(code: int | None) -> tuple[bytes, ...]:
        if code is None:
            return ()
        return (
            setting_unit_bytes(head_byte=0, first_bits=4, second_bits=0x1200000 << 64),
            setting_unit_bytes(head_byte=0, first_bits=4, second_bits=code << 64),
        )

    slots = list(career_tactic_slots())
    # Side flags distinguish slots, but do not change the position used for the role.
    mask = sum(1 << bit for bit in position_bits) | (1 << 21)
    slots[2] = (
        slot_block_bytes(mask=mask, units=units(in_code), role_bits=2),
        slot_block_bytes(mask=mask, units=units(out_code), role_bits=8, position_index=3),
    )
    slots[3] = (
        slots[3][0],
        slot_block_bytes(mask=1 << 7, units=units(0x208000), role_bits=8, position_index=2),
    )
    record = tactic_record_bytes(
        name="Example Roles",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=slots,
    )
    save_path = tactics_path(tmp_path, career_tactics_body(first_team_records=(record,)))

    with fmsave.open(save_path) as save:
        tactic = save.tactics()[0]

    slot = tactic.slots[2]
    assert (slot.in_possession_role, slot.out_of_possession_role) == (in_label, out_label)
    assert slot.out_of_possession_position_index == 3
    assert tactic.slots[slot.out_of_possession_position_index].out_of_possession_role == (
        "Defensive Midfielder"
    )
    exported_slots = record_to_dict(tactic, json_ready=True)["slots"]
    assert isinstance(exported_slots, list)
    assert exported_slots[2]["in_possession_role"] == in_label
    assert exported_slots[2]["out_of_possession_role"] == out_label
    if in_code is not None:
        assert exported_slots[2]["in_possession_settings"][-1]["second_bits_high"] == in_code
    if out_code is not None:
        assert exported_slots[2]["out_of_possession_settings"][-1]["second_bits_high"] == out_code


def test_a_slot_claiming_one_unit_too_many_leaves_that_walk_incomplete(tmp_path: Path) -> None:
    slots = list(career_tactic_slots())
    _in_possession, out_of_possession = slots[4]
    slots[4] = (
        slot_block_bytes(
            mask=1,
            units=(setting_unit_bytes(head_byte=0, first_bits=1, second_bits=1),),
            role_bits=1,
            stored_unit_count=2,
        ),
        out_of_possession,
    )
    broken = tactic_record_bytes(
        name="Example 352",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=slots,
    )
    save_path = tactics_path(
        tmp_path, career_tactics_body(first_team_records=(career_tactic_records()[0], broken))
    )

    tactics, _routines, stats = decoded_tactics(save_path)

    assert len(tactics) == 2
    assert len(tactics[0].slots) == 11
    assert len(tactics[1].slots) == 4
    assert stats.stored_tactics == 2
    assert stats.slot_walks_complete == 1


@pytest.mark.parametrize("position_index", (6, 255), ids=("duplicate", "out-of-range"))
def test_an_invalid_index_is_retained_without_passing_the_permutation_check(
    tmp_path: Path, position_index: int
) -> None:
    slots = list(career_tactic_slots())
    in_possession, _out_of_possession = slots[7]
    slots[7] = (
        in_possession,
        slot_block_bytes(
            mask=1 << 7,
            units=(setting_unit_bytes(head_byte=0, first_bits=1, second_bits=1),),
            role_bits=8,
            position_index=position_index,
        ),
    )
    malformed = tactic_record_bytes(
        name="Example 451",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=slots,
    )
    save_path = tactics_path(
        tmp_path, career_tactics_body(first_team_records=(career_tactic_records()[0], malformed))
    )

    tactics, _routines, stats = decoded_tactics(save_path)

    assert tactics[1].slots[7].out_of_possession_position_index == position_index
    assert stats.slot_walks_complete == 2
    assert stats.oop_index_permutations == 1


@pytest.mark.parametrize("record_variant", (0, 1, 2))
def test_all_stored_tactic_variants_in_the_team_list_are_decoded(
    tmp_path: Path, record_variant: int
) -> None:
    preset = tactic_record_bytes(
        name="Example Preset",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=career_tactic_slots(),
        record_variant=record_variant,
    )
    save_path = tactics_path(
        tmp_path, career_tactics_body(first_team_records=(career_tactic_records()[0], preset))
    )

    tactics, _routines, stats = decoded_tactics(save_path)

    assert [row.name for row in tactics] == [FIRST_TACTIC_NAME, "Example Preset"]
    assert all(len(row.slots) == 11 for row in tactics)
    assert stats.stored_tactics == stats.slot_walks_complete == stats.oop_index_permutations == 2
    assert stats.preset_tactics == int(record_variant == 1)
    assert stats.tactic_blocks_count_matching == stats.tactic_blocks


def test_short_and_long_names_and_a_truncated_routine_group(tmp_path: Path) -> None:
    names = list(career_routine_names())
    names[1] = "Ex"
    names[2] = "E" * 64
    nineteen = names[:19]
    save_path = tactics_path(
        tmp_path,
        career_tactics_body(first_team_routines=names, second_team_routines=nineteen),
    )

    _tactics, routines, stats = decoded_tactics(save_path)

    first_team = [row for row in routines if row.team_id == NORTHBRIDGE_TEAM_A]
    second_team = [row for row in routines if row.team_id == NORTHBRIDGE_TEAM_B]
    assert first_team[1].name == "Ex"
    assert first_team[2].name == "E" * 64
    assert len(second_team) == 19
    assert [row.slot for row in second_team] == list(range(19))
    assert stats.routine_blocks_complete == stats.routine_blocks - 1


def test_additional_routines_are_kept_in_stored_order(tmp_path: Path) -> None:
    names = list(career_routine_names()) + ["Extra Example A", None, "Extra Example B", None]
    save_path = tactics_path(tmp_path, career_tactics_body(first_team_routines=names))

    _tactics, routines, stats = decoded_tactics(save_path)

    first_team = [row for row in routines if row.team_id == NORTHBRIDGE_TEAM_A]
    assert len(first_team) == len(names)
    assert [row.slot for row in first_team] == list(range(len(names)))
    assert [row.name for row in first_team] == names
    assert stats.routine_blocks_complete == stats.routine_blocks
    assert failed_gate_names(evaluate_set_pieces(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)) == []


def test_user_routines_whose_tail_flags_differ_are_each_their_own_routine() -> None:
    """A user group's routines store different tail flags, and none may merge into the next.

    Read as a constant, a flag of 0 or 2 hides that routine's tail, so its bytes join the
    following routine's and the last one in the group runs out of block.
    """
    names = [*career_routine_names()[:19], "Extra Example A", "Extra Example B", "Example C"]
    flags = [1] * 19 + [2, 1, 0]
    selection = selection_part_bytes(
        team_id=NORTHBRIDGE_TEAM_A,
        label="",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        tactics_value=HAS_TACTICS_VALUE,
        tactic_count=0,
    )
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(selection + set_piece_area_bytes(names, flags),),
    )

    blocks, counts = walk_tactic_blocks(body, (NORTHBRIDGE_TEAM_A,), LAYOUT, FILE_NAME)

    assert list(blocks[0].routine_names) == names
    assert counts.routine_blocks_complete == 1

    out_of_range = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(selection + set_piece_area_bytes(names, [*flags[:-1], 3]),),
    )
    _blocks, out_of_range_counts = walk_tactic_blocks(
        out_of_range, (NORTHBRIDGE_TEAM_A,), LAYOUT, FILE_NAME
    )
    assert out_of_range_counts.routine_blocks_complete == 0


@pytest.mark.parametrize("optional_team", [False, True])
def test_a_team_id_the_section_stores_twice_gets_no_block(
    tmp_path: Path, optional_team: bool
) -> None:
    repeated_block = selection_part_bytes(
        team_id=NORTHBRIDGE_TEAM_B,
        label="",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        tactics_value=HAS_TACTICS_VALUE,
        tactic_count=0,
    )
    body = career_tactics_body()
    doubled = bytearray(body[: len(body) - 64] + repeated_block + bytes(64))
    struct.pack_into("<I", doubled, LAYOUT.block_count_offset, 3)
    save_path = career_fragment(
        staff_affiliate=optional_team, tactics_section=bytes(doubled)
    ).write(tmp_path / "career.bin")

    tactics, routines, stats = decoded_tactics(save_path)

    assert stats.club_team_count == (3 if optional_team else 2)
    assert stats.stored_club_blocks == 3
    assert stats.blocks_found == 1
    assert BLOCKS_GATE_NAME in failed_gate_names(
        evaluate_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    )
    assert {row.team_id for row in tactics} == {NORTHBRIDGE_TEAM_A}
    assert {row.team_id for row in routines} == {NORTHBRIDGE_TEAM_A}


def test_a_stray_locator_match_does_not_excuse_a_missing_stored_block(tmp_path: Path) -> None:
    body = career_tactics_body()
    stray = struct.pack("<I", NORTHBRIDGE_TEAM_B) + LAYOUT.block_marker + bytes(16)
    path = tactics_path(tmp_path, body + stray)
    _tactics, _routines, stats = decoded_tactics(path)
    assert stats.header_blocks == stats.stored_blocks == stats.stored_club_blocks == 2
    assert stats.blocks_found == 1
    assert BLOCKS_GATE_NAME in failed_gate_names(
        evaluate_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    )


def test_a_national_team_block_counts_for_the_header_and_ends_the_club_block(
    tmp_path: Path,
) -> None:
    """A manager who also runs a national team has a block the club index lists no team for."""
    national_block = selection_part_bytes(
        team_id=999_001,
        label="",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        tactics_value=HAS_TACTICS_VALUE,
        tactic_count=0,
    )
    body = bytearray(career_tactics_body())
    count_at = body.index(struct.pack("<I", len(CAREER_TEAM_IDS)), LAYOUT.block_count_offset - 8)
    body[count_at : count_at + 4] = struct.pack("<I", len(CAREER_TEAM_IDS) + 1)
    with_national = bytes(body[: len(body) - 64]) + national_block + bytes(64)
    save_path = tactics_path(tmp_path, with_national)

    tactics, routines, stats = decoded_tactics(save_path)

    assert (stats.header_blocks, stats.stored_blocks, stats.blocks_found) == (3, 3, 2)
    assert {row.team_id for row in tactics} == {NORTHBRIDGE_TEAM_A}
    assert {row.team_id for row in routines} == set(CAREER_TEAM_IDS)
    assert len(routines) == ROUTINE_COUNT * len(CAREER_TEAM_IDS)
    results = evaluate_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    assert BLOCKS_GATE_NAME not in failed_gate_names(results)


@pytest.mark.parametrize("national_team", [False, True])
def test_club_teams_without_stored_tactics_blocks_do_not_fail_coverage(
    tmp_path: Path, national_team: bool
) -> None:
    body = career_tactics_body()
    if national_team:
        national_block = selection_part_bytes(
            team_id=999_001,
            label="",
            slots=(),
            list_a=(),
            list_b=(),
            single=NO_SELECTOR,
            tactics_value=HAS_TACTICS_VALUE,
            tactic_count=0,
        )
        body = bytearray(body)
        struct.pack_into("<I", body, LAYOUT.block_count_offset, 3)
        body = bytes(body[:-64]) + national_block + bytes(64)
    path = career_fragment(staff_affiliate=True, tactics_section=bytes(body)).write(
        tmp_path / "career.bin"
    )
    tactics, routines, stats = decoded_tactics(path)
    assert stats.club_team_count == 3
    assert stats.header_blocks == stats.stored_blocks == (3 if national_team else 2)
    assert stats.blocks_found == stats.stored_club_blocks == 2
    assert {row.team_id for row in tactics} == {NORTHBRIDGE_TEAM_A}
    assert {row.team_id for row in routines} == set(CAREER_TEAM_IDS)
    assert BLOCKS_GATE_NAME not in failed_gate_names(
        evaluate_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    )


@pytest.mark.parametrize(
    "mode",
    (
        "two_managers",
        "overlapping_team",
        "unknown_primary",
        "unknown_selector",
        "wrong_count",
        "single",
    ),
)
def test_tactics_counts_each_manager_group_against_its_own_header(mode: str) -> None:
    first = career_tactics_body()
    second_selector = MANAGER_SELECTOR + 100
    other_team = selection_part_bytes(
        team_id=NORTHBRIDGE_TEAM_A if mode == "overlapping_team" else 910_200,
        label="",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        tactics_value=NO_TACTICS_VALUE,
        tactic_count=0,
    )
    other_group = bytearray(tactics_man_body(selector=second_selector, blocks=(other_team,)))
    if mode == "wrong_count":
        struct.pack_into("<I", other_group, LAYOUT.block_count_offset, 2)
    section = first + other_group[LAYOUT.header_marker_offset :]

    known_selectors = {MANAGER_SELECTOR, second_selector}
    if mode == "unknown_primary":
        known_selectors.remove(MANAGER_SELECTOR)
    if mode == "unknown_selector":
        known_selectors.remove(second_selector)
    blocks, counts = walk_tactic_blocks(
        section,
        CAREER_TEAM_IDS,
        LAYOUT,
        FILE_NAME,
        human_count=1 if mode == "single" else 2,
        is_human_selector=known_selectors.__contains__,
    )

    assert [block.team_id for block in blocks] == list(CAREER_TEAM_IDS)
    assert counts.header_blocks == 2
    assert counts.stored_blocks == (2 if mode in ("two_managers", "overlapping_team") else 3)
    assert counts.stored_club_blocks == 2


def test_fm26_tactics_entry_point_reads_primary_manager_only(tmp_path: Path) -> None:
    second_selector = MANAGER_SELECTOR + 100
    second_manager = manager_region_bytes(second_selector, 810_125)
    second_block = selection_part_bytes(
        team_id=910_200,
        label="",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        tactics_value=NO_TACTICS_VALUE,
        tactic_count=0,
    )
    second_group = tactics_man_body(selector=second_selector, blocks=(second_block,))
    body = career_tactics_body() + second_group[LAYOUT.header_marker_offset :]
    path = career_fragment(tactics_section=body, human_count=2, extra_staff=second_manager).write(
        tmp_path / "career.bin"
    )

    with fmsave.open(path) as save:
        assert {row.team_id for row in save.tactics()} == {NORTHBRIDGE_TEAM_A}
        check = save._reader_check(TACTICS_READER)
        assert check is not None
        block_gate = next(gate for gate in check.gates if gate.name == BLOCKS_GATE_NAME)
        assert block_gate.observed == 1.0


def test_a_header_selector_that_is_not_the_human_managers_fails_the_gate(tmp_path: Path) -> None:
    save_path = tactics_path(tmp_path, career_tactics_body(selector=MANAGER_SELECTOR + 3))

    _tactics, _routines, stats = decoded_tactics(save_path)

    assert stats.selector_matches is False
    assert failed_gate_names(
        evaluate_tactics(healthy_stats(selector_matches=False), BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    ) == [SELECTOR_GATE_NAME]


def test_with_the_manager_between_jobs_both_tables_are_empty_and_nothing_is_judged(
    tmp_path: Path,
) -> None:
    save_path = career_fragment(manager_between_jobs=True).write(tmp_path / "career.bin")

    with fmsave.open(save_path) as save:
        assert len(save.tactics()) == 0
        assert len(save.set_pieces()) == 0
        tactic_check = save._reader_check(TACTICS_READER)
        routine_check = save._reader_check(SET_PIECES_READER)

    assert tactic_check is not None
    assert routine_check is not None
    assert [result.applied for result in tactic_check.gates] == [False] * 7
    assert [result.applied for result in routine_check.gates] == [False]


def test_a_cold_tactics_read_decompresses_game_db_once(
    career_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every read of the game database sits inside one borrow, the managed club's included.

    The section is decompressed where its loan starts, so counting the reads counts the
    decompressions. Reading the managed club before the borrow opened paid for a second
    decompression of the largest section in the save.
    """
    sections_read: list[str] = []
    read_section = context_module.read_section

    def counting_read_section(container_index: ContainerIndex, name: str) -> bytes:
        sections_read.append(name)
        return read_section(container_index, name)

    monkeypatch.setattr(context_module, "read_section", counting_read_section)

    with fmsave.open(career_path) as save:
        assert len(save.tactics()) == 2
        assert len(save.set_pieces()) == 2 * ROUTINE_COUNT

    assert sections_read.count(GAME_DB_SECTION) == 1
    assert sections_read.count(TACTICS_SECTION) == 1


def test_a_preset_record_behind_the_last_block_is_not_a_twenty_first_routine(
    tmp_path: Path,
) -> None:
    """A preset record ending in the routine terminator sits outside the block's routines.

    The save keeps a run of preset records behind the last team block. The block's range runs
    to the end of the section, so only the next tactic signature keeps that run out of the
    block's routine slots.
    """
    trailing_preset = tactic_record_bytes(
        name="Example Preset",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=(),
        tail=bytes(4) + bytes.fromhex("014c4c554e") + bytes(1),
        preset=True,
    )
    save_path = tactics_path(tmp_path, career_tactics_body() + trailing_preset)

    _tactics, routines, stats = decoded_tactics(save_path)

    assert stats.routine_blocks_complete == stats.routine_blocks == 2
    assert len(routines) == 2 * ROUTINE_COUNT


def test_the_columns_the_export_flattens(career_path: Path) -> None:
    expected_unknown = tuple(
        f"unknown_team_instruction_{position:02d}" for position in range(19)
    ) + ("unknown_style_code",)

    assert column_names(Tactic) == (
        "club_uid",
        "club_name",
        "team_id",
        "team_slot",
        "index",
        "name",
        "style_name",
        "mentality",
        "mentality_code",
        "slots",
        *expected_unknown,
    )
    assert column_names(SetPieceRoutine) == (
        "club_uid",
        "club_name",
        "team_id",
        "team_slot",
        "slot",
        "name",
    )

    with fmsave.open(career_path) as save:
        first = save.tactics()[0]

    as_dict = record_to_dict(first, json_ready=True)
    slots = as_dict["slots"]
    assert isinstance(slots, list)
    first_slot = slots[0]
    assert first_slot["in_possession_settings"][0]["head_byte"] == 0
    assert first_slot["in_possession_positions"] == ["goalkeeper"]
    assert slots[1]["in_possession_positions"] == ["unknown"]
    assert slots[1]["in_possession_positions_code"] == [5]
    assert first_slot["in_possession_positions_code"] == [0]
    assert first_slot["unknown"]["out_of_possession_position_index"] == 0
    assert "out_of_possession_position_index" not in first_slot


def test_a_row_survives_pickling_and_deep_copying(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        tactics = save.tactics()
        routines = save.set_pieces()

    # A round trip of fmsave's own records, not data from anywhere else.
    for record in (tactics[0], tactics[0].slots[0], tactics[0].slots[0].in_possession_settings[0]):
        assert pickle.loads(pickle.dumps(record)) == record
        assert copy.deepcopy(record) == record
    assert pickle.loads(pickle.dumps(routines[0])) == routines[0]
    assert copy.deepcopy(tactics) == tactics
    assert copy.deepcopy(routines) == routines


def test_the_tables_are_read_once_and_raise_after_the_save_is_closed(career_path: Path) -> None:
    with fmsave.open(career_path) as save:
        tactics = save.tactics()
        routines = save.set_pieces()
        assert save.tactics() is tactics
        assert save.set_pieces() is routines

    with pytest.raises(SaveClosedError):
        save.tactics()
    with pytest.raises(SaveClosedError):
        save.set_pieces()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param({"selector_matches": False}, [SELECTOR_GATE_NAME], id="a foreign selector"),
        pytest.param({"blocks_found": 4}, [BLOCKS_GATE_NAME], id="a team with no block"),
        pytest.param({"header_blocks": 6}, [BLOCKS_GATE_NAME], id="a header count of its own"),
        pytest.param(
            {"header_blocks": 1_610_612_736}, [BLOCKS_GATE_NAME], id="a header read a byte late"
        ),
        pytest.param({"stored_blocks": 0}, [BLOCKS_GATE_NAME], id="no block where header ends"),
        pytest.param({"stored_club_blocks": 0}, [BLOCKS_GATE_NAME], id="no club block stored"),
        pytest.param(
            {"stored_club_blocks": 6}, [BLOCKS_GATE_NAME], id="more club blocks than club teams"
        ),
        pytest.param(
            {"header_blocks": 4, "stored_blocks": 4}, [BLOCKS_GATE_NAME], id="fewer than the club"
        ),
        # A manager who also runs national teams has their blocks too (Refs #20).
        pytest.param({"header_blocks": 12, "stored_blocks": 12}, [], id="national teams too"),
        pytest.param({"slot_walks_complete": 3}, [SLOT_WALK_GATE_NAME], id="half the walks"),
        pytest.param({"oop_index_permutations": 3}, [INDEX_GATE_NAME], id="half the indexes"),
        pytest.param(
            {"selection_selectors_resolved": 0, "selection_selectors_at_club": 0},
            [RESOLVED_GATE_NAME],
            id="no selector resolving",
        ),
        pytest.param(
            {"selection_selectors_at_club": 898},
            [AT_CLUB_GATE_NAME],
            id="a sixth of them elsewhere",
        ),
        pytest.param(
            {"stored_tactics": 0, "slot_walks_complete": 0, "oop_index_permutations": 0},
            [SLOT_WALK_GATE_NAME, INDEX_GATE_NAME],
            id="no user tactic at all",
        ),
    ],
)
def test_each_misaligned_count_fails_its_own_gate_and_the_measured_counts_pass(
    overrides: dict[str, object], expected: list[str]
) -> None:
    failing = evaluate_tactics(healthy_stats(**overrides), BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    passing = evaluate_tactics(healthy_stats(), BOUNDS, FULL_SIZE_GAME_DB_BYTES)

    assert failed_gate_names(failing) == expected
    assert failed_gate_names(passing) == []


def test_an_incomplete_routine_group_fails_the_routine_gate() -> None:
    failing = evaluate_set_pieces(
        healthy_stats(routine_blocks_complete=4), BOUNDS, FULL_SIZE_GAME_DB_BYTES
    )
    passing = evaluate_set_pieces(healthy_stats(), BOUNDS, FULL_SIZE_GAME_DB_BYTES)

    assert failed_gate_names(failing) == [ROUTINE_GATE_NAME]
    assert failed_gate_names(passing) == []


@pytest.mark.parametrize("tactics_value", (HAS_TACTICS_VALUE, 0xFFFFFFFF))
def test_explicitly_empty_tactic_lists_are_valid_but_missing_claimed_records_fail(
    tmp_path: Path,
    tactics_value: int,
) -> None:
    blocks = tuple(
        selection_part_bytes(
            team_id=team,
            label="Example Empty Selection",
            slots=(),
            list_a=(),
            list_b=(),
            single=NO_SELECTOR,
            tactics_value=tactics_value,
            tactic_count=0,
        )
        + set_piece_area_bytes((None,) * ROUTINE_COUNT)
        for team in CAREER_TEAM_IDS
    )
    path = tactics_path(tmp_path, tactics_man_body(selector=MANAGER_SELECTOR, blocks=blocks))
    tactics, _routines, stats = decoded_tactics(path)
    assert not tactics
    assert stats.blocks_found == stats.club_team_count
    assert stats.tactic_blocks == stats.stored_tactics == 0
    assert failed_gate_names(evaluate_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)) == []

    missing = healthy_stats(
        tactic_blocks=1,
        tactic_blocks_count_matching=0,
        stored_tactics=0,
        slot_walks_complete=0,
        oop_index_permutations=0,
    )
    assert failed_gate_names(evaluate_tactics(missing, BOUNDS, FULL_SIZE_GAME_DB_BYTES)) == [
        "tactic_records_count_matching",
        SLOT_WALK_GATE_NAME,
        INDEX_GATE_NAME,
    ]


def test_no_gate_applies_on_a_small_game_db_or_without_a_managed_club() -> None:
    broken = healthy_stats(
        selector_matches=False,
        blocks_found=0,
        slot_walks_complete=0,
        oop_index_permutations=0,
        selection_selectors_resolved=0,
        selection_selectors_at_club=0,
        routine_blocks_complete=0,
    )
    small_game_db = evaluate_tactics(broken, BOUNDS, SMALL_GAME_DB_BYTES)
    no_managed_club = evaluate_tactics(
        healthy_stats(managed_club_exists=False), BOUNDS, FULL_SIZE_GAME_DB_BYTES
    )
    no_routines = evaluate_set_pieces(
        healthy_stats(routine_blocks=0, routine_blocks_complete=0),
        BOUNDS,
        FULL_SIZE_GAME_DB_BYTES,
    )

    assert [result.applied for result in small_game_db] == [False] * 7
    assert [result.applied for result in no_managed_club] == [False] * 7
    assert [result.applied for result in no_routines] == [False]


@settings(max_examples=40, deadline=2_000, suppress_health_check=[HealthCheck.too_slow])
@given(
    payload=strategy.binary(min_size=0, max_size=600),
    truncate_at=strategy.integers(min_value=0, max_value=400),
)
def test_a_random_or_truncated_section_raises_only_an_fmsave_error(
    payload: bytes, truncate_at: int
) -> None:
    bodies = (
        tactics_man_body(selector=MANAGER_SELECTOR, blocks=(payload,)),
        career_tactics_body()[:truncate_at],
        payload,
    )
    for body in bodies:
        layout = find_tactics_layout(TACTICS_SCHEMA, "")
        try:
            read_tactics_header(body, layout, FILE_NAME)
            blocks, counts = walk_tactic_blocks(body, CAREER_TEAM_IDS, layout, FILE_NAME)
        except FmsaveError:
            continue
        # A walk that returns instead of raising has to have stayed inside what it was given:
        # no more blocks than teams asked for, and no more routines than terminator hits.
        assert counts.blocks_found == len(blocks) <= len(CAREER_TEAM_IDS)
        assert sum(len(block.routine_names) for block in blocks) <= len(
            _routine_tail_pattern(layout).findall(body)
        )
        assert all(
            len(tactic.slots) <= layout.slot_count for block in blocks for tactic in block.tactics
        )


def test_a_slot_with_no_setting_unit_still_decodes(career_path: Path) -> None:
    empty_slot = slot_block_bytes(mask=1, units=(), role_bits=0)
    indexed = slot_block_bytes(mask=1, units=(), role_bits=0, position_index=0)
    record = tactic_record_bytes(
        name="Example 541",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=tuple(
            (empty_slot, slot_block_bytes(mask=1, units=(), role_bits=0, position_index=number))
            for number in range(11)
        ),
    )
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(
            selection_part_bytes(
                team_id=NORTHBRIDGE_TEAM_A,
                label="",
                slots=(),
                list_a=(),
                list_b=(),
                single=NO_SELECTOR,
                tactics_value=HAS_TACTICS_VALUE,
                tactic_count=1,
            )
            + record
            + set_piece_area_bytes(career_routine_names()),
        ),
    )
    layout = find_tactics_layout(TACTICS_SCHEMA, "")
    blocks, counts = walk_tactic_blocks(body, (NORTHBRIDGE_TEAM_A,), layout, FILE_NAME)

    # The out-of-possession block is the in-possession one plus the per-position index byte,
    # which is the whole difference between the two and what the pair order rests on.
    assert len(indexed) == len(empty_slot) + 1
    assert counts.blocks_found == 1
    assert len(blocks[0].tactics) == 1
    first_tactic = blocks[0].tactics[0]
    assert first_tactic.walk_complete is True
    assert len(first_tactic.slots) == 11
    assert first_tactic.slots[0].in_possession_setting_count == 0
    assert first_tactic.slots[0].in_possession_settings == ()
    assert first_tactic.slots[0].out_of_possession_settings == ()
    assert first_tactic.slots[10].unknown["out_of_possession_position_index"] == 10


def test_routine_group_counts_bound_the_walk_and_reject_truncated_records() -> None:
    from fmsave.readers.tactics import _read_routines
    from tests.fixtures.tactics import routine_bytes

    layout = find_tactics_layout(TACTICS_SCHEMA, "")
    area = set_piece_area_bytes(career_routine_names())
    trailing = routine_bytes("Unrelated Example")
    names, complete, _area = _read_routines(area + trailing, 0, len(area + trailing), layout)
    assert complete
    assert len(names) == 20
    assert "Unrelated Example" not in names
    # A missing trailer must fail even though all twenty terminators are present.
    names, complete, _area = _read_routines(area[:-1], 0, len(area) - 1, layout)
    assert len(names) == 19
    assert not complete
    bad_count = bytearray(area)
    count_at = 590 + sum(len(routine_bytes(name)) for name in career_routine_names()[:3])
    bad_count[count_at : count_at + 4] = (65).to_bytes(4, "little")
    names, complete, _area = _read_routines(bytes(bad_count), 0, len(bad_count), layout)
    assert len(names) == 3
    assert not complete


def test_routine_tail_code_does_not_have_to_be_the_empty_code(tmp_path: Path) -> None:
    # A second routine in a counted group uses another four-character tail code.
    names = list(career_routine_names()) + ["Example Variant"]
    body = career_tactics_body(first_team_routines=names)
    body = body.replace(b"\x01LLUN", b"\x01EXMP", 1)
    path = tactics_path(tmp_path, body)
    _, routines, stats = decoded_tactics(path)
    assert stats.routine_blocks_complete == stats.routine_blocks
    assert len(routines) == 41
    assert [r.name for r in routines if r.team_id == NORTHBRIDGE_TEAM_A] == names


def test_an_empty_counted_group_can_legitimately_produce_fewer_than_twenty_routines() -> None:
    from fmsave.readers.tactics import _read_routines
    from tests.fixtures.tactics import routine_bytes

    layout = find_tactics_layout(TACTICS_SCHEMA, "")
    names = list(career_routine_names())
    area = bytearray(set_piece_area_bytes(names))
    count_at = 590 + sum(len(routine_bytes(name)) for name in names[:3])
    record_at = count_at + 4
    del area[record_at : record_at + len(routine_bytes(names[3]))]
    area[count_at : count_at + 4] = bytes(4)
    decoded, complete, _area = _read_routines(bytes(area), 0, len(area), layout)
    assert complete
    assert decoded == tuple(names[:3] + names[4:])
    assert len(decoded) == 19


def test_routine_groups_are_independent_of_tactic_records_found_after_the_area() -> None:
    preset = tactic_record_bytes(
        name="Example Preset",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=(),
        preset=True,
    )
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(
            selection_part_bytes(
                team_id=NORTHBRIDGE_TEAM_A,
                label="",
                slots=(),
                list_a=(),
                list_b=(),
                single=NO_SELECTOR,
                tactics_value=HAS_TACTICS_VALUE,
                tactic_count=3,
            )
            + set_piece_area_bytes(career_routine_names()),
        ),
        after_blocks=preset * 3,
    )
    blocks, counts = walk_tactic_blocks(body, (NORTHBRIDGE_TEAM_A,), LAYOUT, FILE_NAME)
    assert counts.preset_tactics == 0
    assert not blocks[0].tactics
    assert counts.tactic_blocks_count_matching == 0
    assert counts.routine_blocks_complete == 1
    assert blocks[0].routine_names == career_routine_names()
    gates = evaluate_tactics(
        healthy_stats(tactic_blocks=1, tactic_blocks_count_matching=0),
        BOUNDS,
        FULL_SIZE_GAME_DB_BYTES,
    )
    assert failed_gate_names(gates) == ["tactic_records_count_matching"]


def test_a_routine_marker_in_setting_bits_does_not_bound_a_tactic(tmp_path: Path) -> None:
    slots = list(career_tactic_slots())
    in_possession = slot_block_bytes(
        mask=1,
        units=(setting_unit_bytes(head_byte=0, first_bits=0x1A0003, second_bits=1),),
        role_bits=1,
    )
    slots[0] = in_possession, slots[0][1]
    record = tactic_record_bytes(
        name="Example Setting Bits",
        team_instructions=bytes(19),
        style_name="Example Style",
        style_code=b"EXMP",
        slots=slots,
    )
    path = tactics_path(tmp_path, career_tactics_body(first_team_records=(record,)))
    tactics, routines, stats = decoded_tactics(path)
    assert len(tactics) == stats.slot_walks_complete == stats.oop_index_permutations == 1
    assert len(tactics[0].slots) == 11
    assert len(routines) == 40
    assert stats.routine_blocks_complete == 2


def _diagnostic_block(team_id: int, *, tactics_value: int, tactic_count: int) -> bytes:
    return selection_part_bytes(
        team_id=team_id,
        label="",
        slots=(),
        list_a=(),
        list_b=(),
        single=NO_SELECTOR,
        tactics_value=tactics_value,
        tactic_count=tactic_count,
    )


def _example_record(**overrides: object) -> bytes:
    fields: dict[str, object] = {
        "name": "Example Diagnostic",
        "team_instructions": bytes(19),
        "style_name": "Example Style",
        "style_code": b"EXMP",
        "slots": career_tactic_slots(),
    }
    return tactic_record_bytes(**(fields | overrides))  # type: ignore[arg-type]


def test_a_healthy_walk_reports_only_its_empty_blocks(career_path: Path) -> None:
    _tactics, _routines, stats = decoded_tactics(career_path)

    assert stats.empty_tactic_blocks == 1
    assert stats.flagged_tactic_counts == stats.missing_tactics == 0
    assert stats.unknown_signature_records == stats.signatures_after_routines == 0
    assert stats.unknown_signature_records_read == stats.unlisted_record_units == 0
    assert stats.unknown_signature_bytes == stats.unit_separators == ()


def test_a_no_tactics_value_over_a_nonzero_count_is_counted() -> None:
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(
            _diagnostic_block(NORTHBRIDGE_TEAM_A, tactics_value=NO_TACTICS_VALUE, tactic_count=2)
            + set_piece_area_bytes(career_routine_names()),
            _diagnostic_block(NORTHBRIDGE_TEAM_B, tactics_value=NO_TACTICS_VALUE, tactic_count=0)
            + set_piece_area_bytes((None,) * ROUTINE_COUNT),
        ),
    )
    blocks, counts = walk_tactic_blocks(body, CAREER_TEAM_IDS, LAYOUT, FILE_NAME)

    assert all(not block.tactics for block in blocks)
    assert counts.tactic_blocks == counts.missing_tactics == 0
    assert counts.empty_tactic_blocks == 2
    assert counts.flagged_tactic_counts == 1


def _with_signature_byte(record: bytes, position: int, value: int) -> bytes:
    """`record` with one byte of its signature replaced, as an unlisted variant would store."""
    changed = bytearray(record)
    changed[position] = value
    return bytes(changed)


def _records_block(records: Sequence[bytes], *, tactic_count: int | None = None) -> bytes:
    """One first-team block claiming `tactic_count` records, default all of them, then routines."""
    return (
        _diagnostic_block(
            NORTHBRIDGE_TEAM_A,
            tactics_value=HAS_TACTICS_VALUE,
            tactic_count=len(records) if tactic_count is None else tactic_count,
        )
        + b"".join(records)
        + set_piece_area_bytes(career_routine_names())
    )


def _walk_one_block(block: bytes) -> tuple[RawTacticBlock, TacticWalkCounts]:
    body = tactics_man_body(selector=MANAGER_SELECTOR, blocks=(block,))
    blocks, counts = walk_tactic_blocks(body, CAREER_TEAM_IDS[:1], LAYOUT, FILE_NAME)
    return blocks[0], counts


@pytest.mark.parametrize(
    ("position", "value"), ((7, 0x07), (4, 0x04), (5, 0x01), (6, 0x09)), ids=str
)
def test_a_record_with_an_unlisted_signature_variant_is_read_and_its_byte_reported(
    position: int, value: int
) -> None:
    variant = _with_signature_byte(_example_record(name="Example Variant"), position, value)
    block, counts = _walk_one_block(
        _records_block((_example_record(name="Example Listed"), variant))
    )

    assert [tactic.name for tactic in block.tactics] == ["Example Listed", "Example Variant"]
    assert all(tactic.walk_complete and tactic.oop_index_permutation for tactic in block.tactics)
    assert counts.tactic_blocks == counts.tactic_blocks_count_matching == 1
    assert counts.missing_tactics == counts.preset_tactics == 0
    assert counts.unknown_signature_records == counts.unknown_signature_records_read == 1
    assert counts.unknown_signature_bytes == ((position, value, 1),)


def test_records_the_lenient_walk_reads_match_the_strict_read_of_listed_ones() -> None:
    listed = _example_record(name="Example Variant")
    strict_block, _strict_counts = _walk_one_block(_records_block((listed,)))
    lenient_block, counts = _walk_one_block(
        _records_block((_example_record(preset=True), _with_signature_byte(listed, 4, 0x04)))
    )

    assert lenient_block.tactics[1] == strict_block.tactics[0]
    assert counts.preset_tactics == counts.unknown_signature_records_read == 1


def test_every_unlisted_signature_is_reported_and_keyed_by_its_nearest_listed_one() -> None:
    records = (
        _with_signature_byte(_example_record(preset=True), 4, 0x04),
        _with_signature_byte(_example_record(), 4, 0x04),
        _example_record(record_variant=0x07),
    )
    block, counts = _walk_one_block(_records_block(records))

    assert len(block.tactics) == 3
    assert counts.unknown_signature_records == counts.unknown_signature_records_read == 3
    assert counts.unknown_signature_bytes == ((4, 0x04, 2), (7, 0x07, 1))
    stats = healthy_stats(unknown_signature_bytes=counts.unknown_signature_bytes)
    anomalies = check_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES).anomalies
    assert anomalies["unknown_signature_byte4_04"] == 2
    assert anomalies["unknown_signature_byte7_07"] == 1
    assert anomalies["unknown_signature_records_read"] == 0


# Where a setting unit's separator byte sits in a slot block, counting the block's own bytes.
_UNITS_AT = len(LAYOUT.slot_tag) + 4 + len(LAYOUT.slot_constant) + 4 + LAYOUT.role_bits_bytes
_SEPARATOR_AT = len(LAYOUT.unit_lead) + 1 + LAYOUT.unit_first_field_bytes


def _separator_slots(separators: Mapping[tuple[int, int], int]) -> list[tuple[bytes, bytes]]:
    """The career slots with the separator of each (slot block, unit) given set to its value.

    Slot blocks count from 0 in stored order, in-possession block first.
    """
    slots: list[tuple[bytes, bytes]] = []
    for number, pair in enumerate(career_tactic_slots()):
        changed = [bytearray(pair[0]), bytearray(pair[1])]
        for (slot_block, unit), value in separators.items():
            if slot_block // 2 == number:
                changed[slot_block % 2][_UNITS_AT + unit * LAYOUT.unit_bytes + _SEPARATOR_AT] = (
                    value
                )
        slots.append((bytes(changed[0]), bytes(changed[1])))
    return slots


# Three units, one of them in an out-of-possession block, two of them storing the same value.
_ODD_SEPARATORS = {(0, 1): 0x02, (3, 0): 0x02, (20, 0): 0x00}


def test_an_unlisted_record_reads_whatever_its_unit_separators_store_and_counts_them() -> None:
    variant = _example_record(
        name="Example Variant", slots=_separator_slots(_ODD_SEPARATORS), record_variant=0x03
    )
    block, counts = _walk_one_block(
        _records_block((_example_record(name="Example Listed"), variant))
    )
    strict_block, _strict_counts = _walk_one_block(
        _records_block((_example_record(name="Example Variant"),))
    )

    assert [tactic.name for tactic in block.tactics] == ["Example Listed", "Example Variant"]
    assert all(tactic.walk_complete and tactic.oop_index_permutation for tactic in block.tactics)
    assert dataclasses.replace(block.tactics[1], unit_separators=()) == strict_block.tactics[0]
    assert block.tactics[1].unit_separators == ((0, 1, 0x02), (3, 0, 0x02), (20, 0, 0x00))
    assert block.tactics[0].unit_separators == ()
    assert counts.tactic_blocks == counts.tactic_blocks_count_matching == 1
    assert counts.missing_tactics == 0
    assert counts.unknown_signature_records == counts.unknown_signature_records_read == 1
    assert counts.unknown_signature_bytes == ((7, 0x03, 1),)
    # Each career slot holds two in-possession units and one out-of-possession unit.
    assert counts.unlisted_record_units == 3 * LAYOUT.slot_count
    assert counts.unit_separators == ((0, 1, 0x02, 1), (3, 0, 0x02, 1), (20, 0, 0x00, 1))


def test_unit_separator_counts_are_reported_by_value_block_and_unit() -> None:
    stats = healthy_stats(
        unknown_signature_records_read=2,
        unlisted_record_units=40,
        unit_separators=((0, 1, 0x02, 2), (3, 0, 0x02, 1), (20, 0, 0x00, 1)),
    )
    anomalies = check_tactics(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES).anomalies
    separator_keys = {key: value for key, value in anomalies.items() if "separator" in key}

    assert anomalies["unlisted_record_units"] == 40
    assert separator_keys == {
        "unexpected_unit_separators": 4,
        "unit_separator_00": 1,
        "unit_separator_02": 3,
        "unit_separator_block00": 2,
        "unit_separator_block03": 1,
        "unit_separator_block20": 1,
        "unit_separator_unit00": 2,
        "unit_separator_unit01": 2,
    }
    assert all(type(value) is int for value in anomalies.values())


def test_no_unit_separator_key_is_reported_by_value_when_none_is_unusual() -> None:
    anomalies = check_tactics(healthy_stats(), BOUNDS, FULL_SIZE_GAME_DB_BYTES).anomalies

    assert anomalies["unlisted_record_units"] == anomalies["unexpected_unit_separators"] == 0
    assert not [key for key in anomalies if key.startswith("unit_separator_")]


@pytest.mark.parametrize(
    "records",
    (
        pytest.param(
            (_example_record(slots=_separator_slots(_ODD_SEPARATORS)),), id="listed alone"
        ),
        pytest.param(
            (
                _example_record(slots=_separator_slots(_ODD_SEPARATORS)),
                _example_record(record_variant=0x03),
            ),
            id="listed beside an unlisted record",
        ),
    ),
)
def test_a_listed_record_with_an_unusual_unit_separator_still_stops_its_walk(
    records: tuple[bytes, ...],
) -> None:
    block, counts = _walk_one_block(_records_block(records))

    assert len(block.tactics) == 1
    assert not block.tactics[0].walk_complete
    assert block.tactics[0].unit_separators == ()
    assert counts.missing_tactics == len(records) - 1
    assert counts.unknown_signature_records_read == counts.unlisted_record_units == 0
    assert counts.unit_separators == ()


def _broken_variant() -> bytes:
    """An unlisted-variant record whose fifth slot claims one setting unit more than it holds."""
    slots = list(career_tactic_slots())
    slots[4] = (
        slot_block_bytes(
            mask=1,
            units=(setting_unit_bytes(head_byte=0, first_bits=1, second_bits=1),),
            role_bits=1,
            stored_unit_count=2,
        ),
        slots[4][1],
    )
    return _example_record(slots=slots, record_variant=0x07)


def _wrong_lead_variant() -> bytes:
    """An unlisted-variant record with unusual separators and one unit led by other bytes."""
    slots = _separator_slots(_ODD_SEPARATORS)
    in_possession = bytearray(slots[5][0])
    in_possession[_UNITS_AT] ^= 0xFF
    slots[5] = (bytes(in_possession), slots[5][1])
    return _example_record(slots=slots, record_variant=0x03)


def _lead_in_units_variant() -> bytes:
    """An unlisted-variant record with unusual separators whose third slot holds the lead."""
    slots = _separator_slots(_ODD_SEPARATORS)
    lead_bits = int.from_bytes(USER_SIGNATURE[:4], "little")
    slots[2] = (
        slot_block_bytes(
            mask=1 << 2,
            units=(setting_unit_bytes(head_byte=0, first_bits=lead_bits, second_bits=1),),
            role_bits=1,
        ),
        slots[2][1],
    )
    return _example_record(slots=slots, record_variant=0x03)


def _repeated_index_variant() -> bytes:
    """An unlisted-variant record whose index bytes repeat one slot number."""
    slots = list(career_tactic_slots())
    slots[7] = (
        slots[7][0],
        slot_block_bytes(
            mask=1 << 7,
            units=(setting_unit_bytes(head_byte=0, first_bits=1, second_bits=1),),
            role_bits=8,
            position_index=6,
        ),
    )
    return _example_record(slots=slots, record_variant=0x07)


# A tail holding the signatures' shared lead, as a stored value could by coincidence.
_LEAD_IN_TAIL = b"\xee" * 4 + USER_SIGNATURE[:4] + b"\xee" * 8


@pytest.mark.parametrize(
    ("records", "tactic_count"),
    (
        pytest.param((_example_record(), _broken_variant()), None, id="slot walk breaks"),
        pytest.param((_example_record(), _repeated_index_variant()), None, id="index repeats"),
        pytest.param(
            (_example_record(), _example_record(record_variant=0x07)), 3, id="count claims more"
        ),
        pytest.param(
            (_example_record(tail=_LEAD_IN_TAIL),), 2, id="lead in a tail is not a record"
        ),
        pytest.param(
            (_example_record(tail=_LEAD_IN_TAIL), _example_record(record_variant=0x07)),
            2,
            id="lead in a tail is one candidate too many",
        ),
        pytest.param((_example_record(record_variant=0x07)[:-200],), None, id="record cut short"),
        pytest.param(
            (_example_record(slots=_separator_slots(_ODD_SEPARATORS), record_variant=0x03)[:-200],),
            None,
            id="record with unusual separators cut short",
        ),
        pytest.param((_example_record(), _wrong_lead_variant()), None, id="unit lead differs"),
        pytest.param(
            (_example_record(), _lead_in_units_variant()),
            None,
            id="lead in units is one candidate too many",
        ),
        pytest.param(
            (_example_record(), _lead_in_units_variant()),
            3,
            id="lead in units cuts a record with unusual separators short",
        ),
    ),
)
def test_unlisted_variants_that_do_not_form_whole_records_leave_the_strict_result(
    records: tuple[bytes, ...], tactic_count: int | None
) -> None:
    block, counts = _walk_one_block(_records_block(records, tactic_count=tactic_count))
    claimed = len(records) if tactic_count is None else tactic_count
    listed = sum(record.startswith(USER_SIGNATURE) for record in records)

    assert len(block.tactics) == listed
    assert counts.tactic_blocks_count_matching == counts.unknown_signature_records_read == 0
    assert counts.missing_tactics == claimed - len(block.tactics)
    assert counts.unknown_signature_records >= 1
    assert counts.unlisted_record_units == 0
    assert counts.unit_separators == ()


def test_a_lead_match_inside_a_listed_record_cuts_it_short_and_keeps_the_strict_result() -> None:
    slots = list(career_tactic_slots())
    lead_bits = int.from_bytes(USER_SIGNATURE[:4], "little")
    slots[2] = (
        slot_block_bytes(
            mask=1 << 2,
            units=(setting_unit_bytes(head_byte=0, first_bits=lead_bits, second_bits=1),),
            role_bits=1,
        ),
        slots[2][1],
    )
    holding_lead = _example_record(name="Example Lead Bits", slots=slots)
    block, counts = _walk_one_block(
        _records_block((holding_lead, _example_record(record_variant=0x07)))
    )

    assert [tactic.name for tactic in block.tactics] == ["Example Lead Bits"]
    assert block.tactics[0].walk_complete
    assert counts.missing_tactics == 1
    assert counts.unknown_signature_records_read == 0


def test_records_after_a_gap_or_with_an_incomplete_routine_area_are_not_retried() -> None:
    variant = _example_record(record_variant=0x07)
    gap_block = (
        _diagnostic_block(NORTHBRIDGE_TEAM_A, tactics_value=HAS_TACTICS_VALUE, tactic_count=1)
        + b"\x00"
        + variant
        + set_piece_area_bytes(career_routine_names())
    )
    truncated_routines = (
        _diagnostic_block(NORTHBRIDGE_TEAM_A, tactics_value=HAS_TACTICS_VALUE, tactic_count=1)
        + variant
        + set_piece_area_bytes(career_routine_names()[:-1])
    )
    for block_bytes in (gap_block, truncated_routines):
        block, counts = _walk_one_block(block_bytes)

        assert not block.tactics
        assert counts.missing_tactics == counts.unknown_signature_records == 1
        assert counts.unknown_signature_records_read == 0


def test_a_record_behind_the_routine_area_is_counted_but_not_read() -> None:
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(
            _diagnostic_block(NORTHBRIDGE_TEAM_A, tactics_value=HAS_TACTICS_VALUE, tactic_count=1)
            + set_piece_area_bytes(career_routine_names())
            + _example_record(),
            _diagnostic_block(NORTHBRIDGE_TEAM_B, tactics_value=NO_TACTICS_VALUE, tactic_count=0)
            + set_piece_area_bytes((None,) * ROUTINE_COUNT),
        ),
    )
    blocks, counts = walk_tactic_blocks(body, CAREER_TEAM_IDS, LAYOUT, FILE_NAME)

    assert not blocks[0].tactics
    assert counts.routine_blocks_complete == 2
    assert counts.missing_tactics == counts.signatures_after_routines == 1
    assert counts.unknown_signature_records == 0


@pytest.mark.parametrize("preset", (True, False))
def test_records_behind_the_last_block_are_not_counted_as_stray_signatures(
    preset: bool,
) -> None:
    trailing = _example_record(preset=preset, slots=())
    body = tactics_man_body(
        selector=MANAGER_SELECTOR,
        blocks=(
            _diagnostic_block(NORTHBRIDGE_TEAM_A, tactics_value=NO_TACTICS_VALUE, tactic_count=0)
            + set_piece_area_bytes(career_routine_names()),
        ),
        after_blocks=trailing * 3,
    )
    _blocks, counts = walk_tactic_blocks(body, CAREER_TEAM_IDS[:1], LAYOUT, FILE_NAME)

    assert counts.empty_tactic_blocks == 1
    assert counts.signatures_after_routines == counts.unknown_signature_records == 0
