"""Club records, their team lists, and the club-status table in `game_db`.

A counted-table walk authenticates record bounds and identities, including the initial club.
The anchor scan locates candidates and supports small fragments. Team references are read
from their walked positions; a separate status table supplies reputation and league position.
The resulting index is shared by readers that join through clubs.
"""

from __future__ import annotations

import bisect
import functools
import re
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from statistics import median_low
from typing import Literal

from fmsave._layouts import (
    FULL_SAVE_MINIMUM_GAME_DB_BYTES,
    ClubRecordLayout,
    ClubStatusLayout,
    ClubTableLayout,
    LayoutMatch,
    TeamListLayout,
    TeamTableLayout,
    find_layout,
    fm27_27_0_0,
    fm27_27_1_0,
    fm27_27_2_0,
    fm27_27_2_1,
    known_builds,
)
from fmsave._reader_stats import ClubStats
from fmsave._scan import decode_date
from fmsave.models.clubs import Club, ClubGender, Team
from fmsave.models.common import CodedValue
from fmsave.readers._common import GAME_DB_SECTION, MISSING_REFERENCE, layout_mismatch
from fmsave.readers.club_table import ClubTableRecord, club_record, walk_club_table
from fmsave.readers.team_table import read_team_metadata

_UINT32 = struct.Struct("<I")
_UINT16 = struct.Struct("<H")
_UINT32_PAIR = struct.Struct("<II")
_NO_STATUS: tuple[int | None, int | None] = (None, None)


@functools.cache
def _team_ids_struct(team_count: int) -> struct.Struct:
    return struct.Struct(f"<{team_count}I")


@dataclass(frozen=True, slots=True)
class ClubLayouts:
    """The layouts the club reader uses."""

    records: ClubRecordLayout
    team_lists: TeamListLayout
    statuses: ClubStatusLayout
    table: ClubTableLayout
    fallback: LayoutMatch[ClubTableLayout] | None = None
    team_table: TeamTableLayout | None = None


