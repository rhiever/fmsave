"""Reading the clubs run by the save's human managers.

The `humans` section names the first human manager by a selector: the manager's person id
plus 1. Two routes link that manager to a club:

- Route 1 finds the contract chain records in `game_db` that carry the selector, decodes each
  with `ContractDecoder.decode_chain_record`, and takes the club of the best record whose team
  resolves to a club and whose contract has not ended before the in-game date: one with a
  parsed tail first, then the latest end.
- Route 2 looks through the strings of `save_game_summary` for a club short name followed by
  that club's uid. An immediately preceding string gives the manager name. If no uid matches,
  the structured FM27 manager profiles can link through an authenticated club database ID.

Route 1 is the primary answer and route 2 checks it. With one human manager and one distinct
summary club, a dated contract with parsed terms for that club takes precedence over other
eligible contracts. When neither route finds a club, for
example while the manager is between jobs, no managed club is listed. The manager's person uid
comes from the single person header in `game_db` that stores the person id followed by a
doubled uid, or, when several do, from the only one of them that carries the human manager's
object kind.

The club's current balance is read behind its own monthly finance chain, and the scouting
budget from `humans`, each only on a build whose layouts place it.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

from fmsave._container import damaged_part_error
from fmsave._errors import CorruptSaveError, ManagedClubAmbiguityError
from fmsave._layouts import (
    ContractLayout,
    HumansLayout,
    StaffLayout,
    SummaryStringsLayout,
    find_layout,
)
from fmsave._reader_stats import ManagedStats
from fmsave._scan import decode_date, read_u16, read_u32
from fmsave.models.clubs import Club
from fmsave.models.managed import ManagedClub
from fmsave.readers._common import (
    GAME_DB_SECTION,
    HUMANS_SECTION,
    MISSING_REFERENCE,
    SAVE_SUMMARY_SECTION,
    build_gap_padded_struct,
    layout_mismatch,
)
from fmsave.readers.clubs import ClubIndex, ClubRecordSpan
from fmsave.readers.contracts import (
    CHAIN_RECORD_CLUB_UID,
    CHAIN_RECORD_END,
    CHAIN_RECORD_HAS_TERMS,
    build_contract_decoder,
)
from fmsave.readers.finances import FinanceLayouts, find_finance_layouts, read_current_balance

_U32 = struct.Struct("<I")
_U32_BYTES = _U32.size
_NO_PERSON_UIDS = frozenset({0, MISSING_REFERENCE})


@dataclass(frozen=True, slots=True)
class ManagedClubLayouts:
    """The layouts the managed-club reader uses."""

    humans: HumansLayout
    staff: StaffLayout
    summary_strings: SummaryStringsLayout
    contracts: ContractLayout
    finances: FinanceLayouts


def find_managed_club_layouts(section_schemas: Mapping[str, int], build: str) -> ManagedClubLayouts:
    """Look up the managed-club layouts for the save's section schemas, falling back to the build."""
    return ManagedClubLayouts(
        humans=find_layout(
            HumansLayout, HUMANS_SECTION, section_schemas.get(HUMANS_SECTION), build
        ).layout,
        staff=find_layout(
            StaffLayout, GAME_DB_SECTION, section_schemas.get(GAME_DB_SECTION), build
        ).layout,
        summary_strings=find_layout(
            SummaryStringsLayout,
            SAVE_SUMMARY_SECTION,
            section_schemas.get(SAVE_SUMMARY_SECTION),
            build,
        ).layout,
        contracts=find_layout(
            ContractLayout, GAME_DB_SECTION, section_schemas.get(GAME_DB_SECTION), build
        ).layout,
        finances=find_finance_layouts(section_schemas.get(GAME_DB_SECTION), build),
    )


class _SummaryString(NamedTuple):
    """One string found in `save_game_summary`: where its length word starts and its text ends."""

    length_offset: int
    end_offset: int
    text: str


def _scan_summary_strings(summary: bytes, layout: SummaryStringsLayout) -> list[_SummaryString]:
    """Every non-overlapping length-prefixed string, in file order (see SummaryStringsLayout)."""
    shortest_length, longest_length = layout.string_length_range
    lowest_character = chr(layout.lowest_code_point)
    summary_length = len(summary)
    last_length_offset = summary_length - _U32_BYTES
    unpack_length = _U32.unpack_from
    found_strings: list[_SummaryString] = []
    offset = max(layout.strings_start_offset, 0)
    while offset <= last_length_offset:
        text_length: int = unpack_length(summary, offset)[0]
        text_start = offset + _U32_BYTES
        text_end = text_start + text_length
        if shortest_length <= text_length <= longest_length and text_end <= summary_length:
            try:
                text = summary[text_start:text_end].decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None and min(text) >= lowest_character:
                found_strings.append(_SummaryString(offset, text_end, text))
                offset = text_end
                continue
        offset += 1
    return found_strings


