"""Reading the numbered slots in human managers' squad planners."""

from __future__ import annotations

import struct
from datetime import date

from fmsave._errors import CorruptSaveError, ReaderCheckError, UnsupportedGameError
from fmsave._layouts import LayoutMatch, SquadPlannerLayout, find_layout
from fmsave._layouts.fm27_27_1_1 import BUILD as MULTIPLAYER_PLANNER_BUILD
from fmsave._scan import decode_date, read_u32
from fmsave.models.squad_planner import SquadPlannerSlot
from fmsave.readers._common import (
    HUMANS_SECTION,
    MISSING_REFERENCE,
    layout_mismatch,
    section_label,
)
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.contracts import (
    CHAIN_RECORD_CLUB_UID,
    CHAIN_RECORD_END,
    CHAIN_RECORD_START,
    CHAIN_RECORD_TEAM_ID,
    build_contract_decoder,
)
from fmsave.readers.player_scan import PlayerRecords
from fmsave.readers.staff import StaffLayouts, human_contracts_in_player_window, locate_human_header

_GROUPS = 4
_EXPOSED_GROUPS = 3
_SLOTS = 27
_SELECTOR_BYTES = 4
_DATE_BYTES = 4
_LEAD_BEFORE_MARKER = 14
_LEAD_AFTER_MARKER = 31
_FOOTER_OFFSET = 26
_SCOUTING_OFFSET = 91
_SCOUTING_DATE_PLACEHOLDER = b"\x01\x00\x6c\x07"

_MULTIPLAYER_PLANNER_HUMANS_SCHEMA = 24
_MULTIPLAYER_PLANNER_GAME_DB_SCHEMA = 4000
_MULTIPLAYER_FIRST_MARKER = bytes.fromhex("48010102 0f200364")
_MULTIPLAYER_FIRST_DATE_MARKER = b"\x01\x1e"
_MULTIPLAYER_NEXT_SELECTOR_OFFSET = 148
_MULTIPLAYER_SETTINGS = b"\x00\x01\xd8\x0e\xff\xff\xff\xff" * 2
_MULTIPLAYER_SETTINGS_OFFSET = _MULTIPLAYER_NEXT_SELECTOR_OFFSET - len(_MULTIPLAYER_SETTINGS)
_TWO_MANAGER_TERMINATOR = struct.pack("<II", 0, 2)

type PlannerSelectors = tuple[tuple[tuple[int, ...], ...], ...]
type OwnedPlannerSelectors = tuple[tuple[int, PlannerSelectors], tuple[int, PlannerSelectors]]


def find_squad_planner_layout(
    game: str, schema: int | None, build: str
) -> LayoutMatch[SquadPlannerLayout]:
    if game == "FM27":
        return find_layout(SquadPlannerLayout, HUMANS_SECTION, schema, build)
    raise UnsupportedGameError(f"squad planner has no supported layout for {game} build {build}")


def find_multiplayer_squad_planner_layout(
    game: str, build: str, humans_schema: int | None, game_db_schema: int | None
) -> SquadPlannerLayout:
    if (
        game != "FM27"
        or build != MULTIPLAYER_PLANNER_BUILD
        or humans_schema != _MULTIPLAYER_PLANNER_HUMANS_SCHEMA
        or game_db_schema != _MULTIPLAYER_PLANNER_GAME_DB_SCHEMA
    ):
        raise UnsupportedGameError("the multiplayer squad planner has no supported layout")
    return find_squad_planner_layout(game, humans_schema, build).layout


def _qualified_lead(
    humans: bytes,
    marker_at: int,
    layout: SquadPlannerLayout,
    *,
    date_marker: bytes | None = None,
    flag: bytes = b"\x01",
) -> bool:
    if humans[marker_at - 14 : marker_at - 12] != (date_marker or layout.lead_date_marker):
        return False
    # The first scouting settings vary by career. The neighboring block uses the same
    # short marker, so also check the lead before and after it.
    if decode_date(humans, marker_at - 12) is None:
        return False
    for date_at in (marker_at - 8, marker_at - 4):
        if (
            not humans.startswith(_SCOUTING_DATE_PLACEHOLDER, date_at)
            and decode_date(humans, date_at) is None
        ):
            return False
    return (
        humans.startswith(bytes(4), marker_at + 16)
        and humans.startswith(flag, marker_at + 22)
        and humans.startswith(layout.lead_tail, marker_at + 27)
    )


