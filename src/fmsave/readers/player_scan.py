"""Locating player records in `game_db`: the marker and completeness scans, and acceptance.

Player records are found by two scans: a fast marker anchor, and a slower completeness pass
over the region after the name pools that catches records the anchor scan misses. Results
from both passes are merged in ascending record-offset order into a private index,
`PlayerRecords`. `readers/players.py` decodes the records this module locates; it imports
from here, never the other way around.
"""

from __future__ import annotations

import functools
import re
import struct
from array import array
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from fmsave._errors import CorruptSaveError
from fmsave._layouts import PlayerRecordLayout
from fmsave.readers._common import (
    MISSING_REFERENCE,
    build_gap_padded_struct,
    layout_mismatch,
    section_label,
)

RECORD_OFFSET_TYPECODE = "Q"
PINDEX_TYPECODE = "I"
UID_TYPECODE = "I"
PLAYER_RECORDS_CACHE_KEY = "player_records"
_FLAG_CHUNK_BYTES = 1 << 20

type _Candidate = tuple[int, int, int]  # (record_offset, pindex, uid)


def _record_overrun(file_name: str) -> CorruptSaveError:
    return CorruptSaveError(
        f"{section_label(file_name)}: a player record runs past the end of the section"
    )


@dataclass(frozen=True, slots=True, repr=False)
class PlayerRecords:
    """Every accepted player record's offset, pindex and uid, in ascending record offset.

    Never mutate the mappings: this index is cached and shared by every reader of a save.

    Attributes:
        record_offsets: Each record's start offset in `game_db`, ascending.
        pindexes: Each record's pindex, aligned with record_offsets.
        uids: Each record's uid, aligned with record_offsets.
        markerless_count: How many records were found only by the completeness pass.
        position_by_pindex: Position in the arrays for each unambiguous player's pindex.
        position_by_uid: Position in the arrays for each unambiguous player's uid.
        ambiguous_positions: Positions of all records sharing a uid. These offsets still
            bound their neighbors' records.
        ambiguous_pindexes: Pindexes of the ambiguous records, for membership tests.
        layout: The layout the scan used, for building a PlayerDecoder.
    """

    record_offsets: array[int]
    pindexes: array[int]
    uids: array[int]
    markerless_count: int
    position_by_pindex: Mapping[int, int]
    position_by_uid: Mapping[int, int]
    layout: PlayerRecordLayout
    ambiguous_positions: frozenset[int] = frozenset()
    ambiguous_pindexes: frozenset[int] = frozenset()

    def __repr__(self) -> str:
        return f"<fmsave PlayerRecords {len(self.record_offsets)} records>"


def locate_player_records(
    game_db: bytes, name_pools_end: int, layout: PlayerRecordLayout, file_name: str
) -> PlayerRecords:
    """Scan `game_db` for player records with both the marker and completeness passes.

    Raises:
        ReaderCheckError: No player records were found, or a pindex appears in two records.
        CorruptSaveError: An accepted record runs past the end of `game_db`.
    """
    uid_layout = _uid_layout(layout)
    header_layout = build_header_layout(layout)
    pattern = _completeness_pattern(
        layout.rating_range,
        layout.ratings_count,
        _scan_attribute_range(layout),
        layout.attribute_count,
    )
    marker_candidates = _scan_marker_candidates(
        game_db, layout, uid_layout, header_layout, pattern, file_name
    )
    marker_offsets = {candidate[0] for candidate in marker_candidates}
    completeness_candidates = _scan_completeness_candidates(
        game_db,
        name_pools_end,
        layout,
        uid_layout,
        header_layout,
        pattern,
        marker_offsets,
        file_name,
    )
    merged = marker_candidates + completeness_candidates
    merged.sort(key=lambda candidate: candidate[0])
    if not merged:
        raise layout_mismatch(file_name, "no player records found")
    duplicate_uids = _find_duplicate_uids(merged, file_name)
    record_offsets = array(RECORD_OFFSET_TYPECODE, (candidate[0] for candidate in merged))
    pindexes = array(PINDEX_TYPECODE, (candidate[1] for candidate in merged))
    uids = array(UID_TYPECODE, (candidate[2] for candidate in merged))
    ambiguous_positions: frozenset[int] = (
        frozenset(position for position, uid in enumerate(uids) if uid in duplicate_uids)
        if duplicate_uids
        else frozenset()
    )
    position_by_pindex = {
        pindex: position
        for position, pindex in enumerate(pindexes)
        if position not in ambiguous_positions
    }
    position_by_uid = {
        uid: position for position, uid in enumerate(uids) if position not in ambiguous_positions
    }
    return PlayerRecords(
        record_offsets=record_offsets,
        pindexes=pindexes,
        uids=uids,
        markerless_count=sum(uid not in duplicate_uids for _, _, uid in completeness_candidates),
        position_by_pindex=position_by_pindex,
        position_by_uid=position_by_uid,
        layout=layout,
        ambiguous_positions=ambiguous_positions,
        ambiguous_pindexes=frozenset(pindexes[position] for position in ambiguous_positions),
    )


