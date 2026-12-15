"""Fictional FM27 tactic blocks: records the registered layout reads, and fail-closed probes."""

from __future__ import annotations

import struct
from dataclasses import replace

import pytest

from fmsave._errors import ReaderCheckError, UnsupportedGameError
from fmsave._layouts import TacticsLayout, find_layout
from fmsave._layouts.fm26_26_3_2 import TACTICS as FM26_TACTICS
from fmsave.readers.tactics import (
    _read_routine_name,  # pyright: ignore[reportPrivateUsage]
    walk_tactic_blocks,
)
from tests.fixtures.tactics import selection_part_bytes, set_piece_area_bytes, tactics_man_body

# The layout FM27 was first registered with, which read neither tactic records nor routine names.
# It keeps both gates, so the probes below show that a gated layout still fails closed.
LAYOUT = replace(
    FM26_TACTICS,
    selection_end_marker=b"\x44\x00",
    tactic_records_supported=False,
    named_routines_supported=False,
)
TEAMS = (71001, 71002, 71003)


def selection(
    team_id: int,
    *,
    tactic_count: int = 0,
    tactics_value: int = 0xFFFFFFFF,
    marker: bytes = b"\x44\x00",
    slots: tuple[int, ...] = (),
) -> bytes:
    # The existing byte builder imports no production code; the one changed constant is
    # supplied independently here rather than copied out of the layout under test.
    data = selection_part_bytes(
        team_id=team_id,
        label="Example selection",
        slots=slots,
        list_a=(),
        list_b=(),
        single=0xFFFFFFFF,
        tactics_value=tactics_value,
        tactic_count=tactic_count,
    )
    return data.replace(b"\x42\x00", marker, 1)


def section_with(
    *,
    tactic_count: int = 0,
    tactics_value: int = 0xFFFFFFFF,
    routine_names: tuple[str | None, ...] = (None,) * 20,
) -> bytes:
    block = selection(TEAMS[0], tactic_count=tactic_count, tactics_value=tactics_value)
    return tactics_man_body(
        selector=9901, blocks=(block + set_piece_area_bytes(routine_names),), after_blocks=b""
    )


def test_fm27_three_blocks_prove_zero_records_and_sixty_empty_slots() -> None:
    blocks = tuple(selection(team) + set_piece_area_bytes((None,) * 20) for team in TEAMS)
    section = tactics_man_body(selector=9901, blocks=blocks, after_blocks=b"")
    rows, counts = walk_tactic_blocks(section, TEAMS, LAYOUT, "fictional.bin")

    assert [row.team_id for row in rows] == list(TEAMS)
    assert all(row.tactics == () for row in rows)
    assert all(row.routine_names == (None,) * 20 for row in rows)
    assert counts.header_blocks == counts.stored_blocks == counts.stored_club_blocks == 3
    assert counts.blocks_found == counts.routine_blocks_complete == 3
    assert counts.tactic_blocks == counts.preset_tactics == 0


@pytest.mark.parametrize("tactic_count", (1, 65535))
@pytest.mark.parametrize("tactics_value", (0, 0xFFFFFFFF))
def test_fm27_nonzero_raw_count_cannot_be_hidden_by_no_tactics_override(
    tactic_count: int, tactics_value: int
) -> None:
    with pytest.raises(UnsupportedGameError, match="tactic"):
        walk_tactic_blocks(
            section_with(tactic_count=tactic_count, tactics_value=tactics_value),
            TEAMS[:1],
            LAYOUT,
            "fictional.bin",
        )


def test_fm27_zero_count_requires_explicit_consistent_no_tactics_flag() -> None:
    with pytest.raises(UnsupportedGameError, match="tactic"):
        walk_tactic_blocks(section_with(tactics_value=0), TEAMS[:1], LAYOUT, "fictional.bin")


@pytest.mark.parametrize("slot", (0, 9, 19))
def test_fm27_nonempty_default_or_user_routine_name_is_unsupported(slot: int) -> None:
    names: list[str | None] = [None] * 20
    names[slot] = "Example routine"
    with pytest.raises(UnsupportedGameError, match="routine"):
        walk_tactic_blocks(
            section_with(routine_names=tuple(names)), TEAMS[:1], LAYOUT, "fictional.bin"
        )


def test_fm27_nonempty_name_is_rejected_before_unobserved_utf8_decoding() -> None:
    data = struct.pack("<I", 1) + b"\xff" + b"\x01LLUN\x00"
    with pytest.raises(UnsupportedGameError, match="routine"):
        _read_routine_name(data, 5, LAYOUT)


