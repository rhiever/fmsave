"""Walking the manager's team blocks in `tactics_man` and building the two tables from them.

Most of this section is a store of line-ups for other clubs, which this reader never walks.
What it does walk is the stored blocks of the managed club's teams, found by team id.
A team can have no stored block. Each block holds its team's selection, its copy of every
tactic the manager has, and its set-piece routine groups, which become three tables.

Two rules keep the walk honest. A tactic record is bounded by the **next signature**, never by
the walk: the bytes after a record's last slot block are not decoded at all, so a record whose
slot walk breaks costs its own slots and nothing else, and the count in front of the records
says how many to look for. A block whose listed signatures fall short of that count is retried
once with unlisted signature variants read as records too, and the retry is kept only when it
reads exactly the claimed records, each one whole. On the unlisted records alone a setting
unit's separator byte may hold any value; it is counted, not shipped. A routine is found by its terminator and
decoded **backwards**, by length: its name is never matched against text, because an empty
slot stores a name of length zero and one save's style code happens to be the terminator's
own last four bytes.
"""

from __future__ import annotations

import functools
import re
import struct
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from fmsave._errors import ReaderCheckError, UnsupportedGameError
from fmsave._frozen import FrozenMapping
from fmsave._layouts import TacticsLayout, find_layout
from fmsave._reader_stats import SelectionStats, TacticStats
from fmsave.models.captaincy import Captaincy
from fmsave.models.common import CodedValue
from fmsave.models.players import Player
from fmsave.models.tactics import (
    Mentality,
    Selection,
    SetPieceRoutine,
    Tactic,
    TacticPosition,
    TacticSettingUnit,
    TacticSlot,
)
from fmsave.readers._common import MISSING_REFERENCE, TACTICS_SECTION, layout_mismatch
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.player_scan import PlayerRecords
from fmsave.table import Table

_UINT8 = struct.Struct("<B")
_UINT16 = struct.Struct("<H")
_UINT32 = struct.Struct("<I")
# Each pair gives the humans and tactics_man schemas, in that order.
CAPTAINCY_SCHEMAS_BY_BUILD = {
    "26.1.0+2245540": (21, 26),
    "26.3.1+2314564": (21, 26),
    "26.3.2+2329565": (21, 26),
    "27.0.0+2486695": (24, 26),
    "27.0.1+2494687": (24, 26),
    "27.1.0+2505117": (24, 26),
    "27.1.1+2511875": (24, 26),
    "27.2.0+2531741": (24, 27),
}
_UNIT_WORD_BITS = 32
_UNIT_WORD_MASK = (1 << _UNIT_WORD_BITS) - 1
# How many leading bytes the tactic signatures share before the bytes that tell their
# variants apart, used to find, count and retry records whose variant the layout does not list.
_SIGNATURE_LEAD_BYTES = 4

# A role change alters the last setting unit's high word. Player instructions can add
# units before it or change the first field. The high word is reused across phases and
# positions, and can even be shared by different roles at the same position. Only use
# combinations that matched one observed role.
_IN_POSSESSION_ROLES: dict[tuple[TacticPosition, int], str] = {
    (TacticPosition.GOALKEEPER, 0x401000): "Ball-Playing Goalkeeper",
    (TacticPosition.DEFENDER_RIGHT, 0x400004): "Full-Back",
    (TacticPosition.DEFENDER_RIGHT, 0x400008): "Wing-Back",
    (TacticPosition.DEFENDER_LEFT, 0x400004): "Full-Back",
    (TacticPosition.DEFENDER_LEFT, 0x400008): "Wing-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x200002): "Centre-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x1200000): "Ball-Playing Centre-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x204000): "Advanced Centre-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x20200000): "No-Nonsense Centre-Back",
    (TacticPosition.DEFENSIVE_MIDFIELDER, 0x408000): "Deep-Lying Playmaker",
    (TacticPosition.DEFENSIVE_MIDFIELDER, 0x410000): "Box-to-Box Midfielder",
    (TacticPosition.DEFENSIVE_MIDFIELDER, 0x200010): "Defensive Midfielder",
    (TacticPosition.ATTACKING_MIDFIELDER_RIGHT, 0x400000): "Inverted Winger",
    (TacticPosition.ATTACKING_MIDFIELDER_RIGHT, 0x8800000): "Inside Forward",
    (TacticPosition.ATTACKING_MIDFIELDER_LEFT, 0x400000): "Inverted Winger",
    (TacticPosition.ATTACKING_MIDFIELDER_LEFT, 0x8800000): "Inside Forward",
    (TacticPosition.ATTACKING_MIDFIELDER_CENTRE, 0x820000): "Advanced Playmaker",
    # Free Role and Shadow Striker can share 0x800000 at attacking midfield.
    (TacticPosition.STRIKER_CENTRE, 0x800800): "Centre Forward",
    (TacticPosition.STRIKER_CENTRE, 0x880000): "Poacher",
    (TacticPosition.STRIKER_CENTRE, 0x80800000): "Channel Forward",
}
_OUT_OF_POSSESSION_ROLES: dict[tuple[TacticPosition, int], str] = {
    (TacticPosition.GOALKEEPER, 0x400001): "Goalkeeper",
    (TacticPosition.GOALKEEPER, 0x800002): "Sweeper Keeper",
    (TacticPosition.DEFENDER_RIGHT, 0x200200): "Full-Back",
    (TacticPosition.DEFENDER_LEFT, 0x200200): "Full-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x200008): "Centre-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x200010): "Stopping Centre-Back",
    (TacticPosition.DEFENDER_CENTRE, 0x200020): "Covering Centre-Back",
    (TacticPosition.DEFENSIVE_MIDFIELDER, 0x208000): "Defensive Midfielder",
    (TacticPosition.DEFENSIVE_MIDFIELDER, 0x420000): "Pressing Defensive Midfielder",
    (TacticPosition.MIDFIELDER_RIGHT, 0x400000): "Wide Midfielder",
    (TacticPosition.MIDFIELDER_LEFT, 0x400000): "Wide Midfielder",
    (TacticPosition.MIDFIELDER_CENTRE, 0x500000): "Central Midfielder",
    (TacticPosition.MIDFIELDER_CENTRE, 0x8800000): "Pressing Central Midfielder",
    (TacticPosition.ATTACKING_MIDFIELDER_RIGHT, 0x200000): "Tracking Winger",
    (TacticPosition.ATTACKING_MIDFIELDER_RIGHT, 0x400000): "Winger",
    (TacticPosition.ATTACKING_MIDFIELDER_LEFT, 0x200000): "Tracking Winger",
    (TacticPosition.ATTACKING_MIDFIELDER_LEFT, 0x400000): "Winger",
    (TacticPosition.ATTACKING_MIDFIELDER_CENTRE, 0x80200000): "Tracking Attacking Midfielder",
    (TacticPosition.ATTACKING_MIDFIELDER_CENTRE, 0x40400000): "Attacking Midfielder",
    (TacticPosition.STRIKER_CENTRE, 0x400000): "Centre Forward",
}