def read_summary_strings(summary: bytes, layout: SummaryStringsLayout) -> tuple[str, ...]:
    """The readable strings of a `save_game_summary` section, in file order.

    Never raises: bytes that do not form a string are skipped.
    """
    return tuple(found_string.text for found_string in _scan_summary_strings(summary, layout))


class _SummaryLink(NamedTuple):
    """A club identified by its short name and ID in the summary, and the adjacent name."""

    club: Club
    manager_name: str | None


def _summary_links(
    summary: bytes, layout: SummaryStringsLayout, club_index: ClubIndex
) -> list[_SummaryLink]:
    """Route 2: find summary strings followed by a local uid for a club with that short name."""
    summary_length = len(summary)
    club_by_uid = club_index.club_by_uid
    links: list[_SummaryLink] = []
    previous_string: _SummaryString | None = None
    for found_string in _scan_summary_strings(summary, layout):
        uid_offset = found_string.end_offset
        if uid_offset + _U32_BYTES <= summary_length:
            club = club_by_uid.get(_U32.unpack_from(summary, uid_offset)[0])
            if club is not None and club.short_name == found_string.text:
                manager_name = (
                    previous_string.text
                    if previous_string is not None
                    and previous_string.end_offset == found_string.length_offset
                    else None
                )
                links.append(_SummaryLink(club, manager_name))
        previous_string = found_string
    return links


def _profile_links(
    profiles: Sequence[tuple[str, str, int]], club_index: ClubIndex
) -> list[_SummaryLink]:
    if not profiles or club_index.table_layout is None:
        return []
    # The counted table verifies that its footer IDs are unique.
    club_by_database_id = {club.unique_id: club for club in club_index.clubs}
    return [
        _SummaryLink(club, manager_name or None)
        for manager_name, short_name, database_id in profiles
        if (club := club_by_database_id.get(database_id)) is not None
        and club.short_name == short_name
    ]


def _chain_record_club(
    game_db: bytes,
    selector: int,
    club_index: ClubIndex,
    clock: date,
    layout: ContractLayout,
    file_name: str,
    *,
    summary_club_uid: int | None,
) -> Club | None:
    """Route 1: the club of the best chain record carrying `selector`, or None.

    A hit of the selector counts only when the contract tag sits `selector_offset` bytes before
    it. Records whose team resolves to no club, and records whose end date is before `clock`,
    are skipped; a record without a parsed tail or with no end date is kept. Of the rest, a
    record with a parsed tail beats one without. Among records with a parsed tail, a dated
    record for the summary club ranks first. The later end wins otherwise, and the first in
    file order wins a tie.

    Raises:
        CorruptSaveError: A matching chain record runs past the end of game_db.
    """
    decoder = build_contract_decoder(layout, club_index, clock, file_name)
    decode_chain_record = decoder.decode_chain_record
    club_by_uid = club_index.club_by_uid
    tag = layout.tag
    tag_distance = layout.selector_offset
    selector_bytes = _U32.pack(selector)
    find = game_db.find
    startswith = game_db.startswith
    best_club: Club | None = None
    best_rank: tuple[bool, bool, date] | None = None
    hit = find(selector_bytes, tag_distance)
    while hit >= 0:
        chain_tag_offset = hit - tag_distance
        if startswith(tag, chain_tag_offset):
            chain_record = decode_chain_record(game_db, chain_tag_offset)
            club_uid = chain_record[CHAIN_RECORD_CLUB_UID]
            club = club_by_uid.get(club_uid) if club_uid is not None else None
            record_end = chain_record[CHAIN_RECORD_END]
            if club is not None and (record_end is None or record_end >= clock):
                has_terms = chain_record[CHAIN_RECORD_HAS_TERMS]
                matches_summary = (
                    has_terms and record_end is not None and club_uid == summary_club_uid
                )
                rank = (has_terms, matches_summary, record_end or date.min)
                if best_rank is None or rank > best_rank:
                    best_club = club
                    best_rank = rank
        hit = find(selector_bytes, hit + 1)
    return best_club