def window_end(records: PlayerRecords, position: int, game_db_length: int) -> int:
    """The offset ending the window of the record at position: the next record's start, or
    the length of `game_db` for the last record.
    """
    next_position = position + 1
    if next_position < len(records.record_offsets):
        return records.record_offsets[next_position]
    return game_db_length


_CLOSING_HEADER = struct.Struct("<III")
_LAST_PERSON_ID = 0xFFFFFFFF
_STAFF_OBJECT_KIND = 1
_COMPACT_PERSON_OBJECT_KIND = 0x10
_COMPACT_PERSON_OBJECT_BYTES = 30


class ClosingPersonHeader(NamedTuple):
    """A database Unique ID and the closing offset when it can bound other reads."""

    offset: int | None
    uid: int


def closing_person_header(
    game_db: bytes,
    person_id: int,
    search_start: int,
    search_end: int,
    uid_floor: int,
    uid_ceiling: int | None,
    *,
    allocated_uid_minimum: int,
    next_header_offset: int | None = None,
) -> ClosingPersonHeader | None:
    """Find the database Unique ID from the header closing this person, or return None.

    Look for `person_id + 1` starting in `[search_start, search_end)`, followed by a
    non-reserved UID repeated twice. Prefer a unique match within the neighboring UID
    bounds. Career-generated people can appear out of UID order, so when no match falls
    within the bounds, recover a sole out-of-order allocated UID. Also recover a sole
    database UID after an allocated opening UID when the sole match is the known next
    person's header. Leave the offset unset for these fallback matches.
    """
    if person_id >= _LAST_PERSON_ID:
        return None
    needle = struct.pack("<I", person_id + 1)
    last_start = len(game_db) - _CLOSING_HEADER.size
    find = game_db.find
    bounded: ClosingPersonHeader | None = None
    candidate_uid = 0
    candidate_offset = -1
    candidate_count = 0
    hit = find(needle, search_start, search_end)
    while 0 <= hit <= last_start:
        _, uid, uid_copy = _CLOSING_HEADER.unpack_from(game_db, hit)
        if uid == uid_copy and uid not in (0, MISSING_REFERENCE):
            candidate_uid = uid
            candidate_offset = hit
            candidate_count += 1
            if uid > uid_floor and (uid_ceiling is None or uid <= uid_ceiling):
                if bounded is not None:
                    return None
                bounded = ClosingPersonHeader(hit, uid)
        hit = find(needle, hit + 1, search_end)
    if bounded is not None:
        return bounded
    if (
        candidate_count == 1
        and candidate_uid != uid_floor
        and (
            candidate_uid >= allocated_uid_minimum
            or (
                uid_floor >= allocated_uid_minimum
                and candidate_offset == next_header_offset
                and candidate_uid == uid_ceiling
            )
        )
    ):
        return ClosingPersonHeader(None, candidate_uid)
    return None


