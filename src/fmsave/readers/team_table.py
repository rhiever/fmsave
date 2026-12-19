"""Read club team metadata from a complete counted team table."""

from __future__ import annotations

import functools
import struct
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from fmsave._layouts import TeamTableLayout
from fmsave.models.clubs import TeamType
from fmsave.models.common import CodedValue
from fmsave.readers._common import MISSING_REFERENCE

_COUNT = struct.Struct("<I")
_SQUAD_COUNT = struct.Struct("<H")
_FOOTER = struct.Struct("<III")
_HEADER_BYTES = _COUNT.size + 1


@dataclass(frozen=True, slots=True)
class TeamMetadata:
    team_type: CodedValue[TeamType]
    raw_max_age: int
    name: str | None
    short_name: str | None


@dataclass(frozen=True, slots=True)
class _TeamRow:
    end: int
    club_index: int
    metadata: TeamMetadata


@functools.cache
def _team_type(raw: int) -> CodedValue[TeamType]:
    return CodedValue.from_raw(TeamType, raw)


def _read_row(
    data: bytes, start: int, ordinal: int, count_offset: int, layout: TeamTableLayout
) -> _TeamRow | None:
    count_at = start + count_offset
    if count_at + _SQUAD_COUNT.size > len(data):
        return None
    count: int = _SQUAD_COUNT.unpack_from(data, count_at)[0]
    tail = (
        count_at
        + _SQUAD_COUNT.size
        + count * layout.squad_selector_bytes
        + layout.squad_suffix_bytes
    )
    names_at = tail + layout.names_offset
    if names_at + 2 * (_COUNT.size + 1) + _FOOTER.size > len(data):
        return None
    name_length: int = _COUNT.unpack_from(data, names_at)[0]
    name_start = names_at + _COUNT.size
    name_end = name_start + name_length
    short_length_at = name_end + 1
    if name_length > layout.max_name_bytes or short_length_at + _COUNT.size > len(data):
        return None
    short_length: int = _COUNT.unpack_from(data, short_length_at)[0]
    short_start = short_length_at + _COUNT.size
    short_end = short_start + short_length
    footer = short_end + 1
    end = footer + _FOOTER.size
    if short_length > layout.max_name_bytes or end > len(data):
        return None
    stored_ordinal, uid, secondary_uid = _FOOTER.unpack_from(data, footer)
    if (
        stored_ordinal != ordinal
        or uid in (0, MISSING_REFERENCE)
        or secondary_uid in (0, MISSING_REFERENCE)
    ):
        return None
    # Framing and identity checks rule out most false candidates before decoding strings.
    try:
        name = data[name_start:name_end].decode("utf-8")
        short_name = data[short_start:short_end].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return _TeamRow(
        end=end,
        club_index=_COUNT.unpack_from(data, tail + layout.club_index_offset)[0],
        metadata=TeamMetadata(
            team_type=_team_type(data[tail + layout.type_offset]),
            raw_max_age=data[tail + layout.max_age_offset],
            name=name or None,
            short_name=short_name or None,
        ),
    )


def _walk_table(
    data: bytes,
    start: int,
    count: int,
    owners: Mapping[int, int],
    layout: TeamTableLayout,
) -> dict[int, TeamMetadata] | None:
    metadata: dict[int, TeamMetadata] = {}
    cursor = start
    for ordinal in range(count):
        if cursor >= len(data):
            return None
        kind = data[cursor]
        if kind == layout.club_kind:
            count_offset = layout.club_squad_count_offset
        elif kind == layout.stub_kind:
            entry_count_at = cursor + layout.stub_entry_count_offset
            if entry_count_at >= len(data):
                return None
            count_offset = (
                layout.stub_squad_count_offset + data[entry_count_at] * layout.stub_entry_bytes
            )
        else:
            return None
        row = _read_row(data, cursor, ordinal, count_offset, layout)
        if row is None:
            return None
        cursor = row.end
        if ordinal in owners:
            if kind != layout.club_kind or row.club_index != owners[ordinal]:
                return None
            metadata[ordinal] = row.metadata
    return metadata


def _table_headers(
    data: bytes,
    search_start: int,
    minimum_count: int,
    layout: TeamTableLayout,
) -> Iterator[tuple[int, int]]:
    """Candidate starts, with the minimum possible row size bounding the count."""
    minimum_row_bytes = (
        min(layout.club_squad_count_offset, layout.stub_squad_count_offset)
        + _SQUAD_COUNT.size
        + layout.squad_suffix_bytes
        + layout.names_offset
        + 2 * (_COUNT.size + 1)
        + _FOOTER.size
    )
    maximum_count = (len(data) - search_start - _HEADER_BYTES) // minimum_row_bytes
    if minimum_count > maximum_count:
        return
    # The highest byte of every possible count is zero on smaller sections.
    # Include it in the search to reduce false header candidates.
    marker_prefix = b"\x00\x00" if maximum_count < 0x1000000 else b"\x00"
    count_distance = _HEADER_BYTES - len(marker_prefix)
    for kind in (layout.club_kind, layout.stub_kind):
        marker = marker_prefix + bytes((kind,))
        hit = data.find(marker, search_start + count_distance)
        while hit >= 0:
            count: int = _COUNT.unpack_from(data, hit - count_distance)[0]
            body = hit + len(marker_prefix)
            if minimum_count <= count <= (len(data) - body) // minimum_row_bytes:
                yield body, count
            hit = data.find(marker, hit + 1)


def read_team_metadata(
    data: bytes,
    search_start: int,
    owners: Mapping[int, int],
    layout: TeamTableLayout,
) -> dict[int, TeamMetadata]:
    """Find a complete table matching all club team ordinals and owning club indexes.

    The highest listed club team ID establishes a lower bound on the count, since
    some teams have no accepted club list. Require every declared row to close at
    its sequential ordinal and every known team to name its owning club. Missing
    or ambiguous tables leave the optional metadata unavailable.
    """
    if not owners:
        return {}
    minimum_count = max(owners) + 1
    candidate: dict[int, TeamMetadata] | None = None
    for body, count in _table_headers(data, search_start, minimum_count, layout):
        table = _walk_table(data, body, count, owners, layout)
        if table is not None:
            if candidate is not None:
                return {}
            candidate = table
    return candidate if candidate is not None else {}