def _manager_staff_uid(
    game_db: bytes, selector: int, layout: HumansLayout, staff_layout: StaffLayout
) -> int | None:
    """The uid of the person header for person id `selector - 1`, or None.

    A header is the person id followed by a doubled uid that is neither 0 nor FFFFFFFF. One
    header gives its uid. Several give the uid of the only one whose object kind is the human
    manager's, which is the header `staff()` marks as his. No header, or several with no
    single human one, gives None.

    Raises:
        ValueError: The layout's two uid fields overlap.
    """
    uid_struct, uid_struct_offset, _index_by_name = build_gap_padded_struct(
        [
            (layout.person_uid_offset, "I", "uid"),
            (layout.person_uid_copy_offset, "I", "uid_copy"),
        ]
    )
    unpack_uids = uid_struct.unpack_from
    last_header_offset = len(game_db) - uid_struct_offset - uid_struct.size
    person_id_bytes = _U32.pack(selector - 1)
    find = game_db.find
    found_uids: list[int] = []
    human_uids: list[int] = []
    hit = find(person_id_bytes)
    while 0 <= hit <= last_header_offset:
        person_uid, person_uid_copy = unpack_uids(game_db, hit + uid_struct_offset)
        if person_uid == person_uid_copy and person_uid not in _NO_PERSON_UIDS:
            found_uids.append(person_uid)
            kind_at = hit + staff_layout.kind_offset
            if kind_at < len(game_db) and game_db[kind_at] == staff_layout.human_kind:
                human_uids.append(person_uid)
        hit = find(person_id_bytes, hit + 1)
    if len(found_uids) == 1:
        return found_uids[0]
    return human_uids[0] if len(human_uids) == 1 else None


def first_human(
    humans: bytes, layout: HumansLayout, file_name: str
) -> tuple[int, int | None] | None:
    """(human count, first human manager's selector), or None when the save lists no human.

    A missing person selector leaves the count available and the selector unset.

    Raises:
        CorruptSaveError: The section ends before the count or the selector.
    """
    try:
        human_count = read_u16(humans, layout.human_count_offset)
        if human_count == 0:
            return None
        selector = read_u32(humans, layout.first_selector_offset)
        return human_count, None if selector in _NO_PERSON_UIDS else selector
    except CorruptSaveError as error:
        raise damaged_part_error(file_name, f"section {HUMANS_SECTION!r}", error) from error


def scouting_budget(humans: bytes, layout: HumansLayout) -> tuple[int, int] | None:
    """(the season's scouting budget, what is left of it), or None.

    Every hit of the layout's marker with a valid date in front of it is a candidate. The pair
    is returned only when exactly one candidate holds a non-zero budget and that pair passes
    the layout's checks; no candidate, a budget of zero, or two candidates with money give
    None, as does a build whose layout has no marker. Never raises.
    """
    marker = layout.scouting_budget_marker
    if not marker:
        return None
    word_offsets = (
        layout.scouting_date_offset,
        layout.scouting_budget_offset,
        layout.scouting_remaining_offset,
    )
    last_word_offset = len(humans) - _U32_BYTES
    found: tuple[int, int] | None = None
    hit = humans.find(marker)
    while hit >= 0:
        if all(0 <= hit + offset <= last_word_offset for offset in word_offsets) and (
            decode_date(humans, hit + layout.scouting_date_offset) is not None
        ):
            budget: int = _U32.unpack_from(humans, hit + layout.scouting_budget_offset)[0]
            remaining: int = _U32.unpack_from(humans, hit + layout.scouting_remaining_offset)[0]
            if budget:
                if found is not None:
                    return None
                found = (budget, remaining)
        hit = humans.find(marker, hit + 1)
    if found is None:
        return None
    budget, remaining = found
    if budget > layout.scouting_budget_maximum or remaining > budget:
        return None
    return found


class ManagedClubsResult(NamedTuple):
    """The managed-club rows, check counts, and first manager's selector."""

    managed_clubs: tuple[ManagedClub, ...]
    stats: ManagedStats
    human_selector: int | None