def unordered_person_boundary(
    game_db: bytes,
    person_id: int,
    search_start: int,
    search_end: int,
    opening_uid: int,
    layout: PlayerRecordLayout,
) -> int | None:
    """The sole next-person header when supported by its object framing."""
    header = closing_person_header(
        game_db,
        person_id,
        search_start,
        search_end,
        0,
        None,
        allocated_uid_minimum=layout.allocated_uid_minimum,
    )
    if header is None or header.offset is None or header.uid == opening_uid:
        return None
    kind_at = header.offset + _CLOSING_HEADER.size
    if kind_at >= search_end:
        return None
    kind = game_db[kind_at]
    if kind == _STAFF_OBJECT_KIND:
        return header.offset
    if kind != _COMPACT_PERSON_OBJECT_KIND:
        return None
    # Confirm the compact object with the following person's sequential header.
    following = header.offset + _COMPACT_PERSON_OBJECT_BYTES
    following_kind_at = following + _CLOSING_HEADER.size
    if following_kind_at >= search_end:
        return None
    next_id, uid, uid_copy = _CLOSING_HEADER.unpack_from(game_db, following)
    if (
        next_id != person_id + 2
        or uid != uid_copy
        or uid in (0, MISSING_REFERENCE, header.uid, opening_uid)
    ):
        return None
    following_kind = game_db[following_kind_at]
    next_player_header = search_end + layout.pindex_offset if search_end < len(game_db) else None
    if following_kind in layout.player_kinds:
        return header.offset if following == next_player_header else None
    if following_kind != _STAFF_OBJECT_KIND:
        return None
    if next_player_header is not None:
        if following_kind_at >= next_player_header:
            return None
        next_player_id = _CLOSING_HEADER.unpack_from(game_db, next_player_header)[0]
        if next_player_id in (person_id + 1, next_id):
            return None
    # A staff header must be unique in the rest of this window, including the
    # known next player's header so a duplicate person index cannot confirm it.
    confirmation = closing_person_header(
        game_db,
        person_id + 1,
        kind_at + 1,
        search_end,
        0,
        None,
        allocated_uid_minimum=layout.allocated_uid_minimum,
    )
    return header.offset if confirmation == ClosingPersonHeader(following, uid) else None


def closing_unique_id(
    game_db: bytes,
    person_id: int,
    search_start: int,
    search_end: int,
    uid_floor: int,
    uid_ceiling: int | None,
    *,
    allocated_uid_minimum: int,
) -> int | None:
    """The database Unique ID from the unique validated closing-person header, or None."""
    closing = closing_person_header(
        game_db,
        person_id,
        search_start,
        search_end,
        uid_floor,
        uid_ceiling,
        allocated_uid_minimum=allocated_uid_minimum,
    )
    return None if closing is None else closing.uid


def _find_duplicate_uids(candidates: Sequence[_Candidate], file_name: str) -> set[int]:
    seen_pindexes: set[int] = set()
    seen_uids: set[int] = set()
    duplicate_uids: set[int] = set()
    for _, pindex, uid in candidates:
        if pindex in seen_pindexes:
            raise layout_mismatch(file_name, f"pindex {pindex} appears in two player records")
        if uid in seen_uids:
            duplicate_uids.add(uid)
        seen_pindexes.add(pindex)
        seen_uids.add(uid)
    return duplicate_uids


def _scan_marker_candidates(
    game_db: bytes,
    layout: PlayerRecordLayout,
    uid_layout: _UidLayout,
    header_layout: HeaderLayout,
    pattern: re.Pattern[bytes],
    file_name: str,
) -> list[_Candidate]:
    """Every record found by the marker anchor, in the order the anchor is found."""
    buffer_length = len(game_db)
    find_marker = game_db.find
    marker = layout.marker
    marker_offset = layout.marker_offset
    decode_extent = layout.decode_extent
    candidates: list[_Candidate] = []
    marker_hit = find_marker(marker, 0)
    while marker_hit >= 0:
        record_offset = marker_hit - marker_offset
        accepted = _accept_candidate(
            game_db,
            record_offset,
            layout,
            buffer_length,
            uid_layout,
            header_layout,
            pattern,
            check_pattern=True,
        )
        if accepted is not None:
            if record_offset + decode_extent > buffer_length:
                raise _record_overrun(file_name)
            candidates.append((record_offset, *accepted))
        marker_hit = find_marker(marker, marker_hit + 1)
    return candidates