def find_club_layouts(game_db_schema: int | None, build: str) -> ClubLayouts:
    """Look up the club layouts for a `game_db` schema, falling back to the build."""
    table = find_layout(ClubTableLayout, GAME_DB_SECTION, game_db_schema, build).layout
    fallback = None
    if build in (fm27_27_2_0.BUILD, fm27_27_2_1.BUILD) and table is fm27_27_1_0.CLUB_TABLE:
        # These builds previously tried the earlier layout first. Preserve that
        # authenticated read when the newer layout does not frame the table.
        fallback = LayoutMatch(fm27_27_0_0.CLUB_TABLE, False, fm27_27_0_0.BUILD, 4000)
    elif (
        build.startswith("27.")
        and table is not fm27_27_1_0.CLUB_TABLE
        and build not in known_builds()
    ):
        fallback = LayoutMatch(fm27_27_1_0.CLUB_TABLE, False, fm27_27_1_0.BUILD, 4000)
    return ClubLayouts(
        records=find_layout(ClubRecordLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        team_lists=find_layout(TeamListLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        statuses=find_layout(ClubStatusLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        table=table,
        fallback=fallback,
        team_table=(
            find_layout(TeamTableLayout, GAME_DB_SECTION, game_db_schema, build).layout
            if build.startswith("27.") and game_db_schema == 4000
            else None
        ),
    )


type OmittedRowKind = Literal["extended", "unanchored", "rejected"]
"""Why the counted club table walked a row but gave it no club."""

type UnresolvedClubReference = Literal[
    "extended_row", "unanchored_row", "rejected_row", "out_of_range", "empty", "other"
]
"""Where a club index that no accepted club holds points.

A row the table omits (`extended_row`, `unanchored_row`, `rejected_row`), a value at or past the
table's last row (`out_of_range`), the missing-reference value (`empty`), or anything else
(`other`), which only a save with no counted table bound can hold.
"""


@dataclass(frozen=True, slots=True)
class ClubRecordSpan:
    """Where one club record starts and ends, and where its own team ids end.

    Attributes:
        club_uid: Uid of the club the record holds.
        record_start: Offset of the record's first byte in `game_db`.
        record_end: Offset one past the record's last byte, which is where the next record
            starts, or where the club scan ended for the last record.
        team_list_end: Offset of the affiliated-team count byte, just past the club's own team
            ids; None when no team list parsed.
        table_bound: Whether the counted table established this record's exact bounds.
        youth_ratings: Academy coaching and youth recruitment codes when the table walked them.
        sponsor_count_at: The primary sponsor list count located by the counted table.
        training_stadium_ordinal: The stadium table ordinal of the stored training ground.
    """

    club_uid: int
    record_start: int
    record_end: int
    team_list_end: int | None
    table_bound: bool = False
    youth_ratings: tuple[int, int] | None = None
    sponsor_count_at: int | None = None
    training_stadium_ordinal: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class ClubIndex:
    """Every club in club index order, with the lookups other readers join through.

    One index is cached and shared by every reader of a save: never mutate its mappings.

    Attributes:
        clubs: Every accepted club, in ascending club index.
        uid_by_club_index: The club uid for each save-local club index. Index 0 is valid,
            and indexes are unique.
        club_by_uid: The club for each fmsave join key, including 0. Keys are unique.
        team_to_club: (club uid, slot) of the club record storing each team id. Team ids are
            exactly as stored, with no +1, unlike club indexes and uids. Each team id is
            stored by one club record in one slot.
        affiliate_team_to_club: (club uid, slot) of the club that fields each team another
            club record controls, for those teams only: the parent club, and the team's slot
            in the parent's team list, which follows the parent's own slots. A player
            registered with such a team is a player of the parent club.
        stats: What the club pass counted, for the club checks.
        game_db_bytes: The length of the `game_db` the index was read from.
        stub_team_ids: Team ordinals with validated stub-object headers and dates. This
            identifies their stored shape without assigning them a club.
        record_spans: The byte range of each club record and where its team ids end, for
            readers that work inside a club's own record. One span per accepted record, in
            record (file) order, which is not the club index order the clubs come in.
        omitted_table_rows: Why each counted-table row that gives no club was omitted, keyed
            by its club index. Empty when no counted table was bound.
        table_row_count: How many rows the counted table holds; None when none was bound.
        table_layout: The layout that walked the counted table, if one was bound.
    """

    clubs: tuple[Club, ...]
    uid_by_club_index: Mapping[int, int]
    club_by_uid: Mapping[int, Club]
    team_to_club: Mapping[int, tuple[int, int]]
    affiliate_team_to_club: Mapping[int, tuple[int, int]]
    stats: ClubStats
    game_db_bytes: int
    record_spans: tuple[ClubRecordSpan, ...] = field(repr=False)
    stub_team_ids: frozenset[int] = field(default=frozenset[int](), repr=False)
    omitted_table_rows: Mapping[int, OmittedRowKind] = field(
        default_factory=dict[int, OmittedRowKind], repr=False
    )
    table_row_count: int | None = field(default=None, repr=False)
    table_layout: ClubTableLayout | None = field(default=None, repr=False)

    def unresolved_reference(self, club_index: int) -> UnresolvedClubReference:
        """Where `club_index`, which no accepted club holds, points (see `UnresolvedClubReference`)."""
        if club_index == MISSING_REFERENCE:
            return "empty"
        omitted_kind = self.omitted_table_rows.get(club_index)
        if omitted_kind is not None:
            return _UNRESOLVED_BY_OMITTED_KIND[omitted_kind]
        if self.table_row_count is not None and club_index >= self.table_row_count:
            return "out_of_range"
        return "other"

    def __repr__(self) -> str:
        return f"<fmsave ClubIndex {len(self.clubs)} clubs, {len(self.team_to_club)} teams>"


_UNRESOLVED_BY_OMITTED_KIND: Mapping[OmittedRowKind, UnresolvedClubReference] = {
    "extended": "extended_row",
    "unanchored": "unanchored_row",
    "rejected": "rejected_row",
}


@dataclass(frozen=True, slots=True)
class _ClubRecord:
    """Validated club fields and optional bounds from the counted table."""

    record_start: int
    club_index: int
    uid: int
    nation_id: int | None
    fa_nation_id: int | None
    city_id: int | None
    name: str
    short_name: str
    additional_nation_missing: bool = False
    closing_header_at: int | None = None
    team_counts_start: int | None = None
    youth_ratings: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class _TeamList:
    """One club record's own team ids, then the ids of the teams it lists as affiliates.

    `affiliate_count_offset` is where the affiliated-team count byte sits, just past the club's
    own team ids, and is None when no list parsed.
    """

    team_ids: tuple[int, ...]
    affiliate_team_ids: tuple[int, ...]
    affiliate_count_offset: int | None
    gender: int | None
    training_stadium_ordinal: int | None = None


_NO_TEAM_LIST = _TeamList((), (), None, None)


@dataclass(frozen=True, slots=True)
class _AffiliateLinks:
    """What the affiliated-team lists link together, and what they counted.

    Attributes:
        teams_by_record: The affiliate teams of each club record, in record order, ready to
            follow that club's own teams.
        team_to_club: (parent club uid, slot in the parent's team list) per affiliate team.
        parent_by_club_uid: The controlling club of each club an affiliate team belongs to.
        lists: How many club records hold an affiliated-team list.
        listed: How many team ids those lists hold.
        linked: How many of those were linked to a controlling club.
    """

    teams_by_record: tuple[tuple[Team, ...], ...]
    team_to_club: Mapping[int, tuple[int, int]]
    parent_by_club_uid: Mapping[int, int]
    lists: int
    listed: int
    linked: int


def read_club_index(game_db: bytes, layouts: ClubLayouts, file_name: str) -> ClubIndex:
    """Read every club record, its team list and its status into a ClubIndex.

    Raises:
        ReaderCheckError: The counted table is missing on a full-size save, invalid, or
            ambiguous; no club record is accepted; a club uid or club index appears in two
            records; or a team id is listed twice (by one club or by two).
    """
    records, scan_end = _scan_club_records(game_db, layouts.records)
    (
        records,
        omitted_table_rows,
        table_row_count,
        teamless_without_main_nation,
        table_layout,
        status_search_start,
    ) = _bind_club_table(game_db, records, layouts, file_name)
    omitted_kinds = list(omitted_table_rows.values())
    if not records:
        raise layout_mismatch(file_name, "no club records found")
    _reject_repeated_club_keys(records, file_name)
    record_ends = [next_record.record_start for next_record in records[1:]]
    record_ends.append(scan_end)
    record_ends = [
        end if record.closing_header_at is None else record.closing_header_at
        for record, end in zip(records, record_ends, strict=True)
    ]
    team_lists = [
        _read_team_list(
            game_db,
            record.record_start,
            record_end,
            layouts.team_lists,
            counts_start=record.team_counts_start,
        )
        for record, record_end in zip(records, record_ends, strict=True)
    ]
    teams_by_record = [
        _teams_in_slot_order(record.uid, team_list.team_ids)
        for record, team_list in zip(records, team_lists, strict=True)
    ]
    team_to_club = _map_teams_to_clubs(records, teams_by_record, file_name)
    if layouts.team_table is not None and table_layout is not None:
        owner_indexes = {record.uid: record.club_index for record in records}
        metadata = read_team_metadata(
            game_db,
            status_search_start,
            {team_id: owner_indexes[uid] for team_id, (uid, _) in team_to_club.items()},
            layouts.team_table,
        )
        if metadata:
            teams_by_record = [
                tuple(
                    replace(
                        team,
                        team_type=metadata[team.team_id].team_type,
                        raw_max_age=metadata[team.team_id].raw_max_age,
                        name=metadata[team.team_id].name,
                        short_name=metadata[team.team_id].short_name,
                    )
                    for team in teams
                )
                for teams in teams_by_record
            ]
    affiliates = _link_affiliate_teams(records, team_lists, teams_by_record, team_to_club)
    index_order = sorted(range(len(records)), key=lambda position: records[position].club_index)
    statuses, normal_status_count, confirmed_status_count = _read_statuses(
        game_db,
        [records[position] for position in index_order],
        layouts.statuses,
        status_search_start,
    )
    unique_ids = _footer_unique_ids(game_db, records, record_ends, layouts.records)

    clubs: list[Club] = []
    uid_by_club_index: dict[int, int] = {}
    club_by_uid: dict[int, Club] = {}
    # A club's parent is any other club's uid, so its name is read from every record rather
    # than from the clubs built so far, which are only the ones ahead of this one in index order.
    name_by_uid = {record.uid: record.name for record in records}
    for position, (reputation, last_league_position) in zip(index_order, statuses, strict=True):
        record = records[position]
        parent_club_uid = affiliates.parent_by_club_uid.get(record.uid)
        club = Club(
            uid=record.uid,
            name=record.name,
            short_name=record.short_name,
            nation_id=record.nation_id,
            fa_nation_id=record.fa_nation_id,
            city_id=record.city_id,
            teams=teams_by_record[position] + affiliates.teams_by_record[position],
            parent_club_uid=parent_club_uid,
            parent_club_name=None if parent_club_uid is None else name_by_uid.get(parent_club_uid),
            reputation=reputation,
            last_league_position=last_league_position,
            unique_id=unique_ids[position],
            gender=(
                None
                if (gender := team_lists[position].gender) is None
                else CodedValue.from_raw(ClubGender, gender)
            ),
        )
        clubs.append(club)
        uid_by_club_index[record.club_index] = record.uid
        club_by_uid[record.uid] = club
    reputations = [reputation for reputation, _position in statuses if reputation is not None]
    stats = ClubStats(
        records=len(records),
        team_lists_found=sum(1 for teams in teams_by_record if teams),
        status_normal=normal_status_count,
        status_confirmed=confirmed_status_count,
        affiliate_lists=affiliates.lists,
        affiliate_refs=affiliates.listed,
        affiliate_refs_linked=affiliates.linked,
        reputation_found=len(reputations),
        reputations_median=median_low(reputations) if reputations else None,
        table_rows_extended=omitted_kinds.count("extended"),
        table_rows_unanchored=omitted_kinds.count("unanchored"),
        table_rows_rejected=omitted_kinds.count("rejected"),
        clubs_without_main_nation=sum(1 for record in records if record.nation_id is None),
        table_rows_teamless_without_main_nation=teamless_without_main_nation,
    )
    record_spans = tuple(
        ClubRecordSpan(
            club_uid=record.uid,
            record_start=record.record_start,
            record_end=record_end,
            team_list_end=team_list.affiliate_count_offset,
            table_bound=record.closing_header_at is not None,
            youth_ratings=record.youth_ratings,
            sponsor_count_at=record.team_counts_start,
            training_stadium_ordinal=team_list.training_stadium_ordinal,
        )
        for record, record_end, team_list in zip(records, record_ends, team_lists, strict=True)
    )
    return ClubIndex(
        clubs=tuple(clubs),
        uid_by_club_index=uid_by_club_index,
        club_by_uid=club_by_uid,
        team_to_club=team_to_club,
        affiliate_team_to_club=affiliates.team_to_club,
        stats=stats,
        game_db_bytes=len(game_db),
        stub_team_ids=read_stub_team_ids(game_db, layouts.statuses),
        record_spans=record_spans,
        omitted_table_rows=omitted_table_rows,
        table_row_count=table_row_count,
        table_layout=table_layout,
    )


def _footer_unique_ids(
    game_db: bytes,
    records: Sequence[_ClubRecord],
    record_ends: Sequence[int],
    layout: ClubRecordLayout,
) -> list[int | None]:
    """The database Unique ID of each record, in file order, read from the header after it.

    As with people, the next object's header closes this club's object: its club index and
    uid words hold this club's own stored club index and Unique ID. That header is the next
    accepted record's when its club index follows on from this one, and otherwise the first
    header the scan did not accept before it. The Unique ID counts only when the closing
    header's club index is this club's, so a header the shape search misses gives None rather
    than a neighbouring club's id.
    """
    read_uint32 = _UINT32.unpack_from
    buffer_length = len(game_db)
    accepted_starts = frozenset(record.record_start for record in records)
    accepted_club_indexes = frozenset(record.club_index for record in records)
    unique_ids: list[int | None] = []
    for position, (record, record_end) in enumerate(zip(records, record_ends, strict=True)):
        closing_at: int | None = (
            record_end if record.closing_header_at is None else record.closing_header_at
        )
        is_followed_on = (
            position + 1 < len(records)
            and records[position + 1].club_index == record.club_index + 1
        )
        if record.closing_header_at is None and not is_followed_on:
            unaccepted_starts = _unaccepted_record_starts(
                game_db,
                accepted_starts,
                accepted_club_indexes,
                record.record_start,
                record_end,
                layout,
            )
            closing_at = unaccepted_starts[0] if unaccepted_starts else None
        if (
            closing_at is None
            or closing_at + layout.uid_offset + _UINT32.size > buffer_length
            or read_uint32(game_db, closing_at + layout.club_index_offset)[0] != record.club_index
        ):
            unique_ids.append(None)
        else:
            unique_ids.append(read_uint32(game_db, closing_at + layout.uid_offset)[0])
    return unique_ids


def _find_counted_club_tables(
    game_db: bytes,
    records: list[_ClubRecord],
    record_layout: ClubRecordLayout,
    table_layout: ClubTableLayout,
) -> tuple[bool, list[tuple[ClubTableRecord, ...]]]:
    """Find candidate headers and keep complete walks that enclose the scanned records."""
    prefix_end = (
        records[0].record_start + record_layout.anchor_offset + len(record_layout.anchor)
        if records
        else len(game_db)
    )
    anchor_distance = record_layout.anchor_offset - record_layout.zero_byte_offset
    headers: set[int] = set()
    hit = game_db.find(record_layout.anchor, 0, prefix_end)
    while hit >= 0:
        for extra in (0, table_layout.extended_prefix_bytes):
            body = hit - anchor_distance - extra
            head = body - table_layout.header_bytes
            if head < 0 or game_db[head + _UINT32.size] != 0:
                continue
            variant = table_layout.extended_variant if extra else table_layout.ordinary_variant
            if game_db[body] != variant:
                continue
            row = club_record(game_db, body, table_layout)
            if row is None:
                continue
            count = _UINT32.unpack_from(game_db, head)[0]
            plausible_count = table_layout.count_range[0] <= count <= table_layout.count_range[1]
            closes_at_first_header = bool(records and row.footer_start == records[0].record_start)
            if (plausible_count or closes_at_first_header) and row.unique_id not in (
                0,
                MISSING_REFERENCE,
            ):
                headers.add(head)
        hit = game_db.find(record_layout.anchor, hit + 1, prefix_end)
    tables: list[tuple[ClubTableRecord, ...]] = []
    for head in sorted(headers):
        rows = walk_club_table(game_db, head, table_layout)
        if rows is None:
            continue
        table_end = rows[-1].footer_start + 3 * _UINT32.size
        if all(
            rows[0].body_start <= record.record_start + record_layout.zero_byte_offset < table_end
            for record in records
        ):
            tables.append(rows)
    return bool(headers), tables


def _bind_club_table(
    game_db: bytes, records: list[_ClubRecord], layouts: ClubLayouts, file_name: str
) -> tuple[
    list[_ClubRecord], dict[int, OmittedRowKind], int | None, int, ClubTableLayout | None, int
]:
    """Authenticate a counted table before admitting its initial club and footer bounds.

    Also return the omitted rows, declared row count, count of rejected teamless rows without a
    main nation, the layout that authenticated the table, and the end of the last footer.

    Only here, where the table frames the row, can a club with no main nation be admitted
    (see `_accepted_record`); it must also hold a team list. The record scan never admits one.
    """
    record_layout, table_layout = layouts.records, layouts.table
    has_header, tables = _find_counted_club_tables(game_db, records, record_layout, table_layout)
    if not tables and (fallback := layouts.fallback) is not None:
        fallback_has_header, tables = _find_counted_club_tables(
            game_db, records, record_layout, fallback.layout
        )
        has_header = has_header or fallback_has_header
        table_layout = fallback.layout
    if not has_header and not tables:
        if len(game_db) >= FULL_SAVE_MINIMUM_GAME_DB_BYTES:
            raise layout_mismatch(file_name, "no complete club table was found")
        return records, {}, None, 0, None, 0
    if len(tables) != 1:
        raise layout_mismatch(file_name, "club table framing is invalid or ambiguous")
    rows = tables[0]
    bounded: list[_ClubRecord] = []
    omitted: dict[int, OmittedRowKind] = {}
    teamless_without_main_nation = 0
    for ordinal, row in enumerate(rows):
        extra = (
            table_layout.extended_prefix_bytes
            if game_db[row.body_start] == table_layout.extended_variant
            else 0
        )
        start = row.body_start + extra - record_layout.zero_byte_offset
        if ordinal and extra:
            omitted[ordinal] = "extended"
            continue
        if ordinal and not game_db.startswith(
            record_layout.anchor, start + record_layout.anchor_offset
        ):
            omitted[ordinal] = "unanchored"
            continue
        uid = 0 if ordinal == 0 else rows[ordinal - 1].unique_id + 1
        record = _accepted_record(
            game_db,
            start,
            record_layout,
            row.footer_start,
            identity=(ordinal, uid),
            allow_missing_nations=ordinal != 0,
        )
        if record is not None and (
            record.nation_id is None
            or record.fa_nation_id is None
            or record.additional_nation_missing
        ):
            team_list = _read_team_list(
                game_db,
                start,
                row.footer_start,
                layouts.team_lists,
                counts_start=row.team_counts_start,
            )
            if record.nation_id is None and not team_list.team_ids:
                teamless_without_main_nation += 1
                record = None
            elif team_list is _NO_TEAM_LIST:
                record = None
        if record is None:
            if ordinal == 0:
                raise layout_mismatch(file_name, "the initial club has invalid fields")
            omitted[ordinal] = "rejected"
            continue
        bounded.append(
            replace(
                record,
                record_start=row.body_start if ordinal == 0 else start,
                closing_header_at=row.footer_start,
                team_counts_start=row.team_counts_start,
                youth_ratings=row.youth_ratings,
            )
        )
    return (
        bounded,
        omitted,
        len(rows),
        teamless_without_main_nation,
        table_layout,
        rows[-1].footer_start + 3 * _UINT32.size,
    )


def _reject_repeated_club_keys(records: Sequence[_ClubRecord], file_name: str) -> None:
    seen_uids: set[int] = set()
    seen_club_indexes: set[int] = set()
    for record in records:
        if record.uid in seen_uids:
            raise layout_mismatch(file_name, f"club uid {record.uid} appears in two club records")
        if record.club_index in seen_club_indexes:
            raise layout_mismatch(
                file_name, f"club index {record.club_index} appears in two club records"
            )
        seen_uids.add(record.uid)
        seen_club_indexes.add(record.club_index)


def _map_teams_to_clubs(
    records: Sequence[_ClubRecord],
    teams_by_record: Sequence[tuple[Team, ...]],
    file_name: str,
) -> dict[int, tuple[int, int]]:
    """Map each team id to (club uid, slot); club uids must already be unique."""
    team_to_club: dict[int, tuple[int, int]] = {}
    for record, teams in zip(records, teams_by_record, strict=True):
        for team in teams:
            claiming_club = team_to_club.get(team.team_id)
            if claiming_club is not None:
                repeat = "twice by one club" if claiming_club[0] == record.uid else "by two clubs"
                raise layout_mismatch(file_name, f"team id {team.team_id} is listed {repeat}")
            team_to_club[team.team_id] = (record.uid, team.slot)
    return team_to_club


def _scan_club_records(game_db: bytes, layout: ClubRecordLayout) -> tuple[list[_ClubRecord], int]:
    """Return the accepted records in file order and the offset that ends the last one."""
    buffer_length = len(game_db)
    find_anchor = game_db.find
    anchor = layout.anchor
    anchor_offset = layout.anchor_offset
    stop_gap_bytes = layout.stop_gap_bytes
    zero_byte_offset = layout.zero_byte_offset
    header_bytes = (
        max(
            layout.club_index_offset,
            layout.uid_offset,
            layout.uid_copy_offset,
            layout.nation_offset,
            layout.fa_nation_offset,
            layout.nation_copy_offset,
            layout.city_offset,
            layout.long_name_offset,
        )
        + _UINT32.size
    )
    records: list[_ClubRecord] = []
    last_accepted_start = 0
    anchor_hit = find_anchor(anchor, anchor_offset)
    while anchor_hit >= 0:
        record_start = anchor_hit - anchor_offset
        if records and record_start - last_accepted_start >= stop_gap_bytes:
            break
        if (
            record_start + header_bytes <= buffer_length
            and game_db[record_start + zero_byte_offset] == 0
        ):
            record = _accepted_record(game_db, record_start, layout, buffer_length)
            if record is not None:
                records.append(record)
                last_accepted_start = record_start
        anchor_hit = find_anchor(anchor, anchor_hit + 1)
    if not records:
        return records, buffer_length
    return records, min(last_accepted_start + stop_gap_bytes, buffer_length)


def _accepted_record(
    game_db: bytes,
    record_start: int,
    layout: ClubRecordLayout,
    buffer_length: int,
    *,
    identity: tuple[int, int] | None = None,
    allow_missing_nations: bool = False,
) -> _ClubRecord | None:
    """Check one candidate whose fixed header lies inside the buffer; None when it fails.

    A bounded row can store the missing-reference value in a nation field. If the main nation
    is missing, its stored uid must still equal its copy and the caller checks its team list.
    """
    read_uint32 = _UINT32.unpack_from
    lowest_nation_id, highest_nation_id = layout.nation_id_range
    stored_nation_id: int = read_uint32(game_db, record_start + layout.nation_offset)[0]
    main_nation_missing = allow_missing_nations and stored_nation_id == MISSING_REFERENCE
    if not main_nation_missing and not lowest_nation_id <= stored_nation_id <= highest_nation_id:
        return None
    additional_nation_id: int = read_uint32(game_db, record_start + layout.nation_copy_offset)[0]
    additional_nation_missing = allow_missing_nations and additional_nation_id == MISSING_REFERENCE
    if not additional_nation_missing and not (
        lowest_nation_id <= additional_nation_id <= highest_nation_id
    ):
        return None
    fa_nation_id: int = read_uint32(game_db, record_start + layout.fa_nation_offset)[0]
    fa_nation_missing = allow_missing_nations and fa_nation_id == MISSING_REFERENCE
    if not fa_nation_missing and not lowest_nation_id <= fa_nation_id <= highest_nation_id:
        return None
    if identity is None or main_nation_missing:
        stored_uid: int = read_uint32(game_db, record_start + layout.uid_offset)[0]
        if read_uint32(game_db, record_start + layout.uid_copy_offset)[0] != stored_uid:
            return None
        if identity is None:
            stored_club_index = read_uint32(game_db, record_start + layout.club_index_offset)[0]
            identity = (stored_club_index + 1, stored_uid + 1)
    names = _record_names(game_db, record_start, layout, buffer_length)
    if names is None:
        return None
    name, short_name = names
    stored_city_id: int = read_uint32(game_db, record_start + layout.city_offset)[0]
    return _ClubRecord(
        record_start=record_start,
        club_index=identity[0],
        uid=identity[1],
        nation_id=None if main_nation_missing else stored_nation_id,
        fa_nation_id=None if fa_nation_missing else fa_nation_id,
        city_id=None if stored_city_id == MISSING_REFERENCE else stored_city_id,
        name=name,
        short_name=short_name,
        additional_nation_missing=additional_nation_missing,
    )


def _record_names(
    game_db: bytes, record_start: int, layout: ClubRecordLayout, buffer_length: int
) -> tuple[str, str] | None:
    """The long and short name of a record, each 1 to `max_name_bytes` bytes of UTF-8."""
    read_uint32 = _UINT32.unpack_from
    max_name_bytes = layout.max_name_bytes
    long_name_length_at = record_start + layout.long_name_offset
    if long_name_length_at + _UINT32.size > buffer_length:
        return None
    long_name_length: int = read_uint32(game_db, long_name_length_at)[0]
    if not 1 <= long_name_length <= max_name_bytes:
        return None
    long_name_start = long_name_length_at + _UINT32.size
    short_name_length_at = long_name_start + long_name_length
    if short_name_length_at + _UINT32.size > buffer_length:
        return None
    short_name_length: int = read_uint32(game_db, short_name_length_at)[0]
    if not 1 <= short_name_length <= max_name_bytes:
        return None
    short_name_start = short_name_length_at + _UINT32.size
    short_name_end = short_name_start + short_name_length
    if short_name_end > buffer_length:
        return None
    try:
        name = game_db[long_name_start:short_name_length_at].decode("utf-8")
        short_name = game_db[short_name_start:short_name_end].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return name, short_name


def own_record_spans(
    game_db: bytes, club_index: ClubIndex, layout: ClubRecordLayout
) -> tuple[ClubRecordSpan, ...]:
    """Spans confined to each club's own data, for readers such as the finance locator.

    Authenticated table spans already end at their own footers. Legacy fragments instead
    end each span at the next accepted record, so an unaccepted record can lie inside it.
    Clip only those legacy spans at the first intervening record header.
    """
    spans = club_index.record_spans
    if all(span.table_bound for span in spans):
        return spans
    unaccepted_starts = _unaccepted_record_starts(
        game_db,
        frozenset(span.record_start for span in spans),
        frozenset(club_index.uid_by_club_index),
        spans[0].record_start,
        spans[-1].record_end,
        layout,
    )
    return tuple(
        span
        if span.table_bound
        else replace(
            span,
            record_end=_next_start_after(unaccepted_starts, span.record_start, span.record_end),
        )
        for span in spans
    )


@functools.cache
def _name_length_pattern(layout: ClubRecordLayout) -> re.Pattern[bytes]:
    """A u32 name length of 1 to `max_name_bytes`, as a header stores its long name's length.

    Matches never overlap, since each is a nonzero byte and three zeros, so a scan with this
    pattern visits every such length once.

    Raises:
        ValueError: `max_name_bytes` does not fit in the length's low byte.
    """
    if not 1 <= layout.max_name_bytes <= 0xFF:
        raise ValueError(f"max_name_bytes {layout.max_name_bytes} must be 1 to 255")
    highest_length = re.escape(bytes((layout.max_name_bytes,)))
    return re.compile(b"[\\x01-%b]\\x00\\x00\\x00" % highest_length)


def _unaccepted_record_starts(
    game_db: bytes,
    accepted_starts: frozenset[int],
    accepted_club_indexes: frozenset[int],
    first_start: int,
    scan_end: int,
    layout: ClubRecordLayout,
) -> list[int]:
    """The starts of the club records the scan did not accept, after `first_start` and before
    `scan_end`, in file order.

    These headers are told by shape alone: the zero byte, then a long and a short name, each
    length-prefixed and 1 to `max_name_bytes` bytes of printable UTF-8. No nation, anchor or
    uid copy is checked, since those are what the scan rejects these records for: clubs playing
    in another nation's league, clubs with no nation, and clubs created during a career. A
    header naming a club index an accepted record holds is not a record of its own.
    """
    buffer_length = len(game_db)
    long_name_offset = layout.long_name_offset
    zero_byte_offset = layout.zero_byte_offset
    search_end = min(scan_end + long_name_offset + _UINT32.size, buffer_length)
    starts: list[int] = []
    for match in _name_length_pattern(layout).finditer(
        game_db, first_start + 1 + long_name_offset, search_end
    ):
        record_start = match.start() - long_name_offset
        if record_start >= scan_end:
            break
        if game_db[record_start + zero_byte_offset] != 0 or record_start in accepted_starts:
            continue
        stored_club_index: int = _UINT32.unpack_from(
            game_db, record_start + layout.club_index_offset
        )[0]
        if stored_club_index + 1 in accepted_club_indexes:
            continue
        names = _record_names(game_db, record_start, layout, buffer_length)
        if names is None or not all(name.isprintable() for name in names):
            continue
        starts.append(record_start)
    return starts


def _next_start_after(starts: Sequence[int], offset: int, default: int) -> int:
    """The first of the sorted `starts` past `offset` when it comes before `default`."""
    position = bisect.bisect_right(starts, offset)
    return min(starts[position], default) if position < len(starts) else default


def _read_team_list(
    game_db: bytes,
    record_start: int,
    record_end: int,
    layout: TeamListLayout,
    *,
    counts_start: int | None = None,
) -> _TeamList:
    """Parse the record's team list from its date anchor, then from each float anchor."""
    if counts_start is not None:
        return (
            _parse_team_list(
                game_db,
                counts_start - layout.counts_offset,
                record_end,
                layout,
                training_stadium_offset=layout.training_stadium_offset_from_team_count,
            )
            or _NO_TEAM_LIST
        )
    triple_at = game_db.find(layout.null_date_triple, record_start, record_end)
    if triple_at >= 0:
        team_list = _parse_team_list(game_db, triple_at, record_end, layout)
        if team_list is not None:
            return team_list
    float_anchor = layout.float_anchor
    float_hit = game_db.find(
        float_anchor, record_start + layout.minimum_float_anchor_record_offset, record_end
    )
    while float_hit >= 0:
        team_list_start = float_hit - layout.float_anchor_offset
        team_list = _parse_team_list(game_db, team_list_start, record_end, layout)
        if team_list is not None:
            return team_list
        float_hit = game_db.find(float_anchor, float_hit + 1, record_end)
    return _NO_TEAM_LIST


def _teams_in_slot_order(club_uid: int, team_ids: tuple[int, ...]) -> tuple[Team, ...]:
    return tuple(
        Team(team_id=team_id, slot=slot, club_uid=club_uid, is_affiliate=False)
        for slot, team_id in enumerate(team_ids)
    )


def _link_affiliate_teams(
    records: Sequence[_ClubRecord],
    team_lists: Sequence[_TeamList],
    teams_by_record: Sequence[tuple[Team, ...]],
    team_to_club: Mapping[int, tuple[int, int]],
) -> _AffiliateLinks:
    """Link each club record's affiliated-team list to the clubs that store those teams.

    An id counts as linked only when it names a team of another club that no earlier list has
    claimed, so a stray count byte after a team list cannot invent an affiliate. An id that
    does not is left out and stays in the listed count, where the club checks can see it; the
    ids that do link keep their order and follow the controlling club's own slots.
    """
    own_teams_by_club = {
        record.uid: teams for record, teams in zip(records, teams_by_record, strict=True)
    }
    teams_by_affiliate_record: list[tuple[Team, ...]] = []
    affiliate_team_to_club: dict[int, tuple[int, int]] = {}
    parent_by_club_uid: dict[int, int] = {}
    list_count = 0
    listed_count = 0
    linked_count = 0
    for record, team_list, own_teams in zip(records, team_lists, teams_by_record, strict=True):
        affiliate_team_ids = team_list.affiliate_team_ids
        listed_count += len(affiliate_team_ids)
        if affiliate_team_ids:
            list_count += 1
        affiliate_teams: list[Team] = []
        for team_id in affiliate_team_ids:
            storing_club = team_to_club.get(team_id)
            if (
                storing_club is None
                or storing_club[0] == record.uid
                or team_id in affiliate_team_to_club
                or any(listed_team.team_id == team_id for listed_team in affiliate_teams)
            ):
                continue
            affiliate_teams.append(
                replace(
                    own_teams_by_club[storing_club[0]][storing_club[1]],
                    slot=len(own_teams) + len(affiliate_teams),
                    is_affiliate=True,
                )
            )
        for affiliate_team in affiliate_teams:
            affiliate_team_to_club[affiliate_team.team_id] = (record.uid, affiliate_team.slot)
            parent_by_club_uid.setdefault(affiliate_team.club_uid, record.uid)
        linked_count += len(affiliate_teams)
        teams_by_affiliate_record.append(tuple(affiliate_teams))
    return _AffiliateLinks(
        teams_by_record=tuple(teams_by_affiliate_record),
        team_to_club=affiliate_team_to_club,
        parent_by_club_uid=parent_by_club_uid,
        lists=list_count,
        listed=listed_count,
        linked=linked_count,
    )


def _parse_affiliate_team_ids(
    game_db: bytes, count_offset: int, record_end: int, layout: TeamListLayout
) -> tuple[int, ...]:
    """The ids of the affiliated-team list that follows a club's own team ids.

    Empty when the count is outside `affiliate_count_range`, the list does not fit inside the
    record, or an id lies outside `team_id_range`.
    """
    if count_offset >= record_end:
        return ()
    affiliate_count = game_db[count_offset]
    lowest_count, highest_count = layout.affiliate_count_range
    if not lowest_count <= affiliate_count <= highest_count or affiliate_count == 0:
        return ()
    affiliate_ids_struct = _team_ids_struct(affiliate_count)
    affiliate_ids_start = count_offset + 1
    if affiliate_ids_start + affiliate_ids_struct.size > record_end:
        return ()
    affiliate_team_ids: tuple[int, ...] = affiliate_ids_struct.unpack_from(
        game_db, affiliate_ids_start
    )
    lowest_team_id, highest_team_id = layout.team_id_range
    for team_id in affiliate_team_ids:
        if not lowest_team_id <= team_id <= highest_team_id:
            return ()
    return affiliate_team_ids


def _parse_team_list(
    game_db: bytes,
    team_list_start: int,
    record_end: int,
    layout: TeamListLayout,
    *,
    training_stadium_offset: int = 0,
) -> _TeamList | None:
    """Read the team ids of a list starting at team_list_start; None when it does not fit."""
    cursor = team_list_start + layout.counts_offset
    for entry_bytes, lead_byte in (
        (layout.first_entry_bytes, layout.first_entry_lead_byte),
        (layout.second_entry_bytes, layout.second_entry_lead_byte),
    ):
        if cursor >= record_end:
            return None
        entries_start = cursor + 1
        entries_end = entries_start + game_db[cursor] * entry_bytes
        if entries_end > record_end:
            return None
        for entry_start in range(entries_start, entries_end, entry_bytes):
            if game_db[entry_start] != lead_byte:
                return None
        cursor = entries_end
    team_count_at = cursor + layout.filler_bytes
    if team_count_at >= record_end:
        return None
    team_count = game_db[team_count_at]
    lowest_team_count, highest_team_count = layout.team_count_range
    if not lowest_team_count <= team_count <= highest_team_count:
        return None
    team_ids_struct = _team_ids_struct(team_count)
    team_ids_start = team_count_at + 1
    if team_ids_start + team_ids_struct.size > record_end:
        return None
    team_ids: tuple[int, ...] = team_ids_struct.unpack_from(game_db, team_ids_start)
    lowest_team_id, highest_team_id = layout.team_id_range
    for team_id in team_ids:
        if not lowest_team_id <= team_id <= highest_team_id:
            return None
    affiliate_count_offset = team_ids_start + team_ids_struct.size
    gender_at = team_count_at + layout.gender_offset_from_team_count
    gender = game_db[gender_at] if team_list_start <= gender_at < record_end else None
    training_stadium_ordinal = None
    if training_stadium_offset:
        offset = team_count_at + training_stadium_offset
        if cursor <= offset and offset + _UINT32.size <= team_count_at:
            selector = _UINT32.unpack_from(game_db, offset)[0]
            if selector not in (0, MISSING_REFERENCE):
                training_stadium_ordinal = selector - 1
    return _TeamList(
        team_ids,
        _parse_affiliate_team_ids(game_db, affiliate_count_offset, record_end, layout),
        affiliate_count_offset,
        gender,
        training_stadium_ordinal,
    )


def _read_statuses(
    game_db: bytes,
    records_in_index_order: Sequence[_ClubRecord],
    layout: ClubStatusLayout,
    search_start: int,
) -> tuple[list[tuple[int | None, int | None]], int, int]:
    """Walk the status table once, in club index order.

    Returns the (reputation, position) pair of every club, the number of normal status records
    accepted, and how many of those the stored club index before the record confirms.

    Start beyond the counted club bodies so a club header cannot anchor the status walk.
    Until a hit is accepted each search runs to the end of the buffer, and the walk gives up
    after `maximum_leading_misses` clubs in a row miss. After that, a hit must start at most
    `search_window_bytes` past the cursor.
    """
    buffer_length = len(game_db)
    find_uid_pair = game_db.find
    pack_uid_pair = _UINT32_PAIR.pack
    read_uint32 = _UINT32.unpack_from
    ordinal_offset = layout.ordinal_offset
    ordinal_limit = layout.ordinal_limit
    kind_offset = layout.kind_offset
    normal_kind = layout.normal_kind
    accepted_kinds = (normal_kind, layout.stub_kind)
    window_span = layout.search_window_bytes + _UINT32_PAIR.size
    startswith = game_db.startswith
    confirmation_offset = layout.confirmation_offset
    confirmation_zero_bytes = bytes(layout.confirmation_zero_bytes)
    statuses: list[tuple[int | None, int | None]] = []
    normal_status_count = 0
    confirmed_status_count = 0
    cursor = search_start
    previous_ordinal = -1
    found_first_status = False
    leading_misses = 0
    for record in records_in_index_order:
        if record.club_index == 0:
            statuses.append(_NO_STATUS)
            continue
        stored_uid = record.uid - 1
        uid_pair = pack_uid_pair(stored_uid, stored_uid)
        search_end = cursor + window_span if found_first_status else buffer_length
        status = _NO_STATUS
        accepted = False
        status_hit = find_uid_pair(uid_pair, cursor, search_end)
        while status_hit >= 0:
            ordinal_at = status_hit + ordinal_offset
            kind_at = status_hit + kind_offset
            if (
                0 <= ordinal_at
                and ordinal_at + _UINT32.size <= buffer_length
                and kind_at < buffer_length
            ):
                ordinal: int = read_uint32(game_db, ordinal_at)[0]
                kind = game_db[kind_at]
                if previous_ordinal < ordinal < ordinal_limit and kind in accepted_kinds:
                    accepted = True
                    previous_ordinal = ordinal
                    cursor = kind_at
                    if kind == normal_kind:
                        status = _normal_status(game_db, status_hit, layout)
                        normal_status_count += 1
                        confirmation_at = status_hit + confirmation_offset
                        if (
                            confirmation_at >= 0
                            and read_uint32(game_db, confirmation_at)[0] == record.club_index - 1
                            and startswith(confirmation_zero_bytes, confirmation_at + _UINT32.size)
                        ):
                            confirmed_status_count += 1
                    break
            status_hit = find_uid_pair(uid_pair, status_hit + 1, search_end)
        statuses.append(status)
        if accepted:
            found_first_status = True
        elif not found_first_status:
            leading_misses += 1
            if leading_misses >= layout.maximum_leading_misses:
                break
    statuses.extend([_NO_STATUS] * (len(records_in_index_order) - len(statuses)))
    return statuses, normal_status_count, confirmed_status_count


def _normal_status(
    game_db: bytes, status_hit: int, layout: ClubStatusLayout
) -> tuple[int | None, int | None]:
    """Read (reputation, last league position) from a normal status record."""
    buffer_length = len(game_db)
    position_at = status_hit + layout.position_offset
    last_league_position = game_db[position_at] if position_at < buffer_length else None
    reputation_at = status_hit + layout.reputation_offset
    reputation: int | None = None
    if reputation_at + _UINT16.size <= buffer_length:
        stored_reputation: int = _UINT16.unpack_from(game_db, reputation_at)[0]
        lowest_reputation, highest_reputation = layout.reputation_range
        if lowest_reputation <= stored_reputation <= highest_reputation:
            reputation = stored_reputation
    return reputation, last_league_position


@functools.cache
def _stub_team_pattern(layout: ClubStatusLayout) -> re.Pattern[bytes]:
    """The zero header, ordinal and two identifiers in a stub-team object."""
    return re.compile(
        bytes(layout.confirmation_zero_bytes) + b"(.{12})" + re.escape(bytes((layout.stub_kind,))),
        re.DOTALL,
    )


def read_stub_team_ids(game_db: bytes, layout: ClubStatusLayout) -> frozenset[int]:
    """Identify stub-team references without assigning them a club.

    Both identifier words must be present, but need not be equal. Three stored dates
    validate the body independently of the header. Duplicate ordinals are ambiguous and
    remain unresolved rather than being exempted from the fixture join check.
    """
    found: set[int] = set()
    ambiguous: set[int] = set()
    null_date = struct.pack("<HH", 1, 1900)
    for match in _stub_team_pattern(layout).finditer(game_db):
        ordinal, uid, secondary_uid = struct.unpack("<III", match.group(1))
        if not 0 < ordinal < layout.ordinal_limit or uid in (0, MISSING_REFERENCE):
            continue
        if secondary_uid in (0, MISSING_REFERENCE):
            continue
        dates_at = match.end()
        if dates_at + 12 > len(game_db):
            continue
        if any(
            game_db[offset : offset + 4] != null_date and decode_date(game_db, offset) is None
            for offset in range(dates_at, dates_at + 12, 4)
        ):
            continue
        if ordinal in found:
            ambiguous.add(ordinal)
        found.add(ordinal)
    return frozenset(found - ambiguous)