def _planner_start(
    humans: bytes,
    search_start: int,
    layout: SquadPlannerLayout,
    file_name: str,
    *,
    first_multiplayer: bool = False,
) -> int | None:
    start: int | None = None
    marker = _MULTIPLAYER_FIRST_MARKER if first_multiplayer else layout.lead_marker
    date_marker = _MULTIPLAYER_FIRST_DATE_MARKER if first_multiplayer else layout.lead_date_marker
    flag = b"\x02" if first_multiplayer else b"\x01"
    marker_at = humans.find(marker, search_start + _LEAD_BEFORE_MARKER)
    while marker_at >= 0:
        if _qualified_lead(humans, marker_at, layout, date_marker=date_marker, flag=flag):
            if start is not None:
                raise layout_mismatch(
                    file_name, "the squad planner lead is ambiguous", HUMANS_SECTION
                )
            start = marker_at + _LEAD_AFTER_MARKER
        marker_at = humans.find(marker, marker_at + 1)
    return start


def _has_only_standalone_scouting_records(
    humans: bytes, search_start: int, layout: SquadPlannerLayout, scouting_marker: bytes
) -> bool:
    """Recognize the two scouting records that remain when the planner block is absent."""
    if not scouting_marker.endswith(layout.lead_marker):
        return False
    marker_in_scouting = len(scouting_marker) - len(layout.lead_marker)
    marker_at = humans.find(layout.lead_marker, search_start)
    records = 0
    while marker_at >= 0:
        scouting_at = marker_at - marker_in_scouting
        footer_at = scouting_at - (_SCOUTING_OFFSET - _FOOTER_OFFSET)
        date_at = marker_at + 29
        if (
            footer_at < search_start
            or not humans.startswith(layout.footer_marker, footer_at)
            or not humans.startswith(scouting_marker, scouting_at)
            or not humans.startswith(b"\x07", marker_at + 28)
            or date_at + _DATE_BYTES > len(humans)
            or decode_date(humans, date_at) is None
        ):
            return False
        records += 1
        marker_at = humans.find(layout.lead_marker, marker_at + 1)
    return records == 2


def read_planner_selectors(
    humans: bytes,
    search_start: int,
    layout: SquadPlannerLayout,
    scouting_marker: bytes,
    file_name: str,
    *,
    allow_absent: bool = False,
) -> PlannerSelectors:
    """Walk all sets, or return no groups for the recognized planner-free shape."""
    offset = _planner_start(humans, search_start, layout, file_name)
    if offset is None:
        if (
            allow_absent
            and _has_only_standalone_scouting_records(humans, search_start, layout, scouting_marker)
            and not _has_framed_planner(humans, search_start, layout, scouting_marker, file_name)
        ):
            return ()
        raise layout_mismatch(
            file_name, "no squad planner lead was found", HUMANS_SECTION, share_detail=True
        )
    groups, _end = _read_planner_groups(humans, offset, layout, scouting_marker, file_name)
    return groups


def _has_framed_planner(
    humans: bytes,
    search_start: int,
    layout: SquadPlannerLayout,
    scouting_marker: bytes,
    file_name: str,
) -> bool:
    """Detect a complete planner that lacks a recognized lead."""
    marker_at = humans.find(layout.group_marker, search_start)
    while marker_at >= 0:
        try:
            _read_planner_groups(humans, marker_at, layout, scouting_marker, file_name)
        except (CorruptSaveError, ReaderCheckError):
            marker_at = humans.find(layout.group_marker, marker_at + 1)
        else:
            return True
    return False


def _read_planner_groups(
    humans: bytes,
    offset: int,
    layout: SquadPlannerLayout,
    scouting_marker: bytes,
    file_name: str,
) -> tuple[PlannerSelectors, int]:
    groups: list[tuple[tuple[int, ...], ...]] = []
    label = section_label(file_name, HUMANS_SECTION)
    for group in range(_GROUPS):
        for set_index, marker in enumerate(
            (layout.group_marker, layout.set_marker, layout.set_marker)
        ):
            if not humans.startswith(marker, offset):
                raise layout_mismatch(
                    file_name, "a squad planner set header is missing", HUMANS_SECTION
                )
            offset += len(marker)
            keep = group < _EXPOSED_GROUPS and set_index == 0
            slots: list[tuple[int, ...]] = []
            for _ in range(_SLOTS):
                if offset >= len(humans):
                    raise CorruptSaveError(
                        f"{label}: squad planner slot count runs past the section"
                    )
                count = humans[offset]
                offset += 1
                end = offset + _SELECTOR_BYTES * count
                if end > len(humans):
                    raise CorruptSaveError(
                        f"{label}: squad planner slot data runs past the section"
                    )
                if keep:
                    slots.append(struct.unpack_from(f"<{count}I", humans, offset))
                offset = end
            if keep:
                groups.append(tuple(slots))
    # The following settings anchor the walk's end after all four groups.
    if not humans.startswith(
        layout.footer_marker, offset + _FOOTER_OFFSET
    ) or not humans.startswith(scouting_marker, offset + _SCOUTING_OFFSET):
        raise layout_mismatch(file_name, "the squad planner footer is missing", HUMANS_SECTION)
    return tuple(groups), offset