def _scan_completeness_candidates(
    game_db: bytes,
    name_pools_end: int,
    layout: PlayerRecordLayout,
    uid_layout: _UidLayout,
    header_layout: HeaderLayout,
    pattern: re.Pattern[bytes],
    marker_offsets: set[int],
    file_name: str,
) -> list[_Candidate]:
    """Every record found by the 69-byte ratings-then-attributes pattern, offset ascending.

    Uses `_flagged_runs` to bound the exact pattern search to the (rare) stretches of bytes
    that could possibly hold a match, instead of scanning the whole post-name-pools region.
    """
    buffer_length = len(game_db)
    decode_extent = layout.decode_extent
    ratings_offset = layout.ratings_offset
    minimum_run_length = layout.ratings_count + layout.attribute_count
    candidates: list[_Candidate] = []
    for run_start, run_end in _flagged_runs(
        game_db,
        name_pools_end,
        layout.rating_range,
        _scan_attribute_range(layout),
        minimum_run_length,
    ):
        for match in pattern.finditer(game_db, run_start, run_end):
            record_offset = match.start() - ratings_offset
            if record_offset in marker_offsets:
                continue
            accepted = _accept_candidate(
                game_db,
                record_offset,
                layout,
                buffer_length,
                uid_layout,
                header_layout,
                pattern,
                check_pattern=False,
            )
            if accepted is not None:
                if record_offset + decode_extent > buffer_length:
                    raise _record_overrun(file_name)
                candidates.append((record_offset, *accepted))
    return candidates


def _flagged_runs(
    buffer: bytes,
    start: int,
    rating_range: tuple[int, int],
    attribute_range: tuple[int, int],
    minimum_run_length: int,
) -> Iterator[tuple[int, int]]:
    """Yield (run_start, run_end) for each maximal run, at or after start, of at least
    minimum_run_length consecutive bytes that lie in the hull of the two ranges: the smallest
    single range containing both, and so a superset of each regex byte class.

    Translate bounded chunks into flags, 1 inside the hull and 0 outside it. A search for
    minimum_run_length consecutive ones finds the start of the next qualifying run. Keep the
    absolute start of a run that reaches a chunk boundary, even if it is still too short.
    Every exact completeness-pattern match lies wholly inside one of the resulting runs.
    """
    buffer_length = len(buffer)
    if start < 0:
        start = max(0, buffer_length + start)
    table = _flag_table(rating_range, attribute_range)
    run_needle = _run_needle(minimum_run_length)
    open_run_start: int | None = None
    for chunk_start in range(start, buffer_length, _FLAG_CHUNK_BYTES):
        flags = buffer[chunk_start : chunk_start + _FLAG_CHUNK_BYTES].translate(table)
        position = 0
        if open_run_start is not None:
            run_end = flags.find(b"\x00")
            if run_end < 0:
                continue
            absolute_end = chunk_start + run_end
            if absolute_end - open_run_start >= minimum_run_length:
                yield open_run_start, absolute_end
            open_run_start = None
            position = run_end + 1
        while position < len(flags):
            run_start = flags.find(run_needle, position)
            if run_start < 0:
                if flags[-1]:
                    open_run_start = chunk_start + flags.rfind(b"\x00") + 1
                break
            run_end = flags.find(b"\x00", run_start + minimum_run_length)
            if run_end < 0:
                open_run_start = chunk_start + run_start
                break
            yield chunk_start + run_start, chunk_start + run_end
            position = run_end + 1
    if open_run_start is not None and buffer_length - open_run_start >= minimum_run_length:
        yield open_run_start, buffer_length


