"""The people a club employs who are not players: the club lists, their contracts and objects.

A club record names some of its staff in three lists that follow its affiliated-team ids, but a
fifth of the people a save employs are in no list at all, the human manager among them. So this
reader works from two ends. It walks every club record's lists, and it makes one filtered pass
over `game_db` for contract records whose selector is a person rather than a player; a record
belongs to the person whose header sits in front of it, which is how a person with no listing is
found. The two populations are merged on (club, person), with a person an affiliate side lists
and its parent pays belonging to the parent, the same rule a player on a B team follows.

A person's object holds his abilities, a role-like byte, the preferences a staff profile shows
and his name block; where the object's ability block does not read, nothing from it is shipped.
The human manager's object is laid out differently and is megabytes long, so he is located from
the `humans` section and read on his own.
"""

from __future__ import annotations

import functools
import re
import struct
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Final, cast

from fmsave._errors import CorruptSaveError
from fmsave._frozen import FrozenMapping
from fmsave._layouts import (
    ContractLayout,
    HumansLayout,
    PersonBlockLayout,
    StaffLayout,
    TeamListLayout,
    find_layout,
)
from fmsave._reader_stats import StaffStats
from fmsave.models.common import CodedValue
from fmsave.models.players import Ability
from fmsave.models.staff import (
    Staff,
    StaffAppointment,
    StaffAttributes,
    StaffCandidate,
    StaffEmployment,
    StaffJob,
    StaffJobRatings,
    StaffList,
    StaffPreferences,
    StaffScoutingKnowledge,
)
from fmsave.readers._common import GAME_DB_SECTION, HUMANS_SECTION, build_gap_padded_struct
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.contracts import (
    CHAIN_RECORD_CLUB_UID,
    CHAIN_RECORD_CONTRACT_TYPE,
    CHAIN_RECORD_END,
    CHAIN_RECORD_HAS_TERMS,
    CHAIN_RECORD_SQUAD_STATUS,
    CHAIN_RECORD_START,
    CHAIN_RECORD_TEAM_ID,
    CHAIN_RECORD_UNKNOWN,
    CHAIN_RECORD_WAGE,
    ChainRecordTuple,
    ContractDecoder,
    build_contract_decoder,
)
from fmsave.readers.managed import first_human
from fmsave.readers.names import NamePools
from fmsave.readers.persons import PersonBlockDecoder, PersonTuple, build_person_block_decoder
from fmsave.readers.player_scan import ClosingPersonHeader, PlayerRecords, closing_person_header

_UINT32 = struct.Struct("<I")
_SELECTOR_TEAM = struct.Struct("<II")
_UINT16 = struct.Struct("<H")
_INT16 = struct.Struct("<h")
_MISSING_UID = 0xFFFFFFFF
# A list value and a chain selector are a person id plus one.
_ID_OFFSET = 1
# The tail fields a staff contract keeps that no displayed label has named, under the keys they
# ship as. The first comes from the tuple position a player's squad status is read from and is
# never a `SquadStatus`; the other three come from the tail's own unknown map.
_CONTRACT_STATUS_KEY = "contract_e36"
_CONTRACT_TAIL_KEYS: Final = (
    ("contract_e37", "e37"),
    ("contract_e38", "e38"),
    ("contract_e39", "e39"),
)
_CONTRACT_TYPE_KEY = "contract_type"
_ENTRY_COUNT_KEY = "entry_count"
_ROLE_KEY = "r4"
# Where each field sits in what `PersonBlockDecoder.decode` returns.
_PERSON_NAME = 0
_PERSON_FIRST_NAME = 1
_PERSON_LAST_NAME = 2
_PERSON_COMMON_NAME = 3
_PERSON_FULL_NAME = 4
_PERSON_LEGAL_NAME = 5
_PERSON_BIRTH_DATE = 6
_PERSON_AGE = 7
_PERSON_NATION_ID = 8
_PERSON_PERSONALITY = 13
# The earliest date a record with no readable start is ordered by, so a person's records still
# sort even when one of them stores a start nothing can read.
_UNDATED_START = date(1, 1, 1)


class _Ambiguous:
    """More than one header in a person's window passes the header test, so none is his."""

    __slots__ = ()


_AMBIGUOUS: Final = _Ambiguous()


@dataclass(frozen=True, slots=True)
class StaffLayouts:
    """The layouts the staff reader uses."""

    staff: StaffLayout
    contracts: ContractLayout
    person_blocks: PersonBlockLayout
    team_lists: TeamListLayout
    humans: HumansLayout