@dataclass(frozen=True, slots=True)
class RawTactic:
    """One tactic record as the walk read it, before any club or team is joined to it.

    `mentality_raw` is the instruction byte the layout names as the mentality code, picked out
    here so the layout's own index is what decides which byte it is.

    `walk_complete` is False when the record's slot walk stopped early, in which case `slots`
    holds the slots decoded before it stopped. `oop_index_permutation` says whether the
    out-of-possession index bytes of the slots read are a permutation of 0 to one less than
    the number of slots a record holds.

    `unit_separators` holds (slot block, unit, stored value) for each setting unit whose
    separator byte is not the layout's, which only a walk told to accept any separator reads.
    Slot blocks count from 0 in stored order, so block 2n is slot n's in-possession block and
    2n + 1 its out-of-possession one; units count from 0 within their block.
    """

    name: str
    team_instructions: bytes
    mentality_raw: int
    style_name: str
    style_code: int
    slots: tuple[TacticSlot, ...]
    walk_complete: bool
    oop_index_permutation: bool
    unit_separators: tuple[tuple[int, int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class RawTacticBlock:
    """One team block as the walk read it: its team, its tactics and its routine slots.

    `selectors` holds every player selector the block's selection part stores, which the table
    builder resolves for the reader's checks. `selection_slots` holds the selection's starter
    and substitute places exactly as stored, empty places included, which the selections are
    built from.
    """

    team_id: int
    tactics: tuple[RawTactic, ...]
    routine_names: tuple[str | None, ...]
    selectors: tuple[int, ...] = field(repr=False)
    selection_slots: tuple[int, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class TacticWalkCounts:
    """What the walk over the team blocks counted, besides what the blocks themselves hold.

    `club_team_count` is how many teams the managed club fields, `blocks_found` how many of
    them the section stores exactly one block for, and `header_blocks` the number of blocks
    the section header claims. `stored_blocks` is how many blocks the section holds, found by
    structure rather than by team id, which includes the blocks of any national teams the
    manager also runs; it is 0 when the first one is not where the header ends.
    `stored_club_blocks` counts structurally located blocks naming one of the club teams.
    A club team can have no stored block. Duplicate blocks count separately here, so the
    team-id locator must still account for each stored block.
    `tactic_blocks` counts blocks whose stored count claims a tactic record, and
    `tactic_blocks_count_matching` those where every record the count claims was found.
    `preset_tactics` counts the records carrying the preset signature, which are
    decoded along with the other records in the team's declared list. `routine_blocks_complete`
    counts blocks whose default runs and counted routine groups were all read completely.

    The rest say why records are missing without deciding anything. `empty_tactic_blocks`
    counts blocks that claim no record, `flagged_tactic_counts` those of them whose stored
    count was nonzero but overridden by the no-tactics value, and `missing_tactics` the
    records claimed but not found. `unknown_signature_records` counts places in front of a
    block's routine area that open like a tactic signature but match none the layout lists,
    and `signatures_after_routines` the user or alternate signatures stored behind a block's
    routine area and before the next block, which the walk never reads as that block's
    records. The last block is left out of it: other records follow its routines.

    `unknown_signature_records_read` counts the unlisted-signature records the lenient retry
    read into a block's list; they count toward neither `preset_tactics` nor
    `missing_tactics`. `unknown_signature_bytes` holds (position, stored value, count) for each
    byte where an unlisted signature differs from its nearest listed one, positions counted from
    0 at the signature's start, over every place `unknown_signature_records` counts.

    `unlisted_record_units` counts the setting units of those unlisted-signature records, and
    `unit_separators` holds (slot block, unit, stored value, count) for each of their units
    whose separator byte is not the layout's, numbered as `RawTactic.unit_separators` numbers
    them.
    """

    club_team_count: int
    header_blocks: int
    stored_blocks: int
    stored_club_blocks: int
    blocks_found: int
    tactic_blocks: int
    tactic_blocks_count_matching: int
    preset_tactics: int
    routine_blocks_complete: int
    empty_tactic_blocks: int = 0
    flagged_tactic_counts: int = 0
    missing_tactics: int = 0
    unknown_signature_records: int = 0
    signatures_after_routines: int = 0
    unknown_signature_records_read: int = 0
    unknown_signature_bytes: tuple[tuple[int, int, int], ...] = ()
    unlisted_record_units: int = 0
    unit_separators: tuple[tuple[int, int, int, int], ...] = ()


def find_tactics_layout(schema: int | None, build: str) -> TacticsLayout:
    """Look up the tactics layout for a `tactics_man` schema, falling back to the build."""
    return find_layout(TacticsLayout, TACTICS_SECTION, schema, build).layout


def _too_short(file_name: str, what: str) -> Exception:
    return layout_mismatch(file_name, f"the section ends inside {what}", TACTICS_SECTION)


def read_tactics_header(section: bytes, layout: TacticsLayout, file_name: str) -> tuple[int, int]:
    """The human manager's selector and the number of team blocks the header claims.

    Raises:
        ReaderCheckError: The section is too short to hold its header, or the header's constant
            byte is not where the layout says it is.
    """
    if layout.first_block_offset > len(section):
        raise layout_mismatch(
            file_name,
            f"the section holds {len(section)} bytes, too few for its "
            f"{layout.first_block_offset}-byte header",
            TACTICS_SECTION,
        )
    if section[layout.header_marker_offset] != layout.header_marker:
        raise layout_mismatch(
            file_name,
            "the header's constant byte is not where fmsave expects it",
            TACTICS_SECTION,
        )
    (selector,) = _UINT32.unpack_from(section, layout.selector_offset)
    (block_count,) = _UINT32.unpack_from(section, layout.block_count_offset)
    return selector, block_count


def _block_starts(
    section: bytes, club_team_ids: Sequence[int], layout: TacticsLayout
) -> dict[int, int]:
    """The start offset of each team's own block, for the teams stored exactly once.

    A team id the six locator bytes match nowhere, or in several places, gets no block: a
    second match means the offset the walk would start from is a guess.
    """
    starts: dict[int, int] = {}
    for team_id in club_team_ids:
        needle = _UINT32.pack(team_id) + layout.block_marker
        first = section.find(needle)
        if first < 0 or section.find(needle, first + 1) >= 0:
            continue
        starts[team_id] = first
    return starts


def _stored_block_starts(section: bytes, layout: TacticsLayout, file_name: str) -> list[int]:
    """The start of every team block the section stores, in order, found by structure.

    A block is a team id, the block marker and a whole selection part, so every marker hit is
    tried as the end of a team id and kept when the selection part after it parses. This finds
    blocks for teams the club index does not list, such as the manager's national teams.
    """
    starts: list[int] = []
    marker_at = section.find(layout.block_marker, layout.first_block_offset + _UINT32.size)
    while marker_at >= 0:
        block_start = marker_at - _UINT32.size
        try:
            _read_selection_part(section, block_start, len(section), layout, file_name)
        except ReaderCheckError:
            pass
        else:
            starts.append(block_start)
        marker_at = section.find(layout.block_marker, marker_at + 1)
    return starts


def _read_text(
    section: bytes,
    cursor: int,
    limit: int,
    file_name: str,
    what: str,
    *,
    length_range: tuple[int, int] | None = None,
) -> tuple[str, int]:
    """One length-prefixed UTF-8 string and the offset just past it, within `limit`."""
    if cursor + _UINT32.size > limit:
        raise _too_short(file_name, f"the length of {what}")
    (length,) = _UINT32.unpack_from(section, cursor)
    cursor += _UINT32.size
    if length_range is not None and not length_range[0] <= length <= length_range[1]:
        lowest_length, highest_length = length_range
        raise layout_mismatch(
            file_name,
            f"{what} claims {length} bytes, outside the {lowest_length} to {highest_length} "
            "fmsave expects",
            TACTICS_SECTION,
        )
    if cursor + length > limit:
        raise _too_short(file_name, what)
    try:
        text = section[cursor : cursor + length].decode("utf-8")
    except UnicodeDecodeError as decode_error:
        raise layout_mismatch(file_name, f"{what} is not valid UTF-8", TACTICS_SECTION) from (
            decode_error
        )
    return text, cursor + length


def _read_selector_list(
    section: bytes, cursor: int, limit: int, layout: TacticsLayout, file_name: str, what: str
) -> tuple[tuple[int, ...], int]:
    """One selector list and the offset just past it.

    Nothing caps the count but the bytes left in the section: one list of 99 selectors exists
    on the saves measured, so a fixed cap would have to be wider than any shape check it gives.
    """
    if cursor + _UINT32.size > limit:
        raise _too_short(file_name, f"the count of {what}")
    (count,) = _UINT32.unpack_from(section, cursor)
    cursor += _UINT32.size
    item_bytes = _UINT8.size + _UINT32.size
    if count > (limit - cursor) // item_bytes:
        raise layout_mismatch(
            file_name,
            f"{what} claims {count} entries and the section ends first",
            TACTICS_SECTION,
        )
    selectors: list[int] = []
    for _ in range(count):
        if section[cursor] != layout.list_item_lead_byte:
            raise layout_mismatch(
                file_name, f"an entry of {what} is not led as fmsave expects", TACTICS_SECTION
            )
        selectors.append(_UINT32.unpack_from(section, cursor + _UINT8.size)[0])
        cursor += item_bytes
    return tuple(selectors), cursor


def _expect_bytes(section: bytes, cursor: int, expected: bytes, file_name: str, what: str) -> int:
    if section[cursor : cursor + len(expected)] != expected:
        raise layout_mismatch(file_name, f"{what} is not where fmsave expects it", TACTICS_SECTION)
    return cursor + len(expected)


@dataclass(frozen=True, slots=True)
class _SelectionPart:
    """One block's selection part: its selectors, its stored places and its tactic count.

    `count_flagged` is True when the no-tactics value overrode a nonzero stored count.
    """

    selectors: tuple[int, ...]
    slots: tuple[int, ...]
    tactic_count: int
    end: int
    captain_order: tuple[int, ...] = field(repr=False)
    captain_selector: int = field(repr=False)
    count_flagged: bool = False


def _read_selection_part(
    section: bytes, block_start: int, block_end: int, layout: TacticsLayout, file_name: str
) -> _SelectionPart:
    """Walk a block's selection part, which is read for its selectors and its tactic count.

    The starter and substitute places ship as the selections. Who takes which set piece and how
    the squad is ordered are out of scope: those lists are walked to reach the tactic count and
    to count how many selectors name a player.

    Raises:
        ReaderCheckError: A constant the block is built around is not where the layout says,
            a count runs past the end of the section, or the section ends inside the part.
        UnsupportedGameError: The layout supports only an explicit zero tactic count but
            this selection claims records or has an inconsistent no-tactics flag.
    """
    cursor = _expect_bytes(
        section,
        block_start + _UINT32.size,
        layout.block_marker,
        file_name,
        "a team block's marker",
    )
    _label, cursor = _read_text(
        section,
        cursor,
        block_end,
        file_name,
        "a selection label",
        length_range=layout.name_length_range,
    )
    selectors: list[int] = []
    slots_start = cursor
    slots_bytes = layout.selection_slot_count * _UINT32.size
    if cursor + slots_bytes > block_end:
        raise _too_short(file_name, "a block's selection slots")
    for slot in range(layout.selection_slot_count):
        selectors.append(_UINT32.unpack_from(section, cursor + slot * _UINT32.size)[0])
    cursor += slots_bytes
    cursor = _expect_bytes(
        section, cursor, layout.selection_end_marker, file_name, "a selection's end marker"
    )
    captain_order, cursor = _read_selector_list(
        section, cursor, block_end, layout, file_name, "the first selector list"
    )
    selectors.extend(captain_order)
    second_list, cursor = _read_selector_list(
        section, cursor, block_end, layout, file_name, "the second selector list"
    )
    selectors.extend(second_list)
    if cursor + _UINT8.size + _UINT32.size > block_end:
        raise _too_short(file_name, "a block's single selector")
    if section[cursor] != layout.list_item_lead_byte:
        raise layout_mismatch(
            file_name, "a block's single selector is not led as fmsave expects", TACTICS_SECTION
        )
    (captain_selector,) = _UINT32.unpack_from(section, cursor + _UINT8.size)
    selectors.append(captain_selector)
    cursor += _UINT8.size + _UINT32.size
    # The observed marker variants introduce the same counted selector lists. Accept
    # only a known marker, then validate every list and the following order marker.
    for marker in layout.taker_markers:
        if section[cursor : cursor + len(marker)] == marker:
            cursor += len(marker)
            break
    else:
        raise layout_mismatch(
            file_name, "a block's set-piece marker is not where fmsave expects it", TACTICS_SECTION
        )
    for _ in range(layout.taker_list_count):
        one_list, cursor = _read_selector_list(
            section, cursor, block_end, layout, file_name, "a set-piece list"
        )
        selectors.extend(one_list)
    cursor = _expect_bytes(
        section, cursor, layout.order_marker, file_name, "a block's order marker"
    )
    for _ in range(layout.order_list_count):
        one_list, cursor = _read_selector_list(
            section, cursor, block_end, layout, file_name, "an order list"
        )
        selectors.extend(one_list)
    if cursor + _UINT8.size + _UINT32.size + _UINT16.size > block_end:
        raise _too_short(file_name, "a block's tactic count")
    if section[cursor] != layout.tactic_count_lead_byte:
        raise layout_mismatch(
            file_name,
            "the byte in front of a block's tactic count is not zero as fmsave expects",
            TACTICS_SECTION,
        )
    cursor += _UINT8.size
    (tactics_value,) = _UINT32.unpack_from(section, cursor)
    cursor += _UINT32.size
    (tactic_count,) = _UINT16.unpack_from(section, cursor)
    if not layout.tactic_records_supported and (
        tactic_count or tactics_value != layout.no_tactics_value
    ):
        raise UnsupportedGameError(
            f"{file_name}: populated or inconsistent tactic records are not supported by this layout"
        )
    # The word in front of the count is the layout's no-tactics value on exactly the blocks
    # whose count is zero, on every block of every save measured, so it is read as the flag it
    # is: a block that carries it holds no record whatever the count says.
    count_flagged = tactics_value == layout.no_tactics_value and tactic_count != 0
    if tactics_value == layout.no_tactics_value:
        tactic_count = 0
    return _SelectionPart(
        tuple(selector for selector in selectors if selector != MISSING_REFERENCE),
        tuple(
            _UINT32.unpack_from(section, slots_start + slot * _UINT32.size)[0]
            for slot in range(layout.selection_slot_count)
        ),
        tactic_count,
        cursor + _UINT16.size,
        captain_order,
        captain_selector,
        count_flagged,
    )


def read_captaincy(
    section: bytes,
    layout: TacticsLayout,
    file_name: str,
    club_uid: int,
    team_id: int,
    manager_selector: int,
    players: PlayerRecords,
) -> Captaincy | None:
    """Resolve the first two assignments when the separate captain selector agrees."""
    header_selector, declared_blocks = read_tactics_header(section, layout, file_name)
    if header_selector != manager_selector:
        raise layout_mismatch(file_name, "the tactics manager does not match", TACTICS_SECTION)
    marker = _UINT32.pack(team_id) + layout.block_marker
    start = section.find(marker, layout.first_block_offset)
    if start >= 0 and section.find(marker, start + 1) >= 0:
        raise layout_mismatch(file_name, "the senior team's tactics are ambiguous", TACTICS_SECTION)
    starts = _stored_block_starts(section, layout, file_name)
    selection = None
    if start >= 0:
        block_end = next((at for at in starts if at > start), len(section))
        selection = _read_selection_part(section, start, block_end, layout, file_name)
    if len(starts) != declared_blocks or (starts and starts[0] != layout.first_block_offset):
        raise layout_mismatch(file_name, "the tactics block count does not match", TACTICS_SECTION)
    if selection is None:
        return None
    order = selection.captain_order
    captain = selection.captain_selector
    if not order or captain != order[0] or captain in (0, MISSING_REFERENCE):
        return Captaincy(club_uid, team_id, None, None)

    captain_position = players.position_by_pindex.get(captain - 1)
    vice = order[1] if len(order) > 1 else MISSING_REFERENCE
    vice_position = (
        None
        if vice in (0, MISSING_REFERENCE, captain)
        else players.position_by_pindex.get(vice - 1)
    )
    return Captaincy(
        club_uid,
        team_id,
        None if captain_position is None else players.uids[captain_position],
        None if vice_position is None else players.uids[vice_position],
    )


def decode_setting_unit(unit: bytes, layout: TacticsLayout) -> TacticSettingUnit:
    """One setting unit's head byte and its two bit fields, the wider one as three words."""
    first_field_at = len(layout.unit_lead) + _UINT8.size
    second_field_at = first_field_at + layout.unit_first_field_bytes + _UINT8.size
    head_byte = unit[len(layout.unit_lead)]
    first_bits = int.from_bytes(
        unit[first_field_at : first_field_at + layout.unit_first_field_bytes], "little"
    )
    second_field = int.from_bytes(
        unit[second_field_at : second_field_at + layout.unit_second_field_bytes], "little"
    )
    return TacticSettingUnit(
        head_byte,
        first_bits,
        second_field & _UNIT_WORD_MASK,
        (second_field >> _UNIT_WORD_BITS) & _UNIT_WORD_MASK,
        (second_field >> (2 * _UNIT_WORD_BITS)) & _UNIT_WORD_MASK,
    )


def _mask_positions(mask: int, layout: TacticsLayout) -> tuple[CodedValue[TacticPosition], ...]:
    """The positions a slot's mask sets, in ascending bit number, flags left out."""
    return tuple(
        CodedValue.from_raw(TacticPosition, bit_number)
        for bit_number in range(layout.position_bit_count)
        if mask >> bit_number & 1
    )


@dataclass(frozen=True, slots=True)
class _SlotBlock:
    """One of the 22 slot blocks of a tactic record.

    `unit_separators` holds (unit, stored value) for each unit whose separator byte is not the
    layout's, which only a walk told to accept any separator reads.
    """

    mask: int
    setting_count: int
    settings: tuple[TacticSettingUnit, ...]
    role_bits: int
    trail_bits: int
    position_index: int | None
    end: int
    unit_separators: tuple[tuple[int, int], ...] = ()


def _read_slot_block(
    section: bytes,
    cursor: int,
    record_end: int,
    layout: TacticsLayout,
    *,
    with_index_byte: bool,
    any_separator: bool = False,
) -> _SlotBlock | None:
    """One slot block, or None when the bytes at `cursor` are not one.

    `record_end` is where this record's own bytes stop, which is the next signature in the team
    block or the block's own end: a block that would reach past it is not this record's, so the
    walk stops instead of decoding the next record's bytes as this one's slots.

    `any_separator` lets a setting unit store any value in its separator byte, which records
    under some unlisted signatures do; each such unit is kept in `unit_separators`. Every other
    byte is checked as on a strict walk.

    A slot block that does not decode is not an error: it ends the record's walk, which is
    counted, and the record after it starts at the next signature either way.
    """
    if section[cursor : cursor + len(layout.slot_tag)] != layout.slot_tag:
        return None
    cursor += len(layout.slot_tag)
    if cursor + _UINT32.size + len(layout.slot_constant) + _UINT32.size > record_end:
        return None
    (mask,) = _UINT32.unpack_from(section, cursor)
    cursor += _UINT32.size
    if section[cursor : cursor + len(layout.slot_constant)] != layout.slot_constant:
        return None
    cursor += len(layout.slot_constant)
    (setting_count,) = _UINT32.unpack_from(section, cursor)
    cursor += _UINT32.size
    lowest_count, highest_count = layout.unit_count_range
    if not lowest_count <= setting_count <= highest_count:
        return None
    units_end = cursor + layout.role_bits_bytes + setting_count * layout.unit_bytes
    block_end = units_end + layout.trail_bytes + (_UINT8.size if with_index_byte else 0)
    if block_end > record_end:
        return None
    role_bits = int.from_bytes(section[cursor : cursor + layout.role_bits_bytes], "little")
    cursor += layout.role_bits_bytes
    settings: list[TacticSettingUnit] = []
    unit_separators: list[tuple[int, int]] = []
    separator_at = len(layout.unit_lead) + _UINT8.size + layout.unit_first_field_bytes
    for unit_number in range(setting_count):
        unit = section[cursor : cursor + layout.unit_bytes]
        if unit[: len(layout.unit_lead)] != layout.unit_lead:
            return None
        separator = unit[separator_at]
        if separator != layout.unit_separator:
            if not any_separator:
                return None
            unit_separators.append((unit_number, separator))
        settings.append(decode_setting_unit(unit, layout))
        cursor += layout.unit_bytes
    trail_bits = int.from_bytes(section[cursor : cursor + layout.trail_bytes], "little")
    cursor += layout.trail_bytes
    position_index = None
    if with_index_byte:
        position_index = section[cursor]
        cursor += _UINT8.size
    return _SlotBlock(
        mask,
        setting_count,
        tuple(settings),
        role_bits,
        trail_bits,
        position_index,
        cursor,
        tuple(unit_separators),
    )


def _slot_role(
    positions: tuple[CodedValue[TacticPosition], ...],
    settings: tuple[TacticSettingUnit, ...],
    labels: Mapping[tuple[TacticPosition, int], str],
) -> str | None:
    if len(positions) != 1 or not settings:
        return None
    final_setting = settings[-1]
    if final_setting.second_bits_low or final_setting.second_bits_middle:
        return None
    return labels.get((positions[0].label, final_setting.second_bits_high))


def _slot_from_pair(
    number: int, in_possession: _SlotBlock, out_of_possession: _SlotBlock, layout: TacticsLayout
) -> TacticSlot:
    unknown: dict[str, int] = {
        "in_possession_role_bits": in_possession.role_bits,
        "in_possession_trail_bits": in_possession.trail_bits,
        "out_of_possession_role_bits": out_of_possession.role_bits,
        "out_of_possession_trail_bits": out_of_possession.trail_bits,
    }
    if out_of_possession.position_index is not None:
        unknown["out_of_possession_position_index"] = out_of_possession.position_index
    in_positions = _mask_positions(in_possession.mask, layout)
    out_positions = _mask_positions(out_of_possession.mask, layout)
    return TacticSlot(
        number,
        in_positions,
        in_possession.mask,
        in_possession.setting_count,
        in_possession.settings,
        out_positions,
        out_of_possession.mask,
        out_of_possession.setting_count,
        out_of_possession.settings,
        FrozenMapping(unknown),
        in_possession_role=_slot_role(in_positions, in_possession.settings, _IN_POSSESSION_ROLES),
        out_of_possession_role=_slot_role(
            out_positions, out_of_possession.settings, _OUT_OF_POSSESSION_ROLES
        ),
    )


def _read_tactic_record(
    section: bytes,
    signature_at: int,
    record_end: int,
    layout: TacticsLayout,
    file_name: str,
    *,
    any_separator: bool = False,
) -> RawTactic:
    """One stored tactic record, walked as far as its slot blocks allow.

    `record_end` is where the record's own bytes stop: the next signature inside the team
    block, or the block's end when it is the last record. Nothing here reads past it, so a
    record whose walk breaks cannot take its slots from the record that follows it.
    `any_separator` is passed to every slot block, as `_read_slot_block` describes.

    Raises:
        ReaderCheckError: The record's name or style label does not decode, or its fixed part
            runs past the end of the record. The slot blocks are different: a slot that does
            not decode ends the walk and is reported, because the record after this one starts
            at the next signature rather than where this walk stopped.
    """
    cursor = signature_at + len(layout.user_signature)
    name, cursor = _read_text(
        section,
        cursor,
        record_end,
        file_name,
        "a tactic name",
        length_range=layout.name_length_range,
    )
    cursor += layout.name_zero_bytes
    if cursor + layout.team_instruction_bytes > record_end:
        raise _too_short(file_name, "a tactic's team instructions")
    team_instructions = section[cursor : cursor + layout.team_instruction_bytes]
    cursor += layout.team_instruction_bytes
    # The game can append to the style label each time a tactic is customized.
    style_name, cursor = _read_text(section, cursor, record_end, file_name, "a tactic style label")
    if cursor + layout.style_code_bytes > record_end:
        raise _too_short(file_name, "a tactic's style code")
    style_code = int.from_bytes(section[cursor : cursor + layout.style_code_bytes], "little")
    cursor += layout.style_code_bytes
    slots: list[TacticSlot] = []
    index_bytes: list[int] = []
    unit_separators: list[tuple[int, int, int]] = []
    walk_complete = True
    for number in range(layout.slot_count):
        in_possession = _read_slot_block(
            section,
            cursor,
            record_end,
            layout,
            with_index_byte=False,
            any_separator=any_separator,
        )
        if in_possession is None:
            walk_complete = False
            break
        out_start = in_possession.end
        gap_end = out_start + layout.in_possession_gap_bytes
        tag = layout.slot_tag
        if (
            layout.in_possession_gap_bytes > 0
            and gap_end + len(tag) <= record_end
            and section[out_start : out_start + len(tag)] != tag
            and section[gap_end : gap_end + len(tag)] == tag
        ):
            out_start = gap_end
        out_of_possession = _read_slot_block(
            section,
            out_start,
            record_end,
            layout,
            with_index_byte=True,
            any_separator=any_separator,
        )
        if out_of_possession is None:
            walk_complete = False
            break
        for slot_block, block in enumerate((in_possession, out_of_possession), 2 * number):
            unit_separators.extend((slot_block, *found) for found in block.unit_separators)
        slots.append(_slot_from_pair(number, in_possession, out_of_possession, layout))
        if out_of_possession.position_index is not None:
            index_bytes.append(out_of_possession.position_index)
        cursor = out_of_possession.end
    return RawTactic(
        name,
        bytes(team_instructions),
        team_instructions[layout.mentality_index],
        style_name,
        style_code,
        tuple(slots),
        walk_complete,
        sorted(index_bytes) == list(range(layout.slot_count)),
        tuple(unit_separators),
    )


def _read_routine_name(section: bytes, terminator_at: int, layout: TacticsLayout) -> str | None:
    """The name a routine terminator ends, decoded backwards by its stored length.

    The shortest length whose stored word sits exactly that many bytes in front of the
    terminator wins. A slot with no routine stores a length of zero, so an empty name is a
    routine and not a failure; None means these bytes end no routine at all. A layout that
    supports only unnamed slots rejects a positive matched length before decoding its text.
    """
    lowest_length, highest_length = layout.routine_name_length_range
    for length in range(lowest_length, highest_length + 1):
        length_at = terminator_at - _UINT32.size - length
        if length_at < 0:
            return None
        (stored_length,) = _UINT32.unpack_from(section, length_at)
        if stored_length != length:
            continue
        if length and not layout.named_routines_supported:
            raise UnsupportedGameError("named set-piece routines are not supported by this layout")
        candidate = section[length_at + _UINT32.size : length_at + _UINT32.size + length]
        try:
            text = candidate.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if any(character < " " for character in text):
            continue
        return text
    return None


@functools.cache
def _routine_tail_pattern(layout: TacticsLayout) -> re.Pattern[bytes]:
    """A routine's tail flag and four-character code, whichever flag and code it stores.

    The flag is not a constant: user routines store other values in it than default ones do.
    """

    def byte_class(low: int, high: int) -> bytes:
        return b"[" + re.escape(bytes((low,))) + b"-" + re.escape(bytes((high,))) + b"]"

    return re.compile(
        byte_class(*layout.routine_tail_flag_range)
        + byte_class(*layout.routine_code_byte_range)
        + b"{"
        + str(layout.routine_code_bytes).encode("ascii")
        + b"}"
    )


def _read_routine_groups(
    section: bytes, area: int, block_end: int, layout: TacticsLayout
) -> tuple[tuple[str | None, ...], bool]:
    """Read default routines and the stored counts of user-routine groups.

    A complete walk consumes every group, including its trailer byte. Terminators outside
    those groups cannot add routines or make a truncated group pass its check.
    """
    cursor = area + layout.routine_area_header_bytes
    next_record, _is_user = _next_signature(section, cursor, block_end, layout)
    if next_record is not None:
        block_end = next_record
    names: list[str | None] = []

    def read_one() -> bool:
        nonlocal cursor
        stop = min(block_end, cursor + layout.routine_record_max_bytes)
        for match in _routine_tail_pattern(layout).finditer(section, cursor, stop):
            terminator = match.start()
            name = _read_routine_name(section, terminator, layout)
            if name is None or terminator - len(name.encode("utf-8")) - 4 < cursor:
                continue
            end = match.end() + 1
            if end > block_end:
                return False
            names.append(name or None)
            cursor = end
            return True
        return False

    for group_size in layout.routine_group_sizes:
        for _ in range(group_size):
            if not read_one():
                return tuple(names), False
        for _ in range(group_size):
            if cursor + _UINT32.size > block_end:
                return tuple(names), False
            count = _UINT32.unpack_from(section, cursor)[0]
            cursor += _UINT32.size
            if (
                not layout.routine_group_count_range[0]
                <= count
                <= layout.routine_group_count_range[1]
            ):
                return tuple(names), False
            for _ in range(count):
                if not read_one():
                    return tuple(names), False
    return tuple(names), True


def _read_routines(
    section: bytes, search_from: int, block_end: int, layout: TacticsLayout
) -> tuple[tuple[str | None, ...], bool, int]:
    """Locate a complete counted area; a marker alone can occur in tactic setting bits.

    When no candidate completes, retain the first partial walk for its failed check.
    Its position still bounds tactics, so trailing library records cannot fill a missing
    record claimed by a team block.
    """
    first: tuple[tuple[str | None, ...], bool, int] | None = None
    area = section.find(layout.routine_area_marker, search_from, block_end)
    while area >= 0:
        names, complete = _read_routine_groups(section, area, block_end, layout)
        result = names, complete, area
        if complete:
            return result
        if first is None:
            first = result
        area = section.find(layout.routine_area_marker, area + 1, block_end)
    return ((), False, block_end) if first is None else first


def _next_signature(
    section: bytes, search_from: int, block_end: int, layout: TacticsLayout
) -> tuple[int | None, bool]:
    """(offset, whether it is a user record) of the next tactic signature, or (None, False).

    Search for every listed signature and take the earliest match. A record ends where the
    next signature begins.
    """
    found = (
        (section.find(signature, search_from, block_end), is_user)
        for signature, is_user in (
            (layout.user_signature, True),
            (layout.alternate_signature, True),
            (layout.preset_signature, False),
        )
    )
    return min((hit for hit in found if hit[0] >= 0), default=(None, False))


def _known_signatures(layout: TacticsLayout) -> tuple[bytes, ...]:
    """The signatures the layout lists, user first, in the order a tie between them goes."""
    return layout.user_signature, layout.alternate_signature, layout.preset_signature


def _unknown_signatures(
    section: bytes, search_from: int, records_end: int, layout: TacticsLayout
) -> list[bytes]:
    """Places before `records_end` that open like a tactic signature but match no listed one.

    Each is returned as the signature-wide bytes stored there, cut short only by the end of
    the section.
    """
    lead = layout.user_signature[:_SIGNATURE_LEAD_BYTES]
    known = set(_known_signatures(layout))
    width = len(layout.user_signature)
    unknown: list[bytes] = []
    at = section.find(lead, search_from, records_end)
    while at >= 0:
        stored = section[at : at + width]
        if stored not in known:
            unknown.append(stored)
        at = section.find(lead, at + 1, records_end)
    return unknown


def _differing_bytes(stored: bytes, layout: TacticsLayout) -> tuple[tuple[int, int], ...]:
    """(position, stored value) of each byte where `stored` differs from the nearest signature.

    The nearest is the listed signature it differs from in the fewest bytes, user first on a
    tie. Positions count from 0 at the start of the signature; the shared lead never differs.
    """

    def differences(signature: bytes) -> tuple[tuple[int, int], ...]:
        return tuple(
            (position, stored[position])
            for position in range(_SIGNATURE_LEAD_BYTES, min(len(stored), len(signature)))
            if stored[position] != signature[position]
        )

    return min((differences(signature) for signature in _known_signatures(layout)), key=len)


def _user_signature_count(section: bytes, start: int, end: int, layout: TacticsLayout) -> int:
    """User and alternate signatures between `start` and `end`, each counted once."""
    signatures = {layout.user_signature, layout.alternate_signature}
    return sum(section.count(signature, start, end) for signature in signatures)


def _strict_records(
    section: bytes,
    selection: _SelectionPart,
    records_end: int,
    layout: TacticsLayout,
    file_name: str,
) -> tuple[list[RawTactic], int]:
    """A block's records found by the listed signatures, and how many carry the preset one.

    The walk takes the first `tactic_count` listed signatures in front of `records_end` and
    bounds each record by the next listed signature.
    """
    tactics: list[RawTactic] = []
    presets = 0
    search_from = selection.end
    for _ in range(selection.tactic_count):
        signature_at, is_user_record = _next_signature(section, search_from, records_end, layout)
        if signature_at is None:
            break
        search_from = signature_at + len(layout.user_signature)
        if not is_user_record:
            presets += 1
        next_signature_at, _next_is_user = _next_signature(
            section, search_from, records_end, layout
        )
        tactics.append(
            _read_tactic_record(
                section,
                signature_at,
                records_end if next_signature_at is None else next_signature_at,
                layout,
                file_name,
            )
        )
    return tactics, presets


@dataclass(frozen=True, slots=True)
class _LenientRead:
    """What a kept lenient retry read: its records and what it counts about them.

    `presets` and `unlisted` count the records under the preset signature and under unlisted
    ones. `unlisted_units` counts the setting units of the unlisted ones, and
    `unit_separators` holds every (slot block, unit, stored value) their walks reported.
    """

    records: list[RawTactic]
    presets: int
    unlisted: int
    unlisted_units: int
    unit_separators: tuple[tuple[int, int, int], ...]


def _setting_units(record: RawTactic) -> int:
    return sum(
        slot.in_possession_setting_count + slot.out_of_possession_setting_count
        for slot in record.slots
    )


def _lenient_records(
    section: bytes,
    selection: _SelectionPart,
    records_end: int,
    layout: TacticsLayout,
    file_name: str,
) -> _LenientRead | None:
    """A block's records with unlisted signature variants read as records too, or None.

    This runs only on a block whose listed signatures fall short of its count and whose
    routine area walked completely, which bounds the records area. Every place in that area
    that opens with the signatures' shared lead and holds a whole signature is a candidate
    record start, listed or not, and each record is bounded by the next candidate. A record
    under a listed signature is walked exactly as the strict walk walks it. One under an
    unlisted signature is walked the same way except that its setting units may store any
    value in their separator byte, as some variants do; each such unit is reported. The result
    is kept only when every one of these holds:

    - the first candidate sits where the selection part ends, so nothing is skipped;
    - there are exactly as many candidates as the block's count claims, so no candidate is
      left over and no record is missing;
    - at least one candidate carries an unlisted signature, or there is nothing to retry;
    - every record decodes, its 22 slot blocks walk completely inside its own bounds, and its
      out-of-possession index bytes are a permutation of the slot numbers.

    A coincidental lead match inside a record's bytes is itself a candidate. In front of the
    record's last slot block it cuts that record's walk short; after it, in the bytes no walk
    decodes, it adds a candidate the count has no room for unless a real record went
    unfound, and it must then decode as a whole record of its own. Each of these returns None,
    and the block keeps its strict result. A coincidental candidate almost always reads as an
    unlisted signature, so the separator byte is relaxed on exactly the candidates this
    argument is about, and it rests on what still binds: a cut-short record still cannot fit
    its last block inside its shortened bounds, and a stray record still needs a name and a
    style label that decode, then 22 slot blocks each with its tag, its constant and a unit
    count in range, each ending at the next block's tag (or at the start of the layout's
    fixed in-possession gap), every unit with its
    three lead bytes, and index bytes that form a permutation.
    """
    lead = layout.user_signature[:_SIGNATURE_LEAD_BYTES]
    width = len(layout.user_signature)
    known = set(_known_signatures(layout))
    candidates: list[int] = []
    at = section.find(lead, selection.end, records_end)
    while at >= 0:
        if at + width <= records_end:
            candidates.append(at)
        at = section.find(lead, at + 1, records_end)
    if len(candidates) != selection.tactic_count or candidates[:1] != [selection.end]:
        return None
    signatures = [section[start : start + width] for start in candidates]
    unknown = sum(signature not in known for signature in signatures)
    if not unknown:
        return None
    tactics: list[RawTactic] = []
    unlisted_units = 0
    unit_separators: list[tuple[int, int, int]] = []
    for start, end, signature in zip(
        candidates, [*candidates[1:], records_end], signatures, strict=True
    ):
        unlisted = signature not in known
        try:
            record = _read_tactic_record(
                section, start, end, layout, file_name, any_separator=unlisted
            )
        except ReaderCheckError:
            return None
        if not record.walk_complete or not record.oop_index_permutation:
            return None
        if unlisted:
            unlisted_units += _setting_units(record)
            unit_separators.extend(record.unit_separators)
        tactics.append(record)
    presets = signatures.count(layout.preset_signature)
    return _LenientRead(tactics, presets, unknown, unlisted_units, tuple(unit_separators))


def _first_manager_group_end(
    section: bytes,
    layout: TacticsLayout,
    starts: Sequence[int],
    first_selector: int,
    first_count: int,
    human_count: int,
    is_human_selector: Callable[[int], bool],
) -> int | None:
    """Accept separate block counts only when every group has a distinct human owner."""
    if (
        not 0 < first_count < len(starts)
        or first_selector in (0, MISSING_REFERENCE)
        or not is_human_selector(first_selector)
    ):
        return None
    seen = {first_selector}
    group_end = first_count
    for _ in range(1, human_count):
        if group_end >= len(starts):
            return None
        origin = starts[group_end] - layout.first_block_offset
        marker_at = origin + layout.header_marker_offset
        if origin < 0 or section[marker_at] != layout.header_marker:
            return None
        selector = _UINT32.unpack_from(section, origin + layout.selector_offset)[0]
        count = _UINT32.unpack_from(section, origin + layout.block_count_offset)[0]
        if (
            not count
            or selector in (0, MISSING_REFERENCE)
            or selector in seen
            or not is_human_selector(selector)
        ):
            return None
        seen.add(selector)
        group_end += count
    if group_end == len(starts):
        return starts[first_count] - layout.first_block_offset + layout.header_marker_offset
    return None


def walk_tactic_blocks(
    section: bytes,
    club_team_ids: Sequence[int],
    layout: TacticsLayout,
    file_name: str,
    *,
    human_count: int = 1,
    is_human_selector: Callable[[int], bool] | None = None,
) -> tuple[tuple[RawTacticBlock, ...], TacticWalkCounts]:
    """Every team block of the managed club, in ascending team id, and what the walk counted.

    Each block is read as far as the structures this reader ships: its selectors, the tactic
    records its own count claims, and its set-piece routine slots. Records are located by
    signature and bounded by the next signature, so a record whose slot walk breaks does not
    move the next one. A block whose listed signatures fall short of its count gets one lenient
    retry, which `_lenient_records` describes; a block they already satisfy is never retried.
    When all human manager groups validate, only the first group's blocks are compared
    with the first header or considered for export.

    Raises:
        ReaderCheckError: The section is too short to hold its header, a constant a block is
            built around is not where the layout says it is, a count inside a block runs past
            the end of the section, or a name does not decode.
        UnsupportedGameError: The layout supports only empty tactic records or routine names
            and a block contains a populated or inconsistent variant.
    """
    selector, header_blocks = read_tactics_header(section, layout, file_name)
    stored_starts = _stored_block_starts(section, layout, file_name)
    if human_count > 1 and is_human_selector is not None:
        first_group_end = _first_manager_group_end(
            section, layout, stored_starts, selector, header_blocks, human_count, is_human_selector
        )
        if first_group_end is not None:
            section = section[:first_group_end]
            stored_starts = stored_starts[:header_blocks]
    starts = _block_starts(section, club_team_ids, layout)
    ordered_starts = sorted(starts.items(), key=lambda pair: pair[1])
    blocks: list[RawTacticBlock] = []
    routine_blocks_complete = 0
    tactic_blocks = 0
    tactic_blocks_count_matching = 0
    preset_tactics = 0
    empty_tactic_blocks = 0
    flagged_tactic_counts = 0
    missing_tactics = 0
    unknown_signature_records = 0
    unknown_signature_records_read = 0
    unknown_signature_bytes: dict[tuple[int, int], int] = {}
    unlisted_record_units = 0
    unit_separators: dict[tuple[int, int, int], int] = {}
    signatures_after_routines = 0
    for team_id, block_start in ordered_starts:
        # A block ends where the next stored block begins, whichever team that block is for:
        # the manager's national teams have blocks too, and the club index lists none of them.
        block_end = next((start for start in stored_starts if start > block_start), len(section))
        selection = _read_selection_part(section, block_start, block_end, layout, file_name)
        routine_names, routines_complete, records_end = _read_routines(
            section, selection.end, block_end, layout
        )
        tactics, block_presets = _strict_records(section, selection, records_end, layout, file_name)
        if len(tactics) < selection.tactic_count and routines_complete:
            lenient = _lenient_records(section, selection, records_end, layout, file_name)
            if lenient is not None:
                tactics, block_presets = lenient.records, lenient.presets
                unknown_signature_records_read += lenient.unlisted
                unlisted_record_units += lenient.unlisted_units
                for found in lenient.unit_separators:
                    unit_separators[found] = unit_separators.get(found, 0) + 1
        records_found = len(tactics)
        preset_tactics += block_presets
        if selection.tactic_count:
            tactic_blocks += 1
            if records_found == selection.tactic_count:
                tactic_blocks_count_matching += 1
        else:
            empty_tactic_blocks += 1
            flagged_tactic_counts += selection.count_flagged
        missing_tactics += selection.tactic_count - records_found
        for unknown_signature in _unknown_signatures(section, selection.end, records_end, layout):
            unknown_signature_records += 1
            for position_and_value in _differing_bytes(unknown_signature, layout):
                unknown_signature_bytes[position_and_value] = (
                    unknown_signature_bytes.get(position_and_value, 0) + 1
                )
        # The last block has no next block to end it, and other records follow its routines.
        if block_end < len(section):
            signatures_after_routines += _user_signature_count(
                section, records_end, block_end, layout
            )
        # Routine groups have their own counts and boundary; an incomplete tactic walk must
        # not move their start past the area into trailing preset records.
        if routines_complete:
            routine_blocks_complete += 1
        blocks.append(
            RawTacticBlock(
                team_id, tuple(tactics), routine_names, selection.selectors, selection.slots
            )
        )
    stored_block_count = (
        len(stored_starts) if stored_starts[:1] == [layout.first_block_offset] else 0
    )
    club_team_id_set = frozenset(club_team_ids)
    stored_club_blocks = (
        sum(_UINT32.unpack_from(section, start)[0] in club_team_id_set for start in stored_starts)
        if stored_block_count
        else 0
    )
    counts = TacticWalkCounts(
        len(club_team_ids),
        header_blocks,
        # Counted only when the first block sits where the header ends, so a scan that has
        # drifted off the real blocks cannot agree with the header by accident.
        stored_block_count,
        stored_club_blocks,
        len(blocks),
        tactic_blocks,
        tactic_blocks_count_matching,
        preset_tactics,
        routine_blocks_complete,
        empty_tactic_blocks,
        flagged_tactic_counts,
        missing_tactics,
        unknown_signature_records,
        signatures_after_routines,
        unknown_signature_records_read,
        tuple(
            (position, value, count)
            for (position, value), count in sorted(unknown_signature_bytes.items())
        ),
        unlisted_record_units,
        tuple((*found, count) for found, count in sorted(unit_separators.items())),
    )
    return tuple(blocks), counts


def _team_fields(team_id: int, club_index: ClubIndex) -> tuple[int | None, str | None, int | None]:
    """(club uid, club name, team slot) of a team, empty where no club lists it.

    A team another club fields for the club that controls it belongs to the controlling club,
    the same rule players follow, so the affiliate map is tried before the club's own teams.
    """
    found = club_index.affiliate_team_to_club.get(team_id) or club_index.team_to_club.get(team_id)
    if found is None:
        return None, None, None
    club_uid, team_slot = found
    club = club_index.club_by_uid.get(club_uid)
    return club_uid, None if club is None else club.name, team_slot


def _tactic_unknown(raw_tactic: RawTactic) -> Mapping[str, int]:
    unknown = {
        f"team_instruction_{position:02d}": value
        for position, value in enumerate(raw_tactic.team_instructions)
    }
    unknown["style_code"] = raw_tactic.style_code
    return FrozenMapping(unknown)


def _club_uid_by_player_uid(players: Iterable[Player]) -> dict[int, int | None]:
    return {player.uid: player.club_uid for player in players}


def build_tactic_tables(
    blocks: Sequence[RawTacticBlock],
    club_index: ClubIndex,
    player_records: PlayerRecords,
    players: Table[Player],
    managed_club_uid: int,
    header_selector: int,
    human_selector: int | None,
    counts: TacticWalkCounts,
) -> tuple[tuple[Tactic, ...], tuple[SetPieceRoutine, ...], TacticStats]:
    """Both tables and the counts the checks judge, from the blocks the walk read.

    A block's tactics keep their stored order and `index` counts all records of that block
    alone. Library records following its routine area are outside that list. Every
    routine slot of every block becomes a row, named or not.
    """
    club_uid_by_player_uid = _club_uid_by_player_uid(players)
    tactics: list[Tactic] = []
    routines: list[SetPieceRoutine] = []
    selectors = 0
    selectors_resolved = 0
    selectors_at_club = 0
    slot_walks_complete = 0
    index_permutations = 0
    named_routines = 0
    for raw_block in blocks:
        club_uid, club_name, team_slot = _team_fields(raw_block.team_id, club_index)
        for index, raw_tactic in enumerate(raw_block.tactics):
            if raw_tactic.walk_complete:
                slot_walks_complete += 1
            if raw_tactic.oop_index_permutation:
                index_permutations += 1
            tactics.append(
                Tactic(
                    club_uid,
                    club_name,
                    raw_block.team_id,
                    team_slot,
                    index,
                    raw_tactic.name,
                    raw_tactic.style_name,
                    CodedValue.from_raw(Mentality, raw_tactic.mentality_raw),
                    raw_tactic.slots,
                    _tactic_unknown(raw_tactic),
                )
            )
        for slot, name in enumerate(raw_block.routine_names):
            if name is not None:
                named_routines += 1
            routines.append(
                SetPieceRoutine(club_uid, club_name, raw_block.team_id, team_slot, slot, name)
            )
        for selector in raw_block.selectors:
            selectors += 1
            position = player_records.position_by_pindex.get(selector - 1)
            if position is None:
                continue
            selectors_resolved += 1
            if club_uid_by_player_uid.get(player_records.uids[position]) == managed_club_uid:
                selectors_at_club += 1
    stats = TacticStats(
        managed_club_exists=True,
        club_team_count=counts.club_team_count,
        header_blocks=counts.header_blocks,
        stored_blocks=counts.stored_blocks,
        stored_club_blocks=counts.stored_club_blocks,
        blocks_found=counts.blocks_found,
        selector_matches=human_selector is not None and header_selector == human_selector,
        selection_selectors=selectors,
        selection_selectors_resolved=selectors_resolved,
        selection_selectors_at_club=selectors_at_club,
        tactic_blocks=counts.tactic_blocks,
        tactic_blocks_count_matching=counts.tactic_blocks_count_matching,
        stored_tactics=len(tactics),
        preset_tactics=counts.preset_tactics,
        empty_tactic_blocks=counts.empty_tactic_blocks,
        flagged_tactic_counts=counts.flagged_tactic_counts,
        missing_tactics=counts.missing_tactics,
        unknown_signature_records=counts.unknown_signature_records,
        signatures_after_routines=counts.signatures_after_routines,
        unknown_signature_records_read=counts.unknown_signature_records_read,
        unknown_signature_bytes=counts.unknown_signature_bytes,
        unlisted_record_units=counts.unlisted_record_units,
        unit_separators=counts.unit_separators,
        slot_walks_complete=slot_walks_complete,
        oop_index_permutations=index_permutations,
        routine_blocks=len(blocks),
        routine_blocks_complete=counts.routine_blocks_complete,
        routines=len(routines),
        named_routines=named_routines,
    )
    return tuple(tactics), tuple(routines), stats


def build_selection_table(
    blocks: Sequence[RawTacticBlock],
    club_index: ClubIndex,
    player_records: PlayerRecords,
    players: Table[Player],
    managed_club_uid: int,
    starter_count: int,
) -> tuple[tuple[Selection, ...], SelectionStats]:
    """One row per stored pick of every block, and the counts the selection checks judge.

    The first `starter_count` places of a block are its starters, one per tactic slot, and the
    rest its substitutes. An empty place has no row. A pick no player record names keeps its
    row with the player fields empty, and is counted.
    """
    position_by_pindex = player_records.position_by_pindex
    player_uids = player_records.uids
    rows: list[Selection] = []
    picks = 0
    picks_resolved = 0
    picks_at_club = 0
    for raw_block in blocks:
        club_uid, club_name, team_slot = _team_fields(raw_block.team_id, club_index)
        for place, selector in enumerate(raw_block.selection_slots):
            if selector == MISSING_REFERENCE:
                continue
            picks += 1
            substitute = place >= starter_count
            player_uid: int | None = None
            player_name: str | None = None
            record_position = position_by_pindex.get(selector - 1)
            if record_position is not None:
                picks_resolved += 1
                player_uid = player_uids[record_position]
                player = players.get_by_uid(player_uid)
                if player is not None:
                    player_name = player.name
                    if player.club_uid == managed_club_uid:
                        picks_at_club += 1
            rows.append(
                Selection(
                    club_uid,
                    club_name,
                    raw_block.team_id,
                    team_slot,
                    substitute,
                    place - starter_count if substitute else place,
                    player_uid,
                    player_name,
                )
            )
    stats = SelectionStats(
        managed_club_exists=True,
        picks=picks,
        picks_resolved=picks_resolved,
        picks_at_club=picks_at_club,
    )
    return tuple(rows), stats