@functools.cache
def _flag_table(rating_range: tuple[int, int], attribute_range: tuple[int, int]) -> bytes:
    """256-byte translate table: 1 inside the hull of the two ranges, 0 outside it."""
    lowest = min(rating_range[0], attribute_range[0])
    highest = max(rating_range[1], attribute_range[1])
    return bytes(1 if lowest <= value <= highest else 0 for value in range(256))


@functools.cache
def _run_needle(minimum_run_length: int) -> bytes:
    return b"\x01" * minimum_run_length


def _accept_candidate(
    game_db: bytes,
    record_offset: int,
    layout: PlayerRecordLayout,
    buffer_length: int,
    uid_layout: _UidLayout,
    header_layout: HeaderLayout,
    pattern: re.Pattern[bytes],
    *,
    check_pattern: bool,
) -> tuple[int, int] | None:
    """Check one candidate; return (pindex, uid) when every acceptance check holds, else None.

    check_pattern is False for a completeness-pass candidate, whose ratings and attribute
    bytes the regex has already validated at this exact position. Identity checks run first
    from their own small struct; allocated headers with a distinct second identity word also
    require the player object kind. The wider header and full attribute checks still apply.
    """
    header_absolute_start = record_offset + header_layout.start_offset
    accept_checks_end = record_offset + max(
        layout.attributes_offset + layout.attribute_count, layout.object_kind_offset + 1
    )
    if (
        header_absolute_start < 0
        or record_offset + layout.object_kind_offset < 0
        or accept_checks_end > buffer_length
    ):
        return None
    uid_values = uid_layout.struct_object.unpack_from(
        game_db, record_offset + uid_layout.start_offset
    )
    uid: int = uid_values[uid_layout.uid_index]
    uid_copy: int = uid_values[uid_layout.uid_copy_index]
    if uid in (0, MISSING_REFERENCE) or uid_copy in (0, MISSING_REFERENCE):
        return None
    if uid != uid_copy and (
        uid < layout.allocated_uid_minimum
        or game_db[record_offset + layout.object_kind_offset] not in layout.player_kinds
    ):
        return None
    header_values = header_layout.struct_object.unpack_from(game_db, header_absolute_start)
    current_ability: int = header_values[header_layout.current_ability_index]
    lowest_ability, highest_ability = layout.current_ability_range
    potential_ability: int = header_values[header_layout.potential_ability_index]
    lowest_potential, highest_potential = layout.potential_ability_range
    raw_attributes = game_db[
        record_offset + layout.attributes_offset : record_offset
        + layout.attributes_offset
        + layout.attribute_count
    ]
    needs_edited_ranges = (
        current_ability > highest_ability
        or potential_ability > highest_potential
        or max(raw_attributes) > layout.attribute_range[1]
    )
    if needs_edited_ranges:
        if (
            layout.edited_ability_maximum is None
            or layout.edited_attribute_maximum is None
            or uid != uid_copy
            or game_db[record_offset + layout.object_kind_offset] not in layout.player_kinds
        ):
            return None
        highest_ability = layout.edited_ability_maximum
        highest_potential = layout.edited_ability_maximum
    if not (
        lowest_ability <= current_ability <= highest_ability
        and lowest_potential <= potential_ability <= highest_potential
    ):
        return None
    reputation_bucket: int = header_values[header_layout.reputation_bucket_index]
    lowest_bucket, highest_bucket = layout.reputation_bucket_range
    if not lowest_bucket <= reputation_bucket <= highest_bucket:
        return None
    if check_pattern and pattern.match(game_db, record_offset + layout.ratings_offset) is None:
        return None
    pindex: int = header_values[header_layout.pindex_index]
    return pindex, uid


def _byte_class(value_range: tuple[int, int]) -> bytes:
    lowest, highest = value_range
    return b"[" + re.escape(bytes((lowest,))) + b"-" + re.escape(bytes((highest,))) + b"]"


def _scan_attribute_range(layout: PlayerRecordLayout) -> tuple[int, int]:
    """Search a superset; edited candidates also require the independently stored player kind."""
    lowest, highest = layout.attribute_range
    return lowest, max(highest, layout.edited_attribute_maximum or highest)