def find_staff_layouts(section_schemas: Mapping[str, int], build: str) -> StaffLayouts:
    """Look up every layout the staff reader needs, falling back to the build."""
    game_db_schema = section_schemas.get(GAME_DB_SECTION)
    match = find_layout(StaffLayout, GAME_DB_SECTION, game_db_schema, build)
    staff = match.layout
    if match.source_schema != game_db_schema:
        staff = replace(
            staff,
            candidate_block_trailer_gap=0,
            candidate_former_club_trailer=False,
            scouting_knowledge_offset_from_ability=None,
        )
    return StaffLayouts(
        staff=staff,
        contracts=find_layout(ContractLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        person_blocks=find_layout(PersonBlockLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        team_lists=find_layout(TeamListLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        humans=find_layout(
            HumansLayout, HUMANS_SECTION, section_schemas.get(HUMANS_SECTION), build
        ).layout,
    )


@dataclass(frozen=True, slots=True)
class _HeaderReader:
    """One struct spanning a person header's doubled uid and its object-kind byte."""

    struct_object: struct.Struct
    start_offset: int
    extent: int
    uid_index: int
    uid_copy_index: int
    kind_index: int


@functools.cache
def _header_reader(layout: StaffLayout) -> _HeaderReader:
    """The layout's header struct, built on first use for each layout.

    Raises:
        ValueError: Two header fields overlap, or one starts before the person id.
    """
    header_struct, start_offset, index_by_name = build_gap_padded_struct(
        [
            (layout.uid_offset, "I", "uid"),
            (layout.uid_copy_offset, "I", "uid_copy"),
            (layout.kind_offset, "B", "kind"),
        ]
    )
    return _HeaderReader(
        struct_object=header_struct,
        start_offset=start_offset,
        extent=start_offset + header_struct.size,
        uid_index=index_by_name["uid"],
        uid_copy_index=index_by_name["uid_copy"],
        kind_index=index_by_name["kind"],
    )


def _header_values(
    game_db: bytes, header: int, reader: _HeaderReader, layout: StaffLayout | None = None
) -> tuple[int, int] | None:
    """(uid, object kind) of a sound header at `header`, or None when it is not one.

    Ordinary headers repeat the uid; both identity words must be nonzero and not the
    missing-reference word. Allocated staff headers with different identity words
    also need their object kind and complete ability/preference block to match.
    Ten person ids per save have several offsets that pass that
    much, which is why every caller also weighs the object kind.
    """
    if header < 0 or header + reader.extent > len(game_db):
        return None
    values = reader.struct_object.unpack_from(game_db, header + reader.start_offset)
    uid: int = values[reader.uid_index]
    other = values[reader.uid_copy_index]
    kind = values[reader.kind_index]
    if uid in (0, _MISSING_UID) or other in (0, _MISSING_UID):
        return None
    if uid != other:
        if layout is None or uid < layout.allocated_uid_minimum or kind != layout.staff_kind:
            return None
        # The code set is the codes observed, not a closed set (`staff_codes_in_set` is a
        # share for that reason), so a code outside it cannot rule out a header (Refs #20).
        block, slots_ok, _codes_ok, further_ok = _read_ability_block(game_db, header, layout)
        if block is None or not (slots_ok and further_ok):
            return None
    return uid, kind


def locate_contracted_header(
    game_db: bytes, person_id: int, tag_offset: int, layout: StaffLayout
) -> int | None:
    """The offset of a person's own header behind one of his contract records, or None.

    The record lies inside his object, so his header is the nearest sound one with his id in
    front of the tag. The furthest a record measured sits from its header is 8,161 bytes, well
    inside `contract_header_search_bytes`; searching a window wide enough to hold any person
    instead costs about 25 seconds a save.
    """
    return _contract_header_with_kind(game_db, person_id, tag_offset, layout, (layout.staff_kind,))


def _contract_header_with_kind(
    game_db: bytes, person_id: int, tag_offset: int, layout: StaffLayout, kinds: tuple[int, ...]
) -> int | None:
    reader = _header_reader(layout)
    needle = _UINT32.pack(person_id)
    search_start = max(tag_offset - layout.contract_header_search_bytes, 0)
    rfind = game_db.rfind
    hit = rfind(needle, search_start, tag_offset)
    while hit >= 0:
        values = _header_values(game_db, hit, reader, layout)
        if values is not None and values[1] in kinds:
            return hit
        # The end is exclusive, so this still reaches a hit that overlaps the one just tried.
        hit = rfind(needle, search_start, hit + _UINT32.size - 1)
    return None


def _bracket_window(
    game_db: bytes, person_id: int, player_records: PlayerRecords
) -> tuple[int, int]:
    """[start, end) between the player records whose pindexes bracket `person_id`.

    Person ids rise with offset, and the player scan's pindexes are strictly ascending in
    record order, so the two players either side of an id bound where his object can be. The
    window ends at the next player's own header, and at the end of the section when no player
    follows him.
    """
    record_offsets = player_records.record_offsets
    position = bisect_left(player_records.pindexes, person_id)
    window_start = 0 if position == 0 else record_offsets[position - 1]
    if position < len(record_offsets):
        window_end = record_offsets[position] + player_records.layout.pindex_offset
    else:
        window_end = len(game_db)
    return window_start, max(window_end, window_start)


def locate_listed_header(
    game_db: bytes, person_id: int, player_records: PlayerRecords, layout: StaffLayout
) -> int | None | _Ambiguous:
    """The header of a person no contract record points at, `_AMBIGUOUS`, or None.

    A person with no contract has no record to search back from, so his object is looked for
    between the player records that bracket his id. Where more than one offset in that window
    is a sound staff header with his id, none of them can be shown to be his and he is left
    out; the ten ids a save has that of are told apart by the object kind, so this is rare.
    """
    reader = _header_reader(layout)
    staff_kind = layout.staff_kind
    window_start, window_end = _bracket_window(game_db, person_id, player_records)
    needle = _UINT32.pack(person_id)
    find = game_db.find
    located: int | None = None
    hit = find(needle, window_start, window_end)
    while hit >= 0:
        values = _header_values(game_db, hit, reader, layout)
        if values is not None and values[1] == staff_kind:
            if located is not None:
                return _AMBIGUOUS
            located = hit
        hit = find(needle, hit + 1, window_end)
    return located


def resolve_staff_uids(
    game_db: bytes,
    selectors: set[int],
    player_records: PlayerRecords,
    layout: StaffLayout,
) -> dict[int, int]:
    """Join person selectors to staff UIDs through unambiguous staff headers."""
    reader = _header_reader(layout)
    uids: dict[int, int] = {}
    for selector in selectors:
        person_id = selector - _ID_OFFSET
        if (
            person_id in player_records.position_by_pindex
            or person_id in player_records.ambiguous_pindexes
        ):
            continue
        header = locate_listed_header(game_db, person_id, player_records, layout)
        if isinstance(header, int) and (values := _header_values(game_db, header, reader, layout)):
            uids[selector] = values[0]
    return uids


def locate_human_header(
    game_db: bytes, selector: int, layout: StaffLayout, *, require_unique: bool = False
) -> int | None:
    """The human manager's own header, or None when the section holds no such object.

    His object carries its own kind byte and is megabytes long, so it is found by his id rather
    than by any window: the first sound header of that kind carrying it is his. When require_unique is
    set, more than one such header gives None.
    """
    reader = _header_reader(layout)
    human_kind = layout.human_kind
    needle = _UINT32.pack(selector - _ID_OFFSET)
    find = game_db.find
    hit = find(needle)
    found: int | None = None
    while hit >= 0:
        values = _header_values(game_db, hit, reader)
        if values is not None and values[1] == human_kind:
            if not require_unique:
                return hit
            if found is not None:
                return None
            found = hit
        hit = find(needle, hit + 1)
    return found


@dataclass(frozen=True, slots=True)
class _ListCounts:
    """What one pass over the club records' staff lists counted."""

    clubs_checked: int
    clubs_lists_fit: int
    list_values: int
    player_values_in_lists: int
    unset_list_values: int


type _ListedPairs = dict[tuple[int, int], tuple[int, ...]]
type _ListsByClub = dict[int, tuple[tuple[int, ...], ...]]


def read_staff_lists(
    game_db: bytes,
    club_index: ClubIndex,
    player_records: PlayerRecords,
    layout: StaffLayout,
) -> tuple[_ListedPairs, _ListsByClub, _ListCounts]:
    """Every club's staff lists: the (club, person) pairs with their list numbers, the lists
    themselves per club, and what the pass counted.

    A club record holds its affiliated-team ids and then exactly `layout.list_count` lists;
    whatever follows them is other data and is never read as one more. A club's lists are taken
    only when all of them end inside the record and every value lies inside
    `layout.list_value_range` or is zero, which names no person and is counted separately.
    Values that turn out to be player pindexes are dropped and counted, and a person two
    lists of one club both
    name keeps both list numbers.

    Raises:
        ValueError: The layout's list count width is neither one nor two bytes.
    """
    count_bytes = layout.list_count_bytes
    if count_bytes not in (1, 2):
        raise ValueError("staff list_count_bytes must be 1 or 2")
    pindex_positions = player_records.position_by_pindex
    ambiguous_pindexes = player_records.ambiguous_pindexes
    lowest_value, highest_value = layout.list_value_range
    list_count = layout.list_count
    section_end = len(game_db)
    listed_pairs: dict[tuple[int, int], tuple[int, ...]] = {}
    lists_by_club: dict[int, tuple[tuple[int, ...], ...]] = {}
    clubs_checked = 0
    clubs_lists_fit = 0
    list_values = 0
    player_values_in_lists = 0
    unset_list_values = 0
    for span in club_index.record_spans:
        team_list_end = span.team_list_end
        if team_list_end is None:
            continue
        clubs_checked += 1
        record_end = min(span.record_end, section_end)
        if team_list_end >= record_end:
            continue
        cursor = team_list_end + 1 + _UINT32.size * game_db[team_list_end]
        stored_lists: list[tuple[int, ...]] = []
        for _list_number in range(list_count):
            if cursor + count_bytes > record_end:
                break
            value_count = (
                game_db[cursor] if count_bytes == 1 else _UINT16.unpack_from(game_db, cursor)[0]
            )
            cursor += count_bytes
            values_end = cursor + _UINT32.size * value_count
            if values_end > record_end:
                break
            stored_lists.append(
                tuple(
                    _UINT32.unpack_from(game_db, value_offset)[0]
                    for value_offset in range(cursor, values_end, _UINT32.size)
                )
            )
            cursor = values_end
        if len(stored_lists) != list_count or any(
            value != 0 and not lowest_value <= value <= highest_value
            for stored_list in stored_lists
            for value in stored_list
        ):
            continue
        clubs_lists_fit += 1
        club_uid = span.club_uid
        person_lists: list[tuple[int, ...]] = []
        list_numbers_here: dict[int, list[int]] = {}
        for list_number, stored_list in enumerate(stored_lists):
            list_values += len(stored_list)
            person_ids: list[int] = []
            for value in stored_list:
                # Selectors hold a person index plus one; zero names no person.
                if value == 0:
                    unset_list_values += 1
                    continue
                person_id = value - _ID_OFFSET
                if person_id in pindex_positions or person_id in ambiguous_pindexes:
                    player_values_in_lists += 1
                    continue
                person_ids.append(person_id)
                list_numbers_here.setdefault(person_id, []).append(list_number)
            person_lists.append(tuple(person_ids))
        lists_by_club[club_uid] = tuple(person_lists)
        for person_id, list_numbers in list_numbers_here.items():
            listed_pairs[(club_uid, person_id)] = tuple(list_numbers)
    return (
        listed_pairs,
        lists_by_club,
        _ListCounts(
            clubs_checked=clubs_checked,
            clubs_lists_fit=clubs_lists_fit,
            list_values=list_values,
            player_values_in_lists=player_values_in_lists,
            unset_list_values=unset_list_values,
        ),
    )


def _byte_class(highest: int) -> bytes:
    return b"[\\x00-" + f"\\x{highest:02x}".encode("ascii") + b"]"


@functools.cache
def _discovery_pattern(
    staff_layout: StaffLayout, contract_layout: ContractLayout, team_lists: TeamListLayout
) -> re.Pattern[bytes]:
    """The filtered pass's pattern: the chain tag, then a selector and a team id in range.

    A person id is far below the third byte of its word and a team id below the third byte of
    its own, so four of the eight bytes after the tag are bounded, which is what makes one pass
    over the section cheap enough to make at all. The bounds come from the layouts, so a wider
    id space means a wider class rather than a missed record.

    Raises:
        ValueError: The selector or team bound does not fit in three bytes, so the byte class
            its top byte needs cannot be built.
    """
    selector_offset = contract_layout.selector_offset
    team_offset = contract_layout.team_id_offset
    if team_offset != selector_offset + _UINT32.size:
        raise ValueError(
            f"the team id must follow the selector: team_id_offset ({team_offset}) must be "
            f"selector_offset ({selector_offset}) plus {_UINT32.size}"
        )
    tag = contract_layout.tag
    lead_bytes = selector_offset - len(tag)
    if lead_bytes < 0:
        raise ValueError(
            f"selector_offset ({selector_offset}) must leave room for the tag ({len(tag)} bytes)"
        )
    pattern = re.escape(tag) + b"." * lead_bytes + _selector_team_pattern(staff_layout, team_lists)
    return re.compile(pattern, re.DOTALL)


def _selector_team_pattern(staff_layout: StaffLayout, team_lists: TeamListLayout) -> bytes:
    """A selector and then a team id, each with the top byte of its word bounded.

    Raises:
        ValueError: The selector or team bound does not fit in three bytes.
    """
    selector_maximum = staff_layout.discovery_selector_maximum
    team_maximum = team_lists.team_id_range[1]
    bounds = (
        (selector_maximum, "discovery_selector_maximum"),
        (team_maximum, "the top of team_id_range"),
    )
    for bound, bound_name in bounds:
        if not 0 <= bound >> 16 <= 0xFF:
            raise ValueError(f"{bound_name} ({bound}) must fit in three bytes")
    return (
        b".."
        + _byte_class(selector_maximum >> 16)
        + b"\\x00"
        + b".."
        + _byte_class(team_maximum >> 16)
        + b"\\x00"
    )


@dataclass(frozen=True, slots=True)
class _Discovery:
    """What the filtered pass over `game_db` found, and what it counted.

    `records_by_person` holds each person's own contract records as (tag offset, record), in
    file order, and `header_by_person` the header the search behind each person's first record
    found. The headers come out of the same search the counts do, so they are returned with
    them rather than searched for a second time.
    """

    records_by_person: dict[int, list[tuple[int, ChainRecordTuple]]]
    header_by_person: dict[int, int]
    hits: int
    untailed_hits: int
    club_record_hits: int
    unowned_tailed_hits: int
    owned_records: int
    non_staff_tailed_hits: int
    offer_records: int


def discover_contracts(
    game_db: bytes,
    player_records: PlayerRecords,
    human_selector: int | None,
    decoder: ContractDecoder,
    layouts: StaffLayouts,
    club_index: ClubIndex,
    *,
    human_count: int = 1,
) -> _Discovery:
    """Every contract record a person who is not a player owns, from one filtered pass.

    A record belongs to a person only when its tail parses and his own header sits in front of
    it. A hit with no tail is what a selector's four bytes look like where they are not a
    record at all, and no person owns one; a tailed hit whose header search fails belongs to
    somebody whose object is not a staff object, and is counted so that the checks can see it.
    Candidates inside closed club records are counted separately, since those bytes cannot
    be a standalone person object. Records whose selector is a player's or the human manager's
    are left to their own readers, and on a layout that marks offers, an offer is counted and
    owned by nobody.
    """
    pattern = _discovery_pattern(layouts.staff, layouts.contracts, layouts.team_lists)
    selector_offset = layouts.contracts.selector_offset
    staff_layout = layouts.staff
    tag = layouts.contracts.tag
    offer_marker_offset = staff_layout.offer_marker_offset
    offer_records = 0
    pindex_positions = player_records.position_by_pindex
    ambiguous_pindexes = player_records.ambiguous_pindexes
    unpack_selector = _UINT32.unpack_from
    decode_chain_record = decoder.decode_chain_record
    records_by_person: dict[int, list[tuple[int, ChainRecordTuple]]] = {}
    header_by_person: dict[int, int] = {}
    hits = 0
    untailed_hits = 0
    club_record_hits = 0
    unowned_tailed_hits = 0
    owned_records = 0
    non_staff_tailed_hits = 0
    # A next accepted club header closes each of these spans. The final span ends at a
    # scan margin rather than a known closing header, so it must remain searchable.
    closed_clubs = club_index.record_spans[:-1]
    club_position = 0
    for match in pattern.finditer(game_db):
        tag_offset = match.start()
        hits += 1
        while (
            club_position < len(closed_clubs)
            and closed_clubs[club_position].record_end <= tag_offset
        ):
            club_position += 1
        if (
            club_position < len(closed_clubs)
            and closed_clubs[club_position].record_start <= tag_offset
        ):
            club_record_hits += 1
            continue
        selector: int = unpack_selector(game_db, tag_offset + selector_offset)[0]
        if selector == 0 or selector == human_selector:
            continue
        person_id = selector - _ID_OFFSET
        if person_id in pindex_positions or person_id in ambiguous_pindexes:
            continue
        record = decode_chain_record(game_db, tag_offset)
        if not record[CHAIN_RECORD_HAS_TERMS]:
            untailed_hits += 1
            continue
        if offer_marker_offset is not None and game_db.startswith(
            tag, tag_offset + selector_offset + offer_marker_offset
        ):
            offer_records += 1
            continue
        own_records = records_by_person.get(person_id)
        if own_records is None:
            header = locate_contracted_header(game_db, person_id, tag_offset, staff_layout)
            if header is None:
                if (
                    staff_layout.non_staff_contract_kinds
                    and _contract_header_with_kind(
                        game_db,
                        person_id,
                        tag_offset,
                        staff_layout,
                        staff_layout.non_staff_contract_kinds,
                    )
                    is not None
                ):
                    non_staff_tailed_hits += 1
                    continue
                if human_count > 1 and staff_layout.multiplayer_contracts_supported:
                    manager_header = locate_human_header(
                        game_db, selector, staff_layout, require_unique=True
                    )
                    if manager_header is not None:
                        start, end = _bracket_window(game_db, person_id, player_records)
                        if start <= manager_header < tag_offset < end:
                            non_staff_tailed_hits += 1
                            continue
                unowned_tailed_hits += 1
                continue
            header_by_person[person_id] = header
            own_records = records_by_person[person_id] = []
        own_records.append((tag_offset, record))
        owned_records += 1
    return _Discovery(
        records_by_person=records_by_person,
        header_by_person=header_by_person,
        hits=hits,
        untailed_hits=untailed_hits,
        club_record_hits=club_record_hits,
        unowned_tailed_hits=unowned_tailed_hits,
        owned_records=owned_records,
        non_staff_tailed_hits=non_staff_tailed_hits,
        offer_records=offer_records,
    )


@functools.cache
def _no_contract_pattern(
    staff_layout: StaffLayout, contracts: ContractLayout, team_lists: TeamListLayout
) -> re.Pattern[bytes]:
    """The pattern of a no-contract role record: the tag, the lead, a selector and a team id.

    The selector and team id are bounded exactly as `_discovery_pattern` bounds a contract's.

    Raises:
        ValueError: The layout reads no such record, or its lead does not fit between the
            tag and the selector.
    """
    selector_offset = staff_layout.no_contract_selector_offset
    if selector_offset is None:
        raise ValueError("this staff layout reads no role records without a contract")
    tag = contracts.tag
    lead = staff_layout.no_contract_lead
    gap = selector_offset - len(tag) - len(lead)
    if gap < 0:
        raise ValueError(
            f"no_contract_selector_offset ({selector_offset}) must leave room for the tag "
            f"({len(tag)} bytes) and the lead ({len(lead)} bytes)"
        )
    return re.compile(
        re.escape(tag)
        + b"." * gap
        + re.escape(lead)
        + _selector_team_pattern(staff_layout, team_lists),
        re.DOTALL,
    )


@dataclass(frozen=True, slots=True)
class _NoContractRoles:
    """What the pass for roles held with no contract found.

    `roles` maps each (club, person) pair to the record's tag offset, team id and job code,
    and `header_by_person` each such person's header.
    """

    roles: dict[tuple[int, int], tuple[int, int, int | None]]
    header_by_person: dict[int, int]


def discover_no_contract_roles(
    game_db: bytes,
    player_records: PlayerRecords,
    human_selector: int | None,
    club_by_team_id: Mapping[int, tuple[int | None, str | None]],
    layouts: StaffLayouts,
    club_index: ClubIndex,
) -> _NoContractRoles:
    """Every club role a person who is not a player holds with no contract, from one pass.

    A record belongs to a person only when its team id resolves to a club and his own header
    sits in front of it, as a contract record's does. A person holding two such roles at one
    club keeps the first in file order.
    """
    staff_layout = layouts.staff
    if staff_layout.no_contract_selector_offset is None:
        return _NoContractRoles({}, {})
    pattern = _no_contract_pattern(staff_layout, layouts.contracts, layouts.team_lists)
    selector_offset = staff_layout.no_contract_selector_offset
    pindex_positions = player_records.position_by_pindex
    ambiguous_pindexes = player_records.ambiguous_pindexes
    roles: dict[tuple[int, int], tuple[int, int, int | None]] = {}
    header_by_person: dict[int, int] = {}
    closed_clubs = club_index.record_spans[:-1]
    club_position = 0
    for match in pattern.finditer(game_db):
        tag_offset = match.start()
        while (
            club_position < len(closed_clubs)
            and closed_clubs[club_position].record_end <= tag_offset
        ):
            club_position += 1
        if (
            club_position < len(closed_clubs)
            and closed_clubs[club_position].record_start <= tag_offset
        ):
            continue
        selector_at = tag_offset + selector_offset
        selector, team_id = _SELECTOR_TEAM.unpack_from(game_db, selector_at)
        if selector == 0 or selector == human_selector:
            continue
        person_id = selector - _ID_OFFSET
        if person_id in pindex_positions or person_id in ambiguous_pindexes:
            continue
        club_uid = club_by_team_id.get(team_id, (None, None))[0]
        if club_uid is None or (club_uid, person_id) in roles:
            continue
        header = header_by_person.get(person_id)
        if header is None:
            header = locate_contracted_header(game_db, person_id, tag_offset, staff_layout)
            if header is None:
                continue
            header_by_person[person_id] = header
        roles[(club_uid, person_id)] = (
            tag_offset,
            team_id,
            _job_code(game_db, selector_at, staff_layout),
        )
    return _NoContractRoles(roles, header_by_person)


def _job_code(game_db: bytes, selector_at: int, layout: StaffLayout) -> int | None:
    """The job code a record stores past its selector, or None where the layout reads none."""
    if layout.job_offset is None:
        return None
    job_at = selector_at + layout.job_offset
    return game_db[job_at] if 0 <= job_at < len(game_db) else None


def _latest_started(
    records: Sequence[tuple[int, ChainRecordTuple]],
) -> tuple[int, ChainRecordTuple]:
    """The record of a person at one club that is the one in effect: the latest to start.

    Every own record measured has started and has not ended, so the latest start is the one he
    is really on; a tie goes to the one stored first.
    """

    def sort_key(entry: tuple[int, ChainRecordTuple]) -> tuple[date, int]:
        start = entry[1][CHAIN_RECORD_START]
        return (_UNDATED_START if start is None else start, -entry[0])

    return max(records, key=sort_key)


def _human_records(
    game_db: bytes,
    header: int,
    object_end: int,
    selector: int,
    decoder: ContractDecoder,
    layouts: StaffLayouts,
    *,
    bound_terms: bool = False,
) -> list[tuple[int, ChainRecordTuple]]:
    """The human manager's own contract records, from inside his own object.

    His object runs to megabytes and his one record sits a few hundred bytes before its end, so
    his selector is looked for over the whole object rather than in any window of the layout's.
    """
    tag = layouts.contracts.tag
    selector_offset = layouts.contracts.selector_offset
    offer_marker_offset = layouts.staff.offer_marker_offset
    fixed_bytes = layouts.contracts.wage_offset + _UINT32.size
    if offer_marker_offset is not None:
        fixed_bytes = max(fixed_bytes, selector_offset + offer_marker_offset + len(tag))
    needle = _UINT32.pack(selector)
    find = game_db.find
    startswith = game_db.startswith
    records: list[tuple[int, ChainRecordTuple]] = []
    hit = find(needle, header, object_end)
    while hit >= 0:
        tag_offset = hit - selector_offset
        fixed_end = tag_offset + fixed_bytes
        if (
            tag_offset >= header
            and (not bound_terms or fixed_end <= object_end)
            and startswith(tag, tag_offset)
            and not (offer_marker_offset is not None and startswith(tag, hit + offer_marker_offset))
        ):
            if bound_terms:
                # The decoder reads dates and terms backwards from the tag.
                floor = max(header, tag_offset - layouts.staff.contract_header_search_bytes)
                record = decoder.decode_chain_record(game_db[floor:fixed_end], tag_offset - floor)
            else:
                record = decoder.decode_chain_record(game_db, tag_offset)
            if record[CHAIN_RECORD_HAS_TERMS]:
                records.append((tag_offset, record))
        hit = find(needle, hit + 1, object_end)
    return records


def human_contracts_in_player_window(
    game_db: bytes,
    selector: int,
    header: int,
    next_owner_header: int,
    decoder: ContractDecoder,
    layouts: StaffLayouts,
    player_records: PlayerRecords,
) -> tuple[int, list[tuple[int, ChainRecordTuple]]] | None:
    """Read contracts inside the validated human's part of the player-index window."""
    start, next_player = _bracket_window(game_db, selector - _ID_OFFSET, player_records)
    end = min(next_player, next_owner_header)
    if not start <= header < end:
        return None
    uid = _UINT32.unpack_from(game_db, header + layouts.staff.uid_offset)[0]
    records = _human_records(game_db, header, end, selector, decoder, layouts, bound_terms=True)
    return uid, records


@dataclass(frozen=True, slots=True)
class _AbilityBlock:
    """What one staff object's ability block holds, once its signature has read."""

    ability: Ability
    preferences: StaffPreferences
    unknown: Mapping[str, int]
    ratings: Mapping[str, int | None]


def _read_ability_block(
    game_db: bytes, header: int, layout: StaffLayout, *, object_end: int | None = None
) -> tuple[_AbilityBlock | None, bool, bool, bool]:
    """(block, preference slots in range, codes in set, further bytes in range).

    The block sits a fixed distance past the entry list, whose length the header stores, and it
    is read only when both abilities are inside `ability_range` and the sentinel byte holds its
    one value. Without that the position is not to be trusted, so nothing read from it ships,
    and the three shares below are counted as failures.

    A header near the end of the section has no room for an object, and the entry count is the
    first byte past what the header test itself reads, so its own place is checked before it is
    read. Such a header is the no-block case, exactly as a block running past the section is.
    """
    read_end = len(game_db) if object_end is None else min(object_end, len(game_db))
    entry_count_offset = header + layout.entry_count_offset
    if entry_count_offset < 0 or entry_count_offset >= read_end:
        return None, False, False, False
    entry_count = game_db[entry_count_offset]
    ability_at = header + layout.ability_base_offset + layout.entry_bytes * entry_count
    block_end = ability_at + layout.block_40_offset + layout.block_40_count
    if ability_at < 0 or block_end > read_end:
        return None, False, False, False
    lowest_ability, highest_ability = layout.ability_range
    current: int = _UINT16.unpack_from(game_db, ability_at + layout.current_ability_offset)[0]
    potential: int = _INT16.unpack_from(game_db, ability_at + layout.potential_ability_offset)[0]
    sentinel = game_db[ability_at + layout.sentinel_offset]
    preferences_at = ability_at + layout.preferences_offset
    preferences = game_db[preferences_at : preferences_at + layout.preference_count]
    lowest_preference, highest_preference = layout.preference_range
    slots_in_range = all(
        lowest_preference <= preferences[slot] <= highest_preference
        or (slot, preferences[slot]) in layout.preference_slot_sentinels
        for slot in layout.range_checked_preference_slots
    )
    codes_at = ability_at + layout.codes_offset
    codes = game_db[codes_at : codes_at + layout.code_count]
    codes_in_set = all(code in layout.code_set for code in codes) or (
        layout.unset_code_list_allowed and not any(codes)
    )
    further_at = ability_at + layout.block_40_offset
    lowest_further, highest_further = layout.block_40_range
    further_in_range = all(
        lowest_further <= value <= highest_further for value in game_db[further_at:block_end]
    )
    if not (
        lowest_ability <= current <= highest_ability
        and lowest_ability <= potential <= highest_ability
        and sentinel == layout.sentinel_value
    ):
        return None, slots_in_range, codes_in_set, further_in_range
    unknown: dict[str, int] = {
        _ENTRY_COUNT_KEY: entry_count,
        _ROLE_KEY: game_db[ability_at + layout.r4_offset],
    }
    for code_number, code in enumerate(codes, start=layout.codes_offset):
        unknown[f"r{code_number}"] = code
    for slot in layout.unnamed_preference_slots:
        unknown[f"preference_slot_{slot}"] = preferences[slot]
    ratings: dict[str, int | None] = {}
    for name, slot in layout.rated_block_slots:
        value = game_db[further_at + slot]
        ratings[name] = value if lowest_further <= value <= highest_further else None
    for name, slot, maximum in layout.rated_preference_slots:
        value = preferences[slot]
        ratings[name] = value if 1 <= value <= maximum else None
    block = _AbilityBlock(
        ability=Ability(current=current, potential=potential, potential_range_code=None),
        preferences=StaffPreferences(
            *(preferences[slot] for _name, slot in layout.named_preference_slots)
        ),
        unknown=unknown,
        ratings=ratings,
    )
    return block, slots_in_range, codes_in_set, further_in_range


def _read_job_ratings(
    game_db: bytes,
    header: int,
    contract_tag: int | None,
    person_start: int | None,
    layouts: StaffLayouts,
) -> StaffJobRatings | None:
    """Read the ratings only in the framed prefix of an accepted staff person block."""
    relative = layouts.staff.job_ratings_offset_from_person
    if relative is None or person_start is None:
        return None
    prefix_start = header
    if contract_tag is not None:
        contract = layouts.contracts
        prefix_start = contract_tag + max(
            contract.wage_offset + _UINT32.size,
            contract.selector_offset + (layouts.staff.offer_marker_offset or 0) + len(contract.tag),
        )
    start = person_start + relative
    if (
        start < prefix_start
        or not game_db.startswith(bytes(4), start + 16)
        or not game_db.startswith(layouts.contracts.tag * 2, start + 25)
    ):
        return None
    slots = (7, 6, 15, 11, 4, 14, 9, 12, 1, 2, 3, 10, 5, 13)
    ratings = tuple(value if value <= 20 else None for value in (game_db[start + i] for i in slots))
    return StaffJobRatings(*ratings) if any(value is not None for value in ratings) else None


def _read_scouting_knowledge(
    game_db: bytes, header: int, end: int, block: _AbilityBlock, layout: StaffLayout
) -> tuple[StaffScoutingKnowledge, ...] | None:
    """Read a complete list of nation knowledge before the accepted person's boundary."""
    relative = layout.scouting_knowledge_offset_from_ability
    if relative is None:
        return None
    count_at = (
        header
        + layout.ability_base_offset
        + layout.entry_bytes * block.unknown[_ENTRY_COUNT_KEY]
        + relative
    )
    start = count_at + _UINT16.size
    if start >= end or game_db[count_at - 2 : count_at] != b"\x01\x01":
        return None
    count = _UINT16.unpack_from(game_db, count_at)[0]
    entry_bytes = 39
    stop = start + count * entry_bytes
    if count == 0 or stop >= end or game_db[stop] != 0:
        return None
    rows: list[StaffScoutingKnowledge] = []
    nation_ids: set[int] = set()
    for offset in range(start, stop, entry_bytes):
        nation_id = _UINT32.unpack_from(game_db, offset + 1)[0]
        raw_knowledge = game_db[offset + 25]
        if (
            not game_db.startswith(b"\x04", offset)
            or not game_db.startswith(bytes(4), offset + 5)
            or not game_db.startswith(b"\xff" * 8, offset + 17)
            or not game_db.startswith(b"\xff" * 8, offset + 30)
            or raw_knowledge > 100
        ):
            return None
        if nation_id >= layout.scouting_knowledge_nation_count:
            continue
        if nation_id in nation_ids:
            return None
        nation_ids.add(nation_id)
        rows.append(StaffScoutingKnowledge(nation_id, raw_knowledge))
    return tuple(rows) if rows else None


@dataclass(frozen=True, slots=True)
class _PersonObject:
    """One person's object, decoded once however many clubs give him a row."""

    header: int
    end: int
    uid: int
    unique_id: int | None
    is_human_manager: bool
    person: PersonTuple | None
    block: _AbilityBlock | None
    job_ratings: StaffJobRatings | None
    scouting_knowledge: tuple[StaffScoutingKnowledge, ...] | None


def _next_header_after(headers: Sequence[int], header: int) -> int | None:
    """The nearest known header after `header`, or None when it is the last one known."""
    position = bisect_left(headers, header + 1)
    return headers[position] if position < len(headers) else None


def _closing_header(
    game_db: bytes,
    person_id: int,
    header: int,
    uid: int,
    next_header: int | None,
    layout: StaffLayout,
    ambiguous_headers: frozenset[int],
    *,
    limit: int | None = None,
) -> ClosingPersonHeader | None:
    """The database Unique ID and any validated closing offset for this person.

    The next known header limits the search window. Its UID helps disambiguate matches.
    """
    search_start = header + layout.kind_offset + 1
    if next_header is None or (limit is not None and next_header > limit):
        search_end = len(game_db) if limit is None else limit
        uid_ceiling = None
    elif next_header in ambiguous_headers:
        search_end = next_header
        uid_ceiling = None
    else:
        search_end = next_header + _UINT32.size
        next_values = _header_values(game_db, next_header, _header_reader(layout), layout)
        uid_ceiling = None if next_values is None else next_values[0]
    return closing_person_header(
        game_db,
        person_id,
        search_start,
        search_end,
        uid,
        uid_ceiling,
        allocated_uid_minimum=layout.allocated_uid_minimum,
        next_header_offset=next_header,
    )


def _person_block_window(
    game_db: bytes,
    header: int,
    tag_offset: int | None,
    next_header: int | None,
    layout: StaffLayout,
) -> tuple[int, int]:
    """[start, end) to look for one person's name block in.

    A contracted person's block follows his own contract record, at most 1,534 bytes past the
    tag on the saves measured, so the search starts just past the record and runs for
    `person_block_search_bytes`. A person with no record has his block in front of whatever
    follows his header instead. Either way the window stops at the next header, so one
    person's block is never read as another's.
    """
    section_end = len(game_db)
    if tag_offset is None:
        start = header + layout.kind_offset
        end = header + layout.list_only_block_search_bytes
    else:
        start = tag_offset + layout.person_block_offset_after_tag
        end = tag_offset + layout.person_block_search_bytes
    if next_header is not None:
        end = min(end, next_header)
    end = min(end, section_end)
    return start, max(end, start)


def _staff_unknown(
    object_unknown: Mapping[str, int] | None, record: ChainRecordTuple | None
) -> FrozenMapping[str, int]:
    """One row's unknown map: the object's keys, then the contract's.

    A key is left out rather than stored empty, so a person whose ability block does not read
    carries none of its keys and a person with no contract none of the contract's.
    """
    unknown: dict[str, int] = {} if object_unknown is None else dict(object_unknown)
    if record is not None:
        status = record[CHAIN_RECORD_SQUAD_STATUS]
        if status is not None:
            unknown[_CONTRACT_STATUS_KEY] = status
        tail_unknown = record[CHAIN_RECORD_UNKNOWN]
        if tail_unknown is not None:
            for key, tail_key in _CONTRACT_TAIL_KEYS:
                tail_value = tail_unknown.get(tail_key)
                if tail_value is not None:
                    unknown[key] = tail_value
        contract_type = record[CHAIN_RECORD_CONTRACT_TYPE]
        if contract_type is not None:
            unknown[_CONTRACT_TYPE_KEY] = contract_type
    return FrozenMapping(unknown)


def _team_slot(club_index: ClubIndex, team_id: int | None) -> int | None:
    """The slot a team holds in the list of the club that fields it, or None."""
    if team_id is None:
        return None
    claiming_club = club_index.team_to_club.get(team_id)
    if claiming_club is None:
        claiming_club = club_index.affiliate_team_to_club.get(team_id)
    return None if claiming_club is None else claiming_club[1]


def read_staff(
    game_db: bytes,
    humans: bytes,
    club_index: ClubIndex,
    player_records: PlayerRecords,
    name_pools: NamePools,
    clock: date,
    layouts: StaffLayouts,
    file_name: str,
) -> tuple[tuple[Staff, ...], tuple[StaffList, ...], StaffStats]:
    """Every club's staff and every club's staff lists, with what the pass counted.

    Staff rows come in the order the people's objects sit in the section, and a person several
    clubs employ comes once per club, by club uid. List rows come in club index order, three
    per club that lists at least one person who is not a player.

    Raises:
        CorruptSaveError: A contract record's team id or wage runs past the end of the section,
            or a name block's relation list runs past the window it was found in.
    """
    staff_layout = layouts.staff
    contract_decoder = build_contract_decoder(layouts.contracts, club_index, clock, file_name)
    person_decoder = build_person_block_decoder(
        layouts.person_blocks, name_pools, club_index, clock, file_name
    )
    human = first_human(humans, layouts.humans, file_name)
    human_count, human_selector = human if human is not None else (0, None)

    listed_pairs, lists_by_club, list_counts = read_staff_lists(
        game_db, club_index, player_records, staff_layout
    )
    discovery = discover_contracts(
        game_db,
        player_records,
        human_selector,
        contract_decoder,
        layouts,
        club_index,
        human_count=human_count,
    )
    no_contract = discover_no_contract_roles(
        game_db,
        player_records,
        human_selector,
        contract_decoder.club_by_team_id,
        layouts,
        club_index,
    )

    header_by_person = dict(discovery.header_by_person)
    for person_id, header in no_contract.header_by_person.items():
        header_by_person.setdefault(person_id, header)
    listed_persons = sorted({person_id for _club_uid, person_id in listed_pairs})
    ambiguous_headers = 0
    unlocated_persons = 0
    for person_id in listed_persons:
        if person_id in header_by_person:
            continue
        located = locate_listed_header(game_db, person_id, player_records, staff_layout)
        if located is _AMBIGUOUS:
            ambiguous_headers += 1
        elif located is None:
            unlocated_persons += 1
        else:
            header_by_person[person_id] = cast("int", located)

    human_person_id: int | None = None
    if human_selector is not None:
        human_header = locate_human_header(game_db, human_selector, staff_layout)
        if human_header is not None:
            human_person_id = human_selector - _ID_OFFSET
            header_by_person[human_person_id] = human_header

    # Every header the decode knows of, so a name-block window can stop at the next one.
    player_header_offset = player_records.layout.pindex_offset
    ambiguous_player_headers = frozenset(
        player_records.record_offsets[position] + player_header_offset
        for position in player_records.ambiguous_positions
    )
    boundaries = sorted(
        {record_offset + player_header_offset for record_offset in player_records.record_offsets}
        | set(header_by_person.values())
    )

    records_by_person = discovery.records_by_person
    if human_person_id is not None:
        human_header = header_by_person[human_person_id]
        next_header = _next_header_after(boundaries, human_header)
        object_end = next_header or len(game_db)
        # The same closing header ends his name-block window below, so his records and his
        # block are looked for inside one object.
        if (
            layouts.person_blocks.require_unique_candidate
            or staff_layout.human_personality_floor is not None
        ):
            human_values = _header_values(
                game_db, human_header, _header_reader(staff_layout), staff_layout
            )
            human_uid, _human_kind = cast("tuple[int, int]", human_values)
            closing = _closing_header(
                game_db,
                human_person_id,
                human_header,
                human_uid,
                next_header,
                staff_layout,
                ambiguous_player_headers,
            )
            if closing is not None and closing.offset is not None:
                object_end = min(object_end, closing.offset)
        found_records = _human_records(
            game_db,
            human_header,
            object_end,
            cast("int", human_selector),
            contract_decoder,
            layouts,
        )
        if found_records:
            records_by_person[human_person_id] = found_records
        else:
            del header_by_person[human_person_id]
            human_person_id = None

    rows_by_club_and_person, membership = _merge_membership(
        listed_pairs, records_by_person, header_by_person, club_index, no_contract.roles
    )
    if human_person_id is not None:
        human_record = _latest_started(records_by_person[human_person_id])
        human_club_uid = human_record[1][CHAIN_RECORD_CLUB_UID]
        if human_club_uid is None:
            del header_by_person[human_person_id]
            human_person_id = None
        else:
            rows_by_club_and_person[(human_club_uid, human_person_id)] = (human_record, (), None)

    row_persons = {person_id for _club_uid, person_id in rows_by_club_and_person}
    objects: dict[int, _PersonObject] = {}
    staff_objects = 0
    ability_signatures = 0
    preference_slots_in_range = 0
    codes_in_set = 0
    block_40_in_range = 0
    persons_with_block = 0
    for person_id in sorted(row_persons):
        header = header_by_person[person_id]
        header_values = _header_values(game_db, header, _header_reader(staff_layout), staff_layout)
        # Every header here passed the same test when it was located.
        uid, kind = cast("tuple[int, int]", header_values)
        is_human_manager = kind == staff_layout.human_kind
        block: _AbilityBlock | None = None
        if not is_human_manager:
            staff_objects += 1
            block, slots_ok, codes_ok, further_ok = _read_ability_block(
                game_db, header, staff_layout
            )
            if block is not None:
                ability_signatures += 1
            preference_slots_in_range += int(slots_ok)
            codes_in_set += int(codes_ok)
            block_40_in_range += int(further_ok)
        next_header = _next_header_after(boundaries, header)
        closing = _closing_header(
            game_db, person_id, header, uid, next_header, staff_layout, ambiguous_player_headers
        )
        unique_id = None if closing is None else closing.uid
        closing_offset = None if closing is None else closing.offset
        human_floor = staff_layout.human_personality_floor
        person_boundary = next_header
        # Where the human's own block can store a personality byte the ordinary search skips,
        # his window ends at his closing header, so the block of whoever follows is never his.
        if closing_offset is not None and (
            layouts.person_blocks.require_unique_candidate
            or (is_human_manager and human_floor is not None)
        ):
            person_boundary = closing_offset
        own_records = records_by_person.get(person_id)
        tag_offset = None if own_records is None else _latest_started(own_records)[0]
        window_start, window_end = _person_block_window(
            game_db, header, tag_offset, person_boundary, staff_layout
        )
        person = person_decoder.decode(game_db, window_start, window_end)
        if person is None and is_human_manager and human_floor is not None:
            person = person_decoder.decode(game_db, window_start, window_end, human_floor)
        if person is not None:
            persons_with_block += 1
        objects[person_id] = _PersonObject(
            header=header,
            end=min(closing_offset or len(game_db), next_header or len(game_db)),
            uid=uid,
            unique_id=unique_id,
            is_human_manager=is_human_manager,
            person=person,
            block=block,
            job_ratings=(
                None
                if is_human_manager
                else _read_job_ratings(
                    game_db,
                    header,
                    tag_offset,
                    person_decoder.last_block_start,
                    layouts,
                )
            ),
            scouting_knowledge=None
            if block is None or closing_offset is None or person is None
            else _read_scouting_knowledge(game_db, header, closing_offset, block, staff_layout),
        )

    roles = _row_roles(game_db, rows_by_club_and_person, no_contract.roles, layouts)
    rows = _build_rows(
        rows_by_club_and_person, objects, club_index, roles, game_db, contract_decoder, staff_layout
    )
    list_rows = _build_list_rows(lists_by_club, objects, club_index)
    listed_persons_staff = sum(
        1
        for person_id in listed_persons
        if (person_object := objects.get(person_id)) is not None
        and not person_object.is_human_manager
        and person_object.person is not None
    )
    stats = StaffStats(
        clubs_checked=list_counts.clubs_checked,
        clubs_lists_fit=list_counts.clubs_lists_fit,
        list_values=list_counts.list_values,
        player_values_in_lists=list_counts.player_values_in_lists,
        unset_list_values=list_counts.unset_list_values,
        listed_persons=len(listed_persons),
        listed_persons_staff=listed_persons_staff,
        staff_objects=staff_objects,
        ability_signatures=ability_signatures,
        preference_slots_in_range=preference_slots_in_range,
        codes_in_set=codes_in_set,
        block_40_in_range=block_40_in_range,
        persons=len(row_persons),
        persons_with_block=persons_with_block,
        discovery_hits=discovery.hits,
        untailed_hits=discovery.untailed_hits,
        club_record_hits=discovery.club_record_hits,
        unowned_tailed_hits=discovery.unowned_tailed_hits,
        owned_records=discovery.owned_records,
        listed_pairs=len(listed_pairs),
        listed_pairs_contracted_here=membership.listed_pairs_contracted_here,
        merged_affiliate_pairs=membership.merged_affiliate_pairs,
        ambiguous_headers=ambiguous_headers,
        unlocated_persons=unlocated_persons,
        unresolved_contract_teams=membership.unresolved_contract_teams,
        repeat_contracts=membership.repeat_contracts,
        human_found=human_person_id is not None,
        rows=len(rows),
        list_rows=len(list_rows),
        non_staff_tailed_hits=discovery.non_staff_tailed_hits,
        offer_records=discovery.offer_records,
        no_contract_roles=len(no_contract.roles),
    )
    return rows, list_rows, stats


def _row_roles(
    game_db: bytes,
    rows_by_club_and_person: Mapping[tuple[int, int], _RowSource],
    no_contract_roles: Mapping[tuple[int, int], tuple[int, int, int | None]],
    layouts: StaffLayouts,
) -> dict[tuple[int, int], tuple[int | None, int | None]]:
    """Each row's (team id, job code): from its contract record, else from a role it holds
    with no contract, else neither.
    """
    selector_offset = layouts.contracts.selector_offset
    roles: dict[tuple[int, int], tuple[int | None, int | None]] = {}
    for key, (own_record, _list_numbers, _listed_club_uid) in rows_by_club_and_person.items():
        if own_record is not None:
            tag_offset, record = own_record
            roles[key] = (
                record[CHAIN_RECORD_TEAM_ID],
                _job_code(game_db, tag_offset + selector_offset, layouts.staff),
            )
            continue
        role = no_contract_roles.get(key)
        roles[key] = (None, None) if role is None else (role[1], role[2])
    return roles


@dataclass(frozen=True, slots=True)
class _MembershipCounts:
    """What merging the listed and the contracted people counted."""

    listed_pairs_contracted_here: int
    merged_affiliate_pairs: int
    unresolved_contract_teams: int
    repeat_contracts: int


# One row before its record is built: its contract record, the list numbers holding the person
# and the club whose own list holds him, which is the row's club unless an affiliate side of it
# listed him.
type _RowSource = tuple[tuple[int, ChainRecordTuple] | None, tuple[int, ...], int | None]


def _merge_membership(
    listed_pairs: Mapping[tuple[int, int], tuple[int, ...]],
    records_by_person: Mapping[int, list[tuple[int, ChainRecordTuple]]],
    header_by_person: Mapping[int, int],
    club_index: ClubIndex,
    no_contract_roles: Mapping[tuple[int, int], object] | None = None,
) -> tuple[dict[tuple[int, int], _RowSource], _MembershipCounts]:
    """The (club, person) rows to build, each with its contract record and its list numbers.

    A person a club both lists and pays is one row. A person an affiliate side lists whose
    contract is at that side's parent belongs to the parent, keeping the side that listed him
    and its list numbers; any other listing stands on its own at the club that made it. A
    person nobody lists is a row wherever his contract is, and a person holding a role with
    no contract is a row at that role's club unless a row for him there exists already. An
    affiliate side's listing of a person whose role with no contract is at its parent belongs
    to the parent, as a contract there would.

    One case the saves measured hold none of: a person listed by **both** an affiliate side and
    its parent would be one row either way, and the two listings would write the same key here,
    so whichever club's record comes last keeps its own list numbers and the other's are lost.
    Nothing is restructured for a pair no save has; it is written down so that a save that does
    have one is read as a known gap rather than a surprise.
    """
    contracted: dict[tuple[int, int], tuple[int, ChainRecordTuple]] = {}
    clubs_by_person: dict[int, set[int]] = {}
    unresolved_contract_teams = 0
    repeat_contracts = 0
    for person_id, own_records in records_by_person.items():
        if person_id not in header_by_person:
            continue
        records_by_club: dict[int, list[tuple[int, ChainRecordTuple]]] = {}
        for entry in own_records:
            club_uid = entry[1][CHAIN_RECORD_CLUB_UID]
            if club_uid is None:
                unresolved_contract_teams += 1
                continue
            records_by_club.setdefault(club_uid, []).append(entry)
        for club_uid, club_records in records_by_club.items():
            if len(club_records) > 1:
                repeat_contracts += 1
            contracted[(club_uid, person_id)] = _latest_started(club_records)
            clubs_by_person.setdefault(person_id, set()).add(club_uid)

    parent_by_club_uid = {
        club.uid: club.parent_club_uid
        for club in club_index.clubs
        if club.parent_club_uid is not None
    }
    rows: dict[tuple[int, int], _RowSource] = {}
    listed_pairs_contracted_here = 0
    merged_affiliate_pairs = 0
    for (club_uid, person_id), list_numbers in listed_pairs.items():
        if person_id not in header_by_person:
            continue
        own_record = contracted.get((club_uid, person_id))
        if own_record is not None:
            listed_pairs_contracted_here += 1
            rows[(club_uid, person_id)] = (own_record, list_numbers, club_uid)
            continue
        parent_club_uid = parent_by_club_uid.get(club_uid)
        contract_clubs = clubs_by_person.get(person_id)
        if (
            parent_club_uid is not None
            and contract_clubs is not None
            and parent_club_uid in contract_clubs
        ):
            listed_pairs_contracted_here += 1
            merged_affiliate_pairs += 1
            rows[(parent_club_uid, person_id)] = (
                contracted[(parent_club_uid, person_id)],
                list_numbers,
                club_uid,
            )
            continue
        if (
            parent_club_uid is not None
            and no_contract_roles is not None
            and (parent_club_uid, person_id) in no_contract_roles
            and (club_uid, person_id) not in no_contract_roles
        ):
            merged_affiliate_pairs += 1
            rows[(parent_club_uid, person_id)] = (None, list_numbers, club_uid)
            continue
        rows[(club_uid, person_id)] = (None, list_numbers, club_uid)
    for key, own_record in contracted.items():
        if key not in rows:
            rows[key] = (own_record, (), None)
    for key in no_contract_roles or {}:
        if key not in rows and key[1] in header_by_person:
            rows[key] = (None, (), None)
    return rows, _MembershipCounts(
        listed_pairs_contracted_here=listed_pairs_contracted_here,
        merged_affiliate_pairs=merged_affiliate_pairs,
        unresolved_contract_teams=unresolved_contract_teams,
        repeat_contracts=repeat_contracts,
    )


def _build_rows(
    rows_by_club_and_person: Mapping[tuple[int, int], _RowSource],
    objects: Mapping[int, _PersonObject],
    club_index: ClubIndex,
    roles: Mapping[tuple[int, int], tuple[int | None, int | None]],
    game_db: bytes,
    contract_decoder: ContractDecoder,
    staff_layout: StaffLayout,
) -> tuple[Staff, ...]:
    """One `Staff` per row, ordered by where the person's object sits and then by club uid."""
    rows: list[Staff] = []
    ordered_keys = sorted(rows_by_club_and_person, key=lambda key: (objects[key[1]].header, key[0]))
    for key in ordered_keys:
        club_uid, person_id = key
        own_record, list_numbers, listed_club_uid = rows_by_club_and_person[key]
        person_object = objects[person_id]
        person = person_object.person
        block = person_object.block
        club = club_index.club_by_uid.get(club_uid)
        listed_club = (
            None if listed_club_uid is None else club_index.club_by_uid.get(listed_club_uid)
        )
        record = None if own_record is None else own_record[1]
        team_id, job_code = roles[key]
        personality = None if person is None else person[_PERSON_PERSONALITY]
        secondary_job_code = None
        if (
            staff_layout.secondary_job_supported
            and own_record is not None
            and own_record[0] < person_object.end
            and not person_object.is_human_manager
        ):
            primary_tag, primary_record = own_record
            secondary_job_code = contract_decoder.staff_secondary_job_code(
                game_db, primary_tag, primary_record, person_object.header
            )
        rows.append(
            Staff(
                uid=person_object.uid,
                unique_id=person_object.unique_id,
                is_human_manager=person_object.is_human_manager,
                name=None if person is None else person[_PERSON_NAME],
                first_name=None if person is None else person[_PERSON_FIRST_NAME],
                last_name=None if person is None else person[_PERSON_LAST_NAME],
                common_name=None if person is None else person[_PERSON_COMMON_NAME],
                full_name=None if person is None else person[_PERSON_FULL_NAME],
                legal_name=None if person is None else person[_PERSON_LEGAL_NAME],
                birth_date=None if person is None else person[_PERSON_BIRTH_DATE],
                age=None if person is None else person[_PERSON_AGE],
                nation_id=None if person is None else person[_PERSON_NATION_ID],
                club_uid=club_uid,
                club_name="" if club is None else club.name,
                team_id=team_id,
                team_slot=_team_slot(club_index, team_id),
                job=None if job_code is None else CodedValue.from_raw(StaffJob, job_code),
                listed_club_uid=listed_club_uid,
                listed_club_name=None if listed_club is None else listed_club.name,
                in_club_lists=bool(list_numbers),
                list_indexes=list_numbers,
                has_contract=record is not None,
                wage=None if record is None else record[CHAIN_RECORD_WAGE],
                contract_start=None if record is None else record[CHAIN_RECORD_START],
                contract_end=None if record is None else record[CHAIN_RECORD_END],
                ability=None if block is None else block.ability,
                personality=personality,
                attributes=(
                    None
                    if personality is None
                    else StaffAttributes(
                        personality.adaptability, **({} if block is None else block.ratings)
                    )
                ),
                preferences=None if block is None else block.preferences,
                unknown=_staff_unknown(None if block is None else block.unknown, record),
                secondary_job=(
                    None
                    if secondary_job_code is None
                    else CodedValue.from_raw(StaffJob, secondary_job_code)
                ),
                job_ratings=person_object.job_ratings,
                scouting_knowledge=person_object.scouting_knowledge,
            )
        )
    return tuple(rows)


def _build_list_rows(
    lists_by_club: Mapping[int, tuple[tuple[int, ...], ...]],
    objects: Mapping[int, _PersonObject],
    club_index: ClubIndex,
) -> tuple[StaffList, ...]:
    """Three rows per club that lists somebody, in club index order.

    A club whose lists name nobody but players, or nobody at all, has no row here. A person
    whose object could not be told from another's has no uid to give and is left out of the
    list he is named in, exactly as he is left out of `staff()`.
    """
    rows: list[StaffList] = []
    for club in club_index.clubs:
        club_lists = lists_by_club.get(club.uid)
        if club_lists is None or not any(club_lists):
            continue
        for list_index, person_ids in enumerate(club_lists):
            known = [objects[person_id] for person_id in person_ids if person_id in objects]
            rows.append(
                StaffList(
                    club_uid=club.uid,
                    club_name=club.name,
                    list_index=list_index,
                    staff_uids=tuple(person_object.uid for person_object in known),
                    staff_names=tuple(
                        None if person_object.person is None else person_object.person[_PERSON_NAME]
                        for person_object in known
                    ),
                )
            )
    return tuple(rows)


@functools.cache
def _candidate_signature(layout: StaffLayout) -> re.Pattern[bytes]:
    """Find the fixed part of an ordinary staff object without a contract or list reference."""
    sentinel = re.escape(bytes((layout.sentinel_value,)))
    first_preferences = _byte_class(layout.preference_range[1]) + b"{2}"
    gap = layout.block_40_offset + layout.block_40_count - layout.sentinel_offset - 3
    trailer = re.escape(layout.candidate_block_trailer)
    # Prefer the ordinary trailer when later bytes also look like a shifted trailer.
    prefixes = [b""]
    if layout.candidate_block_trailer_gap:
        prefixes.append(b"." * layout.candidate_block_trailer_gap)
    if layout.candidate_former_club_trailer:
        prefixes.append(b".{4}(?P<former_club>.{8})\x00{4}")
    if len(prefixes) > 1:
        trailer = b"(?:" + b"|".join(prefixes) + b")" + trailer
    return re.compile(
        sentinel + first_preferences + b"." * gap + trailer,
        re.DOTALL,
    )


def _independent_headers(
    game_db: bytes, club_index: ClubIndex, layout: StaffLayout
) -> Iterator[tuple[int, int, bool]]:
    """Yield (person id, header, shifted trailer) for structurally identifiable staff objects."""
    if not layout.candidate_block_trailer:
        return
    reader = _header_reader(layout)
    closed_clubs = club_index.record_spans[:-1]
    club_starts = [span.record_start for span in closed_clubs]
    for match in _candidate_signature(layout).finditer(game_db):
        if (
            layout.candidate_former_club_trailer
            and (former_club := match.start("former_club")) >= 0
        ):
            club_uid = _UINT32.unpack_from(game_db, former_club)[0]
            team_id = _UINT32.unpack_from(game_db, former_club + _UINT32.size)[0]
            owner = club_index.team_to_club.get(team_id)
            if owner is None or owner[0] != club_uid:
                continue
        ability = match.start() - layout.sentinel_offset
        trailer_at = ability + layout.block_40_offset + layout.block_40_count
        shifted = not game_db.startswith(layout.candidate_block_trailer, trailer_at)
        header = ability - layout.ability_base_offset
        entry_start = header + layout.entry_count_offset + 2
        for count in range(256):
            if header < 0:
                break
            if (
                game_db[header + layout.kind_offset] == layout.staff_kind
                and game_db[header + layout.entry_count_offset] == count
                and game_db[entry_start - 1] == 0
                and _header_values(game_db, header, reader, layout) is not None
            ):
                person_id: int = _UINT32.unpack_from(game_db, header)[0]
                club_position = bisect_right(club_starts, header) - 1
                inside_club = club_position >= 0 and header < closed_clubs[club_position].record_end
                if person_id < layout.discovery_selector_maximum and not inside_club:
                    block, slots_ok, _codes_ok, further_ok = _read_ability_block(
                        game_db, header, layout
                    )
                    if block is not None and (not shifted or (slots_ok and further_ok)):
                        yield person_id, header, shifted
            # Walk backwards over complete entries only. This keeps the work per match
            # bounded by the object's entry count, with a stop at the first non-entry.
            entry_start -= layout.entry_bytes
            if (
                entry_start < 0
                or not game_db.startswith(layout.candidate_entry_lead, entry_start)
                or not game_db.startswith(
                    layout.candidate_entry_separator,
                    entry_start + len(layout.candidate_entry_lead) + _UINT16.size,
                )
            ):
                break
            header -= layout.entry_bytes


def _confirmed_shifted_headers(
    game_db: bytes,
    possible: set[tuple[int, int]],
    boundaries: Sequence[int],
    ambiguous_headers: frozenset[int],
    layout: StaffLayout,
    decoder: PersonBlockDecoder,
) -> Iterator[tuple[int, int, int, ClosingPersonHeader]]:
    """Corroborate shifted matches before they can affect established identities or ranges."""
    for person_id, header in possible:
        end = min(header + layout.list_only_block_search_bytes, len(game_db))
        next_header = _next_header_after(boundaries, header)
        uid = _UINT32.unpack_from(game_db, header + layout.uid_offset)[0]
        closing = _closing_header(
            game_db,
            person_id,
            header,
            uid,
            next_header,
            layout,
            ambiguous_headers,
            limit=end,
        )
        if closing is None or closing.offset is None:
            continue
        start, end = _person_block_window(game_db, header, None, closing.offset, layout)
        try:
            person = decoder.decode(game_db, start, end)
        except CorruptSaveError:
            continue
        if person is not None:
            yield header, person_id, uid, closing


def _ambiguous_candidate_headers(
    persons: Sequence[tuple[int, int, int, int]],
    listed_ambiguities: set[int],
    player_ambiguities: frozenset[int],
) -> frozenset[int]:
    ids = Counter(person_id for _header, person_id, _uid, _kind in persons)
    uids = Counter(uid for _header, _person_id, uid, _kind in persons)
    return player_ambiguities | {
        header
        for header, person_id, uid, _kind in persons
        if ids[person_id] > 1 or uids[uid] > 1 or person_id in listed_ambiguities
    }


def _candidate_appointments(
    game_db: bytes,
    header: int,
    object_end: int,
    selector: int,
    decoder: ContractDecoder,
    layouts: StaffLayouts,
    club_index: ClubIndex,
) -> tuple[tuple[StaffAppointment, ...], int | None]:
    """Keep bounded current appointments and the last record before the profile, if found."""
    staff_layout = layouts.staff
    contract_layout = layouts.contracts
    tag = contract_layout.tag
    offer_offset = staff_layout.offer_marker_offset
    role_offset = staff_layout.no_contract_selector_offset
    job_offset = staff_layout.job_offset
    needle = _UINT32.pack(selector)

    # Contract terms supersede another copy of the same appointment. Different jobs at
    # the same club or the same job with different teams are separate appointments.
    appointments: dict[tuple[int, int | None], StaffAppointment] = {}
    last_record_tag: int | None = None
    tag_at = game_db.find(tag, header, object_end)
    while tag_at != -1:
        selector_at = tag_at + contract_layout.selector_offset
        role_selector_at = tag_at + (role_offset or 0)
        team_id: int | None = None
        job_code: int | None = None
        record: ChainRecordTuple | None = None

        if (
            role_offset is not None
            and job_offset is not None
            and role_selector_at + job_offset < object_end
            and game_db.startswith(needle, role_selector_at, object_end)
            and game_db.startswith(
                staff_layout.no_contract_lead,
                role_selector_at - len(staff_layout.no_contract_lead),
                object_end,
            )
        ):
            _, team_id = _SELECTOR_TEAM.unpack_from(game_db, role_selector_at)
            job_code = _job_code(game_db, role_selector_at, staff_layout)
        elif (
            game_db.startswith(needle, selector_at, object_end)
            and tag_at + contract_layout.wage_offset + _UINT32.size <= object_end
            and (
                offer_offset is None
                or not game_db.startswith(tag, selector_at + offer_offset, object_end)
            )
        ):
            # decode_chain_record searches backwards for the tail and clause tables.
            # Give it only bytes owned by this person, even for a large human object.
            floor = max(header, tag_at - staff_layout.contract_header_search_bytes)
            fixed_end = tag_at + contract_layout.wage_offset + _UINT32.size
            record = decoder.decode_chain_record(game_db[floor:fixed_end], tag_at - floor)
            if record[CHAIN_RECORD_HAS_TERMS]:
                last_record_tag = tag_at
                start = record[CHAIN_RECORD_START]
                end = record[CHAIN_RECORD_END]
                if (
                    start is not None
                    and start <= decoder.clock
                    and (end is None or decoder.clock <= end)
                ):
                    team_id = record[CHAIN_RECORD_TEAM_ID]
                    if job_offset is not None and selector_at + job_offset < object_end:
                        job_code = _job_code(game_db, selector_at, staff_layout)
        tag_at = game_db.find(tag, tag_at + len(tag), object_end)
        if team_id is None:
            continue
        club_uid, club_name = decoder.club_by_team_id.get(team_id, (None, None))
        if club_uid is None or club_name is None:
            continue
        appointment = StaffAppointment(
            club_uid=club_uid,
            club_name=club_name,
            team_id=team_id,
            team_slot=_team_slot(club_index, team_id),
            job=None if job_code is None else CodedValue.from_raw(StaffJob, job_code),
            has_contract=record is not None,
            wage=None if record is None else record[CHAIN_RECORD_WAGE],
            contract_start=None if record is None else record[CHAIN_RECORD_START],
            contract_end=None if record is None else record[CHAIN_RECORD_END],
        )
        key = (team_id, job_code)
        previous = appointments.get(key)
        if previous is None or (
            appointment.contract_start is not None
            and (
                previous.contract_start is None
                or appointment.contract_start > previous.contract_start
            )
        ):
            appointments[key] = appointment
    return tuple(appointments.values()), last_record_tag


def _has_candidate_role_evidence(
    game_db: bytes, header: int, object_end: int, selector: int, layouts: StaffLayouts
) -> bool:
    """Whether a record inside the object could be a role or an offer.

    A national appointment can carry the selector and team without the tag used by club
    contracts. An unfamiliar team or job code does not make that evidence safe to discard.
    """
    needle = _UINT32.pack(selector)
    contract_layout = layouts.contracts
    team_min, team_max = layouts.team_lists.team_id_range
    hit = game_db.find(needle, header + _header_reader(layouts.staff).extent, object_end)
    while hit >= 0:
        if hit + _SELECTOR_TEAM.size <= object_end:
            _, team_id = _SELECTOR_TEAM.unpack_from(game_db, hit)
            if team_min <= team_id <= team_max:
                return True
        # A tagged record warrants caution even when its team is outside the expected range.
        for offset in (contract_layout.selector_offset, layouts.staff.no_contract_selector_offset):
            if (
                offset is not None
                and hit - offset >= header
                and game_db.startswith(contract_layout.tag, hit - offset, object_end)
            ):
                return True
        hit = game_db.find(needle, hit + 1, object_end)
    return False


def read_staff_candidates(
    game_db: bytes,
    humans: bytes,
    club_index: ClubIndex,
    player_records: PlayerRecords,
    name_pools: NamePools,
    clock: date,
    layouts: StaffLayouts,
    file_name: str,
) -> tuple[StaffCandidate, ...]:
    """Read staff profiles and confirmed appointments independently of the legacy tables."""
    layout = layouts.staff
    contract_decoder = build_contract_decoder(layouts.contracts, club_index, clock, file_name)
    person_decoder = build_person_block_decoder(
        replace(layouts.person_blocks, require_unique_candidate=True),
        name_pools,
        club_index,
        clock,
        file_name,
    )
    human = first_human(humans, layouts.humans, file_name)
    human_count, human_selector = human if human is not None else (0, None)
    known_contracts = discover_contracts(
        game_db,
        player_records,
        human_selector,
        contract_decoder,
        layouts,
        club_index,
        human_count=human_count,
    )
    known_roles = discover_no_contract_roles(
        game_db,
        player_records,
        human_selector,
        contract_decoder.club_by_team_id,
        layouts,
        club_index,
    )
    linked = set(known_contracts.header_by_person.items()) | set(
        known_roles.header_by_person.items()
    )
    listed_pairs, _, _ = read_staff_lists(game_db, club_index, player_records, layout)
    listed_person_ids = {person_id for _club_uid, person_id in listed_pairs}
    independent: set[tuple[int, int]] = set()
    shifted_headers: set[tuple[int, int]] = set()
    for person_id, header, shifted in _independent_headers(game_db, club_index, layout):
        (shifted_headers if shifted else independent).add((person_id, header))
    known_ids = {person_id for person_id, _header in linked | independent}
    linked.update(pair for pair in independent if pair[0] in listed_person_ids)
    ambiguous_ids: set[int] = set()
    # Avoid scanning a player-bracketed window per listed person whose header is already
    # known. Conflicting indexed headers are still removed by the identity counts below.
    for person_id in listed_person_ids - known_ids:
        located = locate_listed_header(game_db, person_id, player_records, layout)
        if isinstance(located, int):
            linked.add((person_id, located))
        elif located is _AMBIGUOUS:
            ambiguous_ids.add(person_id)
    if human_selector is not None:
        human_header = locate_human_header(game_db, human_selector, layout, require_unique=True)
        if human_header is not None:
            linked.add((human_selector - _ID_OFFSET, human_header))

    player_id_set = set(player_records.pindexes)
    player_uid_set = set(player_records.uids)
    player_header_offset = player_records.layout.pindex_offset
    player_headers = {offset + player_header_offset for offset in player_records.record_offsets}
    player_ambiguities = frozenset(
        player_records.record_offsets[position] + player_header_offset
        for position in player_records.ambiguous_positions
    )
    reader = _header_reader(layout)
    persons: list[tuple[int, int, int, int]] = []
    for person_id, header in linked | independent:
        values = _header_values(game_db, header, reader, layout)
        if values is not None:
            uid, kind = values
            persons.append((header, person_id, uid, kind))
    ambiguous_headers = _ambiguous_candidate_headers(persons, ambiguous_ids, player_ambiguities)
    shifted_closings: dict[int, ClosingPersonHeader] = {}
    if shifted_headers:
        # A plausible neighbor can bound a shifted object even if it cannot supply its own row.
        shifted_boundaries = sorted(
            player_headers | {header for _, header in linked | independent | shifted_headers}
        )
        eligible_shifted: set[tuple[int, int]] = set()
        conflicting_shifted: set[int] = set()
        for person_id, header in shifted_headers - linked:
            uid = _UINT32.unpack_from(game_db, header + layout.uid_offset)[0]
            if person_id in player_id_set or uid in player_uid_set or person_id in ambiguous_ids:
                if header not in player_headers:
                    conflicting_shifted.add(header)
            else:
                eligible_shifted.add((person_id, header))
        shifted_persons: list[tuple[int, int, int, int]] = []
        for header, person_id, uid, closing in _confirmed_shifted_headers(
            game_db,
            eligible_shifted,
            shifted_boundaries,
            ambiguous_headers | conflicting_shifted,
            layout,
            person_decoder,
        ):
            shifted_closings[header] = closing
            shifted_persons.append((header, person_id, uid, layout.staff_kind))
        if shifted_persons:
            ambiguous_headers = _ambiguous_candidate_headers(
                persons + shifted_persons, ambiguous_ids, player_ambiguities
            )
            # A closing becomes unusable if its neighbor's identity conflicts after discovery.
            shifted_closings = {
                header: closing
                for header, closing in shifted_closings.items()
                if closing.offset not in ambiguous_headers
            }
            persons.extend(person for person in shifted_persons if person[0] in shifted_closings)
            if len(shifted_closings) != len(shifted_persons):
                ambiguous_headers = _ambiguous_candidate_headers(
                    persons, ambiguous_ids, player_ambiguities
                )
    boundaries = sorted({header for header, _person_id, _uid, _kind in persons} | player_headers)

    rows: list[StaffCandidate] = []
    for header, person_id, uid, kind in sorted(persons):
        if header in ambiguous_headers or person_id in player_id_set or uid in player_uid_set:
            continue
        next_header = _next_header_after(boundaries, header)
        is_human = kind == layout.human_kind
        # The human object can be large. Ordinary discovery never searches farther than
        # the configured person window for an independent object's closing header.
        closing = shifted_closings.get(header)
        if closing is None:
            closing = _closing_header(
                game_db,
                person_id,
                header,
                uid,
                next_header,
                layout,
                ambiguous_headers,
                limit=None
                if is_human
                else min(header + layout.list_only_block_search_bytes, len(game_db)),
            )
        closing_offset = None if closing is None else closing.offset
        if closing_offset is None and (person_id, header) not in linked:
            continue
        object_end = (
            closing_offset
            if closing_offset is not None
            else (next_header if next_header is not None else len(game_db))
        )
        if not is_human:
            object_end = min(object_end, header + layout.contract_header_search_bytes)
        person: PersonTuple | None = None
        appointments: tuple[StaffAppointment, ...] = ()
        last_tag: int | None = None
        # A selector can support a person's header without establishing where their object
        # ends. A validated closing header or the next accepted person in sequence bounds
        # the fields owned by this person.
        bounded_object = closing_offset is not None or (
            next_header is not None
            and next_header not in ambiguous_headers
            and _UINT32.unpack_from(game_db, next_header)[0] == person_id + _ID_OFFSET
        )
        if bounded_object:
            appointments, last_tag = _candidate_appointments(
                game_db,
                header,
                object_end,
                person_id + _ID_OFFSET,
                contract_decoder,
                layouts,
                club_index,
            )
            for tag in (None,) if last_tag is None else (last_tag, None):
                start, end = _person_block_window(game_db, header, tag, object_end, layout)
                person = person_decoder.decode(game_db, start, end)
                if person is None and is_human and layout.human_personality_floor is not None:
                    person = person_decoder.decode(
                        game_db, start, end, layout.human_personality_floor
                    )
                if person is not None:
                    break
        if person is None and (person_id, header) not in linked:
            continue
        block = None
        if not is_human and bounded_object:
            block, _, _, _ = _read_ability_block(game_db, header, layout, object_end=object_end)
        personality = None if person is None else person[_PERSON_PERSONALITY]
        employment = StaffEmployment.UNKNOWN
        if appointments:
            employment = StaffEmployment.EMPLOYED
        elif (
            layout.candidate_free_agent_supported
            and person_id not in listed_person_ids
            and (person_id, header) not in linked
            and not is_human
            and object_end == closing_offset
            and person is not None
            and person[_PERSON_NAME] is not None
            and block is not None
            and block.unknown[_ROLE_KEY] != 0
            and not _has_candidate_role_evidence(
                game_db, header, object_end, person_id + _ID_OFFSET, layouts
            )
        ):
            employment = StaffEmployment.FREE_AGENT
        rows.append(
            StaffCandidate(
                uid=uid,
                unique_id=None if closing is None else closing.uid,
                is_human_manager=is_human,
                name=None if person is None else person[_PERSON_NAME],
                first_name=None if person is None else person[_PERSON_FIRST_NAME],
                last_name=None if person is None else person[_PERSON_LAST_NAME],
                common_name=None if person is None else person[_PERSON_COMMON_NAME],
                full_name=None if person is None else person[_PERSON_FULL_NAME],
                legal_name=None if person is None else person[_PERSON_LEGAL_NAME],
                birth_date=None if person is None else person[_PERSON_BIRTH_DATE],
                age=None if person is None else person[_PERSON_AGE],
                nation_id=None if person is None else person[_PERSON_NATION_ID],
                ability=None if block is None else block.ability,
                personality=personality,
                attributes=None
                if personality is None
                else StaffAttributes(
                    personality.adaptability, **({} if block is None else block.ratings)
                ),
                preferences=None if block is None else block.preferences,
                employment=employment,
                appointments=appointments,
                job_ratings=None
                if is_human or person is None
                else _read_job_ratings(
                    game_db, header, last_tag, person_decoder.last_block_start, layouts
                ),
                scouting_knowledge=None
                if block is None or person is None
                else _read_scouting_knowledge(game_db, header, object_end, block, layout),
            )
        )
    return tuple(rows)