@pytest.mark.parametrize("missing", (1, 12, 100))
def test_fm27_truncated_counted_routines_never_pass_complete_walk(missing: int) -> None:
    rows, counts = walk_tactic_blocks(section_with()[:-missing], TEAMS[:1], LAYOUT, "fictional.bin")
    assert len(rows) == 1
    assert counts.routine_blocks_complete == 0


def test_fm27_missing_counted_slot_never_passes_complete_walk() -> None:
    rows, counts = walk_tactic_blocks(
        section_with(routine_names=(None,) * 19), TEAMS[:1], LAYOUT, "fictional.bin"
    )
    assert len(rows) == 1
    assert counts.routine_blocks_complete == 0


def test_fm27_wrong_selection_marker_is_rejected() -> None:
    body = section_with().replace(b"\x44\x00", b"\x42\x00", 1)
    with pytest.raises(ReaderCheckError):
        walk_tactic_blocks(body, TEAMS[:1], LAYOUT, "fictional.bin")


def test_fm26_default_preserves_named_routines_and_sentinel_override() -> None:
    block = selection(TEAMS[0], tactic_count=1, marker=b"\x42\x00")
    names: tuple[str | None, ...] = ("Example routine",) + (None,) * 19
    body = tactics_man_body(
        selector=9901, blocks=(block + set_piece_area_bytes(names),), after_blocks=b""
    )
    rows, counts = walk_tactic_blocks(body, TEAMS[:1], FM26_TACTICS, "fictional.bin")
    assert rows[0].tactics == ()
    assert rows[0].routine_names == names
    assert counts.routine_blocks_complete == 1


# The registered FM27 layout, read against bytes spelled out here rather than copied from it.
FM27_BUILD = "27.0.0+2486695"
FM27_LAYOUT = find_layout(TacticsLayout, "tactics_man", 26, FM27_BUILD).layout
FM27_USER_SIGNATURE = bytes.fromhex("2244001b00000000")
FM27_PRESET_SIGNATURE = bytes.fromhex("2244001b00000001")
FM27_FIRST_TACTIC = "Example Shape"
FM27_STYLE = "Example Style"
FM27_INSTRUCTIONS = bytes([4, 21, 6, 6, 2, 3, 30, 48, 40, 41, 42, 84, 43, 44, 45, 46, 47, 0, 255])
# Position bits for a goalkeeper, a back four, four midfielders, and two strikers.
# The column flags tell each pair apart.
FM27_SLOT_BITS = (
    (0, 0),
    (2, 2),
    (4, 4),
    (4, 4),
    (3, 3),
    (8, 10),
    (7, 7),
    (7, 7),
    (12, 9),
    (14, 14),
    (14, 14),
)
FM27_COLUMN_FLAGS = {2: 1 << 21, 3: 1 << 20, 6: 1 << 21, 7: 1 << 20, 9: 1 << 21, 10: 1 << 20}


def fm27_slot_block(mask: int, units: int, role_bit: int, index: int | None = None) -> bytes:
    unit = bytes.fromhex("020202") + b"\x00" + bytes(7) + b"\xff" + (1 << 85).to_bytes(12, "little")
    block = bytearray(bytes.fromhex("440002"))
    block += struct.pack("<I", mask) + bytes.fromhex("000101") + struct.pack("<I", units)
    block += (1 << role_bit).to_bytes(8, "little") + unit * units + struct.pack("<I", 0)
    if index is not None:
        block.append(index)
    return bytes(block)


def fm27_record(
    name: str,
    *,
    preset: bool = False,
    style_name: str = FM27_STYLE,
    oop_indexes: tuple[int, ...] = tuple(range(len(FM27_SLOT_BITS))),
) -> bytes:
    record = bytearray(FM27_PRESET_SIGNATURE if preset else FM27_USER_SIGNATURE)
    name_bytes = name.encode()
    style_bytes = style_name.encode()
    record += struct.pack("<I", len(name_bytes)) + name_bytes + bytes(12) + FM27_INSTRUCTIONS
    record += struct.pack("<I", len(style_bytes)) + style_bytes + b"EXMP"
    for number, (in_bit, out_bit) in enumerate(FM27_SLOT_BITS):
        flag = FM27_COLUMN_FLAGS.get(number, 0)
        record += fm27_slot_block((1 << in_bit) | flag, 2, 1)
        record += fm27_slot_block((1 << out_bit) | flag, 1, 3, oop_indexes[number])
    return bytes(record)