@functools.cache
def _completeness_pattern(
    rating_range: tuple[int, int],
    ratings_count: int,
    attribute_range: tuple[int, int],
    attribute_count: int,
) -> re.Pattern[bytes]:
    """The compiled pattern for the completeness pass; cached so it is built only once."""
    rating_class = _byte_class(rating_range)
    attribute_class = _byte_class(attribute_range)
    pattern = (
        rating_class
        + b"{"
        + str(ratings_count).encode("ascii")
        + b"}"
        + attribute_class
        + b"{"
        + str(attribute_count).encode("ascii")
        + b"}"
    )
    return re.compile(pattern)


@dataclass(frozen=True, slots=True)
class _UidLayout:
    """A small struct covering only uid_offset and uid_copy_offset.

    Most marker-anchor hits are false positives, and almost all of them fail the doubled-uid
    check; reading just these two fields first, before the wider header struct, skips
    unpacking the other eight header fields for a candidate that is about to be rejected.
    """

    struct_object: struct.Struct
    start_offset: int
    uid_index: int
    uid_copy_index: int


@dataclass(frozen=True, slots=True)
class HeaderLayout:
    """A struct spanning pindex_offset..team_id_offset+4, and each field's tuple index."""

    struct_object: struct.Struct
    start_offset: int
    pindex_index: int
    uid_index: int
    uid_copy_index: int
    home_reputation_index: int
    current_reputation_index: int
    world_reputation_index: int
    current_ability_index: int
    potential_ability_index: int
    reputation_bucket_index: int
    team_id_index: int


_UID_FIELD_SPECS: tuple[tuple[str, str], ...] = (
    ("uid_offset", "I"),
    ("uid_copy_offset", "I"),
)

_HEADER_FIELD_SPECS: tuple[tuple[str, str], ...] = (
    ("pindex_offset", "I"),
    ("uid_offset", "I"),
    ("uid_copy_offset", "I"),
    ("home_reputation_offset", "H"),
    ("current_reputation_offset", "H"),
    ("world_reputation_offset", "H"),
    ("current_ability_offset", "H"),
    ("potential_ability_offset", "h"),
    ("reputation_bucket_offset", "B"),
    ("team_id_offset", "I"),
)


def indexed_struct(
    layout: PlayerRecordLayout, field_specs: tuple[tuple[str, str], ...]
) -> tuple[struct.Struct, int, dict[str, int]]:
    """One struct spanning every named offset in field_specs, gaps padded, offsets ascending."""
    fields = [(getattr(layout, attr_name), code, attr_name) for attr_name, code in field_specs]
    return build_gap_padded_struct(fields)


@functools.cache
def _uid_layout(layout: PlayerRecordLayout) -> _UidLayout:
    uid_struct, start_offset, index_by_field = indexed_struct(layout, _UID_FIELD_SPECS)
    return _UidLayout(
        struct_object=uid_struct,
        start_offset=start_offset,
        uid_index=index_by_field["uid_offset"],
        uid_copy_index=index_by_field["uid_copy_offset"],
    )


@functools.cache
def build_header_layout(layout: PlayerRecordLayout) -> HeaderLayout:
    header_struct, start_offset, index_by_field = indexed_struct(layout, _HEADER_FIELD_SPECS)
    return HeaderLayout(
        struct_object=header_struct,
        start_offset=start_offset,
        pindex_index=index_by_field["pindex_offset"],
        uid_index=index_by_field["uid_offset"],
        uid_copy_index=index_by_field["uid_copy_offset"],
        home_reputation_index=index_by_field["home_reputation_offset"],
        current_reputation_index=index_by_field["current_reputation_offset"],
        world_reputation_index=index_by_field["world_reputation_offset"],
        current_ability_index=index_by_field["current_ability_offset"],
        potential_ability_index=index_by_field["potential_ability_offset"],
        reputation_bucket_index=index_by_field["reputation_bucket_offset"],
        team_id_index=index_by_field["team_id_offset"],
    )