def _has_multiplayer_manager_footer(humans: bytes, end: int, terminal: bytes = b"") -> bool:
    settings = end + _MULTIPLAYER_SETTINGS_OFFSET
    return (
        humans.startswith(_MULTIPLAYER_SETTINGS + terminal, settings)
        and humans.startswith(b"\x07", settings - 5)
        and decode_date(humans, settings - 4) is not None
    )


def read_multiplayer_planner_selectors(
    humans: bytes,
    first_selector: int,
    search_start: int,
    layout: SquadPlannerLayout,
    scouting_marker: bytes,
    file_name: str,
) -> OwnedPlannerSelectors:
    """Read the two planner blocks linked by the manager settings and final count."""
    first_start = _planner_start(humans, search_start, layout, file_name, first_multiplayer=True)
    if first_start is None:
        raise layout_mismatch(file_name, "the first planner lead is missing", HUMANS_SECTION)
    first, first_end = _read_planner_groups(humans, first_start, layout, scouting_marker, file_name)
    second_owner_at = first_end + _MULTIPLAYER_NEXT_SELECTOR_OFFSET
    if second_owner_at + _SELECTOR_BYTES > len(humans) or not _has_multiplayer_manager_footer(
        humans, first_end
    ):
        raise layout_mismatch(file_name, "the second planner owner is missing", HUMANS_SECTION)

    second_selector = read_u32(humans, second_owner_at)
    if second_selector in (0, MISSING_REFERENCE, first_selector):
        raise layout_mismatch(file_name, "the second planner owner is invalid", HUMANS_SECTION)
    second_start = _planner_start(humans, search_start, layout, file_name)
    if (
        second_start is None
        or second_start - _LEAD_BEFORE_MARKER - _LEAD_AFTER_MARKER
        < second_owner_at + _SELECTOR_BYTES
    ):
        raise layout_mismatch(file_name, "the second planner lead is missing", HUMANS_SECTION)
    second, second_end = _read_planner_groups(
        humans, second_start, layout, scouting_marker, file_name
    )
    if not _has_multiplayer_manager_footer(humans, second_end, _TWO_MANAGER_TERMINATOR):
        raise layout_mismatch(file_name, "the planner owner list is incomplete", HUMANS_SECTION)
    return (first_selector, first), (second_selector, second)


def multiplayer_planners_by_team(
    game_db: bytes,
    owners: OwnedPlannerSelectors,
    layouts: StaffLayouts,
    clubs: ClubIndex,
    players: PlayerRecords,
    clock: date,
    file_name: str,
) -> dict[int, PlannerSelectors]:
    """Resolve each framed human to one team with a current contract."""
    decoder = build_contract_decoder(layouts.contracts, clubs, clock, file_name)
    headers: list[tuple[int, int, PlannerSelectors]] = []
    for selector, groups in owners:
        header = locate_human_header(game_db, selector, layouts.staff, require_unique=True)
        if header is None:
            raise layout_mismatch(file_name, "a planner owner has no unique human record")
        headers.append((header, selector, groups))
    headers.sort()
    planners: dict[int, PlannerSelectors] = {}
    owner_uids: set[int] = set()
    for (header, selector, groups), next_header in zip(
        headers, (headers[1][0], len(game_db)), strict=True
    ):
        owner = human_contracts_in_player_window(
            game_db, selector, header, next_header, decoder, layouts, players
        )
        if owner is None:
            raise layout_mismatch(file_name, "a planner owner is outside its record window")
        uid, records = owner
        if uid in owner_uids:
            raise layout_mismatch(file_name, "the planner owners share a person uid")
        owner_uids.add(uid)
        teams: set[int] = set()
        for _, record in records:
            start = record[CHAIN_RECORD_START]
            end = record[CHAIN_RECORD_END]
            if (
                record[CHAIN_RECORD_CLUB_UID] is not None
                and start is not None
                and start <= clock
                and end is not None
                and clock <= end
            ):
                teams.add(record[CHAIN_RECORD_TEAM_ID])
        if len(teams) != 1 or (team := next(iter(teams))) in planners:
            raise layout_mismatch(file_name, "the planner owners have no distinct current teams")
        planners[team] = groups
    return planners


def build_squad_planner(
    groups: PlannerSelectors, records: PlayerRecords | None
) -> tuple[SquadPlannerSlot, ...]:
    def uid_for_selector(selector: int) -> int | None:
        if records is None:
            return None
        position = records.position_by_pindex.get(selector - 1)
        return None if position is None else records.uids[position]

    return tuple(
        SquadPlannerSlot(season, slot, tuple(uid_for_selector(value) for value in selectors))
        for season, slots in enumerate(groups)
        for slot, selectors in enumerate(slots, start=1)
    )