def fm27_section(
    records: tuple[bytes, ...],
    after_blocks: bytes = b"",
    routine_area: bytes = set_piece_area_bytes((None,) * 20),
) -> bytes:
    block = selection(TEAMS[0], tactic_count=len(records), tactics_value=0)
    return tactics_man_body(
        selector=9901,
        blocks=(block + b"".join(records) + routine_area,),
        after_blocks=after_blocks,
    )


def test_fm27_user_record_decodes_its_name_mentality_and_eleven_slot_pairs() -> None:
    rows, counts = walk_tactic_blocks(
        fm27_section((fm27_record(FM27_FIRST_TACTIC),)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    (tactic,) = rows[0].tactics
    assert tactic.name == FM27_FIRST_TACTIC
    assert tactic.style_name == FM27_STYLE
    assert tactic.mentality_raw == 6
    assert tactic.walk_complete and tactic.oop_index_permutation
    assert [slot.in_possession_mask & 0xFFFF for slot in tactic.slots] == [
        1 << in_bit for in_bit, _out_bit in FM27_SLOT_BITS
    ]
    assert [slot.out_of_possession_mask & 0xFFFF for slot in tactic.slots] == [
        1 << out_bit for _in_bit, out_bit in FM27_SLOT_BITS
    ]
    assert rows[0].routine_names == (None,) * 20
    assert counts.tactic_blocks == counts.tactic_blocks_count_matching == 1
    assert counts.preset_tactics == 0
    assert counts.routine_blocks_complete == 1


@pytest.mark.parametrize("build", ["27.2.0+2531741", "27.2.1+2536568"])
@pytest.mark.parametrize("separator", [0xFF, 0x37])
def test_fm27_27_2_reads_a_custom_tactic_with_its_selections_and_routines(
    build: str, separator: int
) -> None:
    match = find_layout(TacticsLayout, "tactics_man", 27, build)
    record = bytes.fromhex("2244001b02000102") + fm27_record(FM27_FIRST_TACTIC)[8:]
    unit = bytes.fromhex("020202") + bytes(8) + b"\xff"
    record = record.replace(unit, unit[:-1] + bytes((separator,)), 1)
    picks = (403, 405)
    names = ("Example Short Corner",) + (None,) * 19
    block = selection(TEAMS[0], tactic_count=1, tactics_value=0, slots=picks)
    section = tactics_man_body(
        selector=9901, schema=27, blocks=(block + record + set_piece_area_bytes(names),)
    )

    rows, counts = walk_tactic_blocks(section, TEAMS[:1], match.layout, "fictional.bin")

    assert match.exact
    (row,) = rows
    (tactic,) = row.tactics
    assert tactic.name == FM27_FIRST_TACTIC
    assert tactic.mentality_raw == 6
    assert len(tactic.slots) == 11
    assert tactic.walk_complete and tactic.oop_index_permutation
    assert row.selection_slots[:2] == picks
    assert row.routine_names == names
    assert counts.routine_blocks_complete == counts.tactic_blocks_count_matching == 1
    expected_separators = () if separator == 0xFF else ((0, 0, separator),)
    assert tactic.unit_separators == expected_separators
    assert counts.unknown_signature_records == counts.unknown_signature_records_read == 1


def test_fm27_starters_defend_in_the_indexed_slots() -> None:
    record = fm27_record(FM27_FIRST_TACTIC, oop_indexes=(0, 5, 2, 3, 4, 8, 6, 7, 1, 9, 10))
    rows, _counts = walk_tactic_blocks(
        fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    (tactic,) = rows[0].tactics
    assert tactic.walk_complete and tactic.oop_index_permutation
    slots = [tactic.slots[number] for number in (1, 5, 8)]
    assert [slot.out_of_possession_positions[0].raw for slot in slots] == [2, 10, 9]
    assert [slot.out_of_possession_position_index for slot in slots] == [5, 8, 1]
    resolved = []
    for slot in slots:
        index = slot.out_of_possession_position_index
        assert index is not None
        resolved.append(tactic.slots[index].out_of_possession_positions[0].label.name)
    assert resolved == ["MIDFIELDER_CENTRE", "MIDFIELDER_LEFT", "DEFENDER_RIGHT"]


def test_fm27_long_style_labels_do_not_drop_unlisted_tactics() -> None:
    styles = ("Example Style" + " (edited)" * 46, "Example Style " + "é" * 280)
    records = tuple(fm27_record(FM27_FIRST_TACTIC, style_name=style) for style in styles)
    unlisted = tuple(
        record[:7] + bytes((variant,)) + record[8:]
        for variant, record in zip((2, 3), records, strict=True)
    )
    routines = set_piece_area_bytes((None,) * 20)
    section = tactics_man_body(
        selector=9901,
        blocks=(
            selection(TEAMS[0], tactic_count=1, tactics_value=0)
            + fm27_record("Example Preset", preset=True)
            + routines,
            selection(TEAMS[1], tactic_count=2, tactics_value=0) + unlisted[0] * 2 + routines,
            selection(TEAMS[2], tactic_count=4, tactics_value=0) + unlisted[1] * 4 + routines,
        ),
        after_blocks=b"",
    )

    rows, counts = walk_tactic_blocks(section, TEAMS, FM27_LAYOUT, "fictional.bin")

    assert counts.tactic_blocks_count_matching == counts.tactic_blocks == 3
    assert counts.missing_tactics == 0
    assert counts.unknown_signature_records_read == 6
    assert [tuple(tactic.style_name for tactic in row.tactics) for row in rows] == [
        (FM27_STYLE,),
        (styles[0],) * 2,
        (styles[1],) * 4,
    ]
    assert all(
        tactic.walk_complete and tactic.oop_index_permutation
        for row in rows
        for tactic in row.tactics
    )


def test_fm27_listed_tactic_style_label_can_exceed_2048_bytes() -> None:
    style = "Example Style " + "é" * 1100
    record = fm27_record(FM27_FIRST_TACTIC, style_name=style)
    rows, counts = walk_tactic_blocks(
        fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    (tactic,) = rows[0].tactics
    assert tactic.style_name == style
    assert tactic.walk_complete
    assert counts.tactic_blocks_count_matching == 1


def test_fm27_style_label_cannot_cross_into_the_next_record() -> None:
    first = fm27_record(FM27_FIRST_TACTIC)
    length_at = first.index(FM27_STYLE.encode()) - 4
    claimed_length = len(first) - (length_at + 4) + 1
    damaged = first[:length_at] + struct.pack("<I", claimed_length) + first[length_at + 4 :]
    section = fm27_section((damaged, fm27_record("Example Following")))

    with pytest.raises(ReaderCheckError, match="ends inside a tactic style label"):
        walk_tactic_blocks(section, TEAMS[:1], FM27_LAYOUT, "fictional.bin")


def test_fm27_style_label_must_be_valid_utf8() -> None:
    style = "Example Style " + "x" * 400
    record = fm27_record(FM27_FIRST_TACTIC, style_name=style)
    damaged = record.replace(style.encode(), b"\xff" + style[1:].encode(), 1)

    with pytest.raises(ReaderCheckError, match="a tactic style label is not valid UTF-8"):
        walk_tactic_blocks(fm27_section((damaged,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin")


def test_fm27_tactic_name_still_has_its_own_length_limit() -> None:
    record = fm27_record("x" * 257)
    with pytest.raises(ReaderCheckError, match="a tactic name claims 257 bytes"):
        walk_tactic_blocks(fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin")


def test_fm27_preset_library_after_the_routines_is_not_a_team_tactic() -> None:
    section = fm27_section(
        (fm27_record(FM27_FIRST_TACTIC),), after_blocks=fm27_record("4-4-2", preset=True)
    )
    rows, counts = walk_tactic_blocks(section, TEAMS[:1], FM27_LAYOUT, "fictional.bin")

    assert [tactic.name for tactic in rows[0].tactics] == [FM27_FIRST_TACTIC]
    assert counts.preset_tactics == 0
    assert counts.tactic_blocks_count_matching == 1


def test_fm27_claimed_record_with_an_fm26_signature_is_not_found() -> None:
    fm26_shaped = bytes.fromhex("2242001a03000102") + fm27_record(FM27_FIRST_TACTIC)[8:]
    rows, counts = walk_tactic_blocks(
        fm27_section((fm26_shaped,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    assert rows[0].tactics == ()
    assert counts.tactic_blocks == 1
    assert counts.tactic_blocks_count_matching == 0


def test_fm27_slot_block_in_the_fm26_shape_ends_the_slot_walk() -> None:
    record = fm27_record(FM27_FIRST_TACTIC).replace(
        bytes.fromhex("000101"), bytes.fromhex("ff000101"), 1
    )
    rows, _counts = walk_tactic_blocks(
        fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    (tactic,) = rows[0].tactics
    assert not tactic.walk_complete


# Default slots 0, 4 and 8 and user slots 3, 6, 15 and 19 are named, one name in a second
# alphabet; the extra name is a second routine in the last counted group.
FM27_ROUTINE_NAMES: tuple[str | None, ...] = tuple(
    {
        0: "Example Near Post",
        3: "Example Short Corner",
        4: "Example Long Throw",
        6: "Example Back Post",
        8: "Exemple équipe",
        15: "Example Free Kick",
        19: "Example Wall Pass",
        20: "Example Late Run",
    }.get(slot)
    for slot in range(21)
)
# User routines store other tail flags than default ones do; each of the three values appears.
FM27_ROUTINE_FLAGS = tuple(slot % 3 for slot in range(21))


def test_fm27_named_default_and_user_routines_decode_in_stored_order() -> None:
    area = set_piece_area_bytes(FM27_ROUTINE_NAMES, FM27_ROUTINE_FLAGS)
    rows, counts = walk_tactic_blocks(
        fm27_section((fm27_record(FM27_FIRST_TACTIC),), routine_area=area),
        TEAMS[:1],
        FM27_LAYOUT,
        "fictional.bin",
    )

    assert rows[0].routine_names == FM27_ROUTINE_NAMES
    assert [tactic.name for tactic in rows[0].tactics] == [FM27_FIRST_TACTIC]
    assert counts.routine_blocks_complete == 1
    assert counts.tactic_blocks_count_matching == 1


def test_fm27_named_routines_read_as_the_fm26_layout_reads_the_same_area() -> None:
    area = set_piece_area_bytes(FM27_ROUTINE_NAMES, FM27_ROUTINE_FLAGS)
    fm27_rows, fm27_counts = walk_tactic_blocks(
        fm27_section((), routine_area=area), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )
    fm26_body = tactics_man_body(
        selector=9901,
        blocks=(selection(TEAMS[0], tactics_value=0, marker=b"\x42\x00") + area,),
        after_blocks=b"",
    )
    fm26_rows, fm26_counts = walk_tactic_blocks(fm26_body, TEAMS[:1], FM26_TACTICS, "fictional.bin")

    assert fm27_rows[0].routine_names == fm26_rows[0].routine_names == FM27_ROUTINE_NAMES
    assert fm27_counts.routine_blocks_complete == fm26_counts.routine_blocks_complete == 1


@pytest.mark.parametrize(
    "bad_name",
    (
        pytest.param(b"Example\xff", id="not-utf8"),
        pytest.param(b"Example\x01", id="control-character"),
    ),
)
def test_fm27_named_routine_that_does_not_decode_never_completes_the_walk(
    bad_name: bytes,
) -> None:
    area = set_piece_area_bytes(FM27_ROUTINE_NAMES)
    good_name = b"Example Short Corner"
    damaged = area.replace(
        struct.pack("<I", len(good_name)) + good_name,
        struct.pack("<I", len(bad_name)) + bad_name,
        1,
    )
    assert damaged != area

    rows, counts = walk_tactic_blocks(
        fm27_section((), routine_area=damaged), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    assert len(rows) == 1
    assert counts.routine_blocks_complete == 0


def test_fm27_routine_name_longer_than_the_layout_allows_never_completes_the_walk() -> None:
    names = list(FM27_ROUTINE_NAMES)
    highest = FM27_LAYOUT.routine_name_length_range[1]
    names[3] = "x" * (highest + 1)
    rows, counts = walk_tactic_blocks(
        fm27_section((), routine_area=set_piece_area_bytes(names)),
        TEAMS[:1],
        FM27_LAYOUT,
        "fictional.bin",
    )

    assert len(rows) == 1
    assert counts.routine_blocks_complete == 0


@pytest.mark.parametrize("missing", (1, 12, 40))
def test_fm27_truncated_named_routine_never_passes_complete_walk(missing: int) -> None:
    area = set_piece_area_bytes(FM27_ROUTINE_NAMES)
    rows, counts = walk_tactic_blocks(
        fm27_section((), routine_area=area[:-missing]), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )

    assert len(rows) == 1
    assert counts.routine_blocks_complete == 0


def with_slot_gap(record: bytes, block: int, gap: bytes) -> bytes:
    """Insert fictional bytes before one slot block without changing any setting unit."""
    cursor = -1
    for _ in range(block + 1):
        cursor = record.index(bytes.fromhex("440002"), cursor + 1)
    return record[:cursor] + gap + record[cursor:]


@pytest.mark.parametrize("slot", (0, 5, 10))
@pytest.mark.parametrize("signature_byte", (0, 2))
def test_fm27_gap_before_out_of_possession_preserves_decoded_slots(
    slot: int, signature_byte: int
) -> None:
    record = fm27_record(FM27_FIRST_TACTIC)
    record = record[:7] + bytes((signature_byte,)) + record[8:]
    plain, _ = walk_tactic_blocks(fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin")
    gapped = with_slot_gap(record, 2 * slot + 1, bytes(range(12)))
    rows, counts = walk_tactic_blocks(
        fm27_section((gapped,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )
    assert len(rows[0].tactics) == 1
    assert rows[0].tactics[0].walk_complete
    assert rows[0].tactics == plain[0].tactics
    assert counts.tactic_blocks_count_matching == 1
    assert counts.routine_blocks_complete == 1


def test_fm27_gap_preserves_unlisted_signature_separator_support() -> None:
    record = fm27_record(FM27_FIRST_TACTIC)
    record = record[:7] + b"\x02" + record[8:]
    unit = bytes.fromhex("020202") + bytes(8) + b"\xff"
    record = record.replace(unit, unit[:-1] + b"\x37", 1)
    record = with_slot_gap(record, 11, bytes(range(12)))
    rows, counts = walk_tactic_blocks(
        fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )
    assert len(rows[0].tactics) == 1
    assert rows[0].tactics[0].walk_complete
    assert rows[0].tactics[0].unit_separators == ((0, 0, 55),)
    assert counts.unknown_signature_records_read == 1


@pytest.mark.parametrize("width", (1, 11, 13, 24))
def test_fm27_does_not_search_arbitrary_gaps(width: int) -> None:
    record = with_slot_gap(fm27_record(FM27_FIRST_TACTIC), 1, bytes(width))
    rows, _ = walk_tactic_blocks(fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin")
    assert not rows[0].tactics[0].walk_complete
    assert rows[0].tactics[0].slots == ()


def test_fm27_does_not_skip_a_gap_before_an_in_possession_block() -> None:
    record = with_slot_gap(fm27_record(FM27_FIRST_TACTIC), 2, bytes(12))
    rows, _ = walk_tactic_blocks(fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin")
    assert not rows[0].tactics[0].walk_complete
    assert len(rows[0].tactics[0].slots) == 1


def test_fm27_does_not_skip_a_malformed_block_starting_with_the_slot_tag() -> None:
    gap = bytes.fromhex("440002") + bytes(9)
    record = with_slot_gap(fm27_record(FM27_FIRST_TACTIC), 1, gap)
    rows, _ = walk_tactic_blocks(fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin")
    assert not rows[0].tactics[0].walk_complete


def test_fm27_gap_cannot_borrow_slots_from_the_next_record() -> None:
    record = fm27_record(FM27_FIRST_TACTIC)
    first = record.index(bytes.fromhex("440002"))
    second = record.index(bytes.fromhex("440002"), first + 1)
    truncated = record[:second] + bytes(12)
    following = fm27_record("Example Following")
    rows, _ = walk_tactic_blocks(
        fm27_section((truncated, following)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )
    assert len(rows[0].tactics) == 2
    assert not rows[0].tactics[0].walk_complete
    assert rows[0].tactics[0].slots == ()
    assert rows[0].tactics[1].walk_complete


def test_a_layout_without_gap_support_keeps_rejecting_extra_bytes() -> None:
    record = with_slot_gap(fm27_record(FM27_FIRST_TACTIC), 1, bytes(12))
    rows, _ = walk_tactic_blocks(
        fm27_section((record,)),
        TEAMS[:1],
        replace(FM27_LAYOUT, in_possession_gap_bytes=0),
        "fictional.bin",
    )
    assert not rows[0].tactics[0].walk_complete


@pytest.mark.parametrize("damage", ("constant", "index"))
def test_fm27_gapped_unlisted_record_still_requires_valid_blocks_and_indexes(
    damage: str,
) -> None:
    record = fm27_record(FM27_FIRST_TACTIC)
    record = record[:7] + b"\x02" + record[8:]
    record = with_slot_gap(record, 11, bytes(12))
    if damage == "constant":
        record = record.replace(bytes.fromhex("000101"), bytes(3), 1)
    else:
        record = record[:-1] + b"\x00"
    rows, counts = walk_tactic_blocks(
        fm27_section((record,)), TEAMS[:1], FM27_LAYOUT, "fictional.bin"
    )
    assert rows[0].tactics == ()
    assert counts.unknown_signature_records_read == 0