def resolve_managed_clubs(
    humans: bytes,
    game_db: bytes,
    summary: bytes,
    club_index: ClubIndex,
    clock: date,
    layouts: ManagedClubLayouts,
    file_name: str,
    record_spans: Callable[[], Sequence[ClubRecordSpan]],
    *,
    summary_profiles: Sequence[tuple[str, str, int]] = (),
) -> ManagedClubsResult:
    """The club run by the save's first human manager, as a one-row tuple or (), with counts.

    Only the first human manager is read, even when the save counts more than one. The rows
    are () when the save lists no human manager, or when no managed club is found, for example
    while the manager is between jobs. The stats count the human managers, whether each route
    found a club, and the rows.

    With one human manager, the summary must not link the manager to any club other than the
    one route 1 finds. With several, it is enough that one summary link names that club.

    `record_spans` gives the club records' own spans; it is called only on a build whose layout
    places the current balance, to find the managed club's finance chain. The scouting budget
    is read only on a save with a single human manager.

    Raises:
        CorruptSaveError: The `humans` section ends before the human count or the selector, or
            a chain record carrying the selector runs past the end of game_db.
        ReaderCheckError: Route 1 finds a club and the summary links the manager to another
            club (to only other clubs, when the save counts several human managers); or,
            without route 1, the summary links the manager to more than one club.
        ValueError: The layouts are inconsistent.
    """
    human = first_human(humans, layouts.humans, file_name)
    if human is None:
        return ManagedClubsResult((), ManagedStats(0, 0, 0, 0), None)
    human_count, selector = human
    links = _summary_links(summary, layouts.summary_strings, club_index)
    if human_count > 1 or not links:
        # A local UID match can cover only one profile in a multiplayer summary.
        links.extend(_profile_links(summary_profiles, club_index))
    linked_club_uids = sorted({link.club.uid for link in links})
    summary_club_uid = (
        linked_club_uids[0] if human_count == 1 and len(linked_club_uids) == 1 else None
    )
    chain_club = (
        _chain_record_club(
            game_db,
            selector,
            club_index,
            clock,
            layouts.contracts,
            file_name,
            summary_club_uid=summary_club_uid,
        )
        if selector is not None
        else None
    )
    route_one_resolved = 0 if chain_club is None else 1
    route_two_resolved = 1 if linked_club_uids else 0

    if chain_club is not None:
        agreeing_links = [link for link in links if link.club.uid == chain_club.uid]
        has_other_links = len(agreeing_links) < len(links)
        if has_other_links and (human_count == 1 or not agreeing_links):
            raise layout_mismatch(
                file_name,
                f"the first human manager's contract names club uid {chain_club.uid}, but the "
                f"save summary links the manager to club uid "
                f"{', '.join(str(club_uid) for club_uid in linked_club_uids)}",
                HUMANS_SECTION,
                error_type=ManagedClubAmbiguityError,
            )
        club = chain_club
        manager_name = agreeing_links[0].manager_name if agreeing_links else None
    elif len(linked_club_uids) == 1:
        club = links[0].club
        manager_name = links[0].manager_name
    elif linked_club_uids:
        candidates = ", ".join(str(club_uid) for club_uid in linked_club_uids)
        raise layout_mismatch(
            file_name,
            f"no contract links the first human manager to a club, and the save summary links "
            f"the manager to club uids {candidates}",
            HUMANS_SECTION,
            error_type=ManagedClubAmbiguityError,
        )
    else:
        return ManagedClubsResult(
            (), ManagedStats(human_count, route_one_resolved, route_two_resolved, 0), selector
        )

    manager_staff_uid = (
        _manager_staff_uid(game_db, selector, layouts.humans, layouts.staff)
        if selector is not None
        else None
    )
    balance: int | None = None
    finances = layouts.finances.for_clubs(club_index)
    if finances.sponsors.balance_offset is not None:
        span = next((span for span in record_spans() if span.club_uid == club.uid), None)
        if span is not None:
            balance = read_current_balance(game_db, span, finances)
    scouting = scouting_budget(humans, layouts.humans) if human_count == 1 else None
    managed_club = ManagedClub(
        club_uid=club.uid,
        club_name=club.name,
        club_short_name=club.short_name,
        manager_name=manager_name,
        manager_staff_uid=manager_staff_uid,
        balance=balance,
        scouting_budget=None if scouting is None else scouting[0],
        scouting_budget_remaining=None if scouting is None else scouting[1],
    )
    return ManagedClubsResult(
        (managed_club,),
        ManagedStats(human_count, route_one_resolved, route_two_resolved, 1),
        selector,
    )
