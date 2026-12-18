"""The stadium table in `game_db`, and the calendar link that says who plays where.

The table is a run of rows whose first field is the row's own place in it, counting from zero.
That is what makes it findable: a pattern matching the words 1, 2 and 3 one row apart is
common enough to hit dozens of places in a section this size, so a hit counts only when a
dozen rows from there each store their own ordinal with the preceding stadium's uid twice and a
zero byte after it. One candidate survived that on every save measured, and the head sits at no
fixed fraction of the section, so nothing here is a fixed offset.

The row with ordinal zero sits one unnamed row before that head. A word of zero is too common
for the locator to search on, so that row is taken only on its own evidence: it reads as a row
with ordinal zero, carries no inline name, has a pitch length inside the range the pitch check
judges, and repeats no uid the walk read. A row that fails any of those is left out, and the table then
starts at ordinal one.

The walk then steps row by row and stops at the first row that is not the next one. It never
resynchronises, deliberately: a walk that skipped over bytes it could not read would turn a
layout that had moved into a shorter, quietly wrong table instead of a visibly empty one. Two
name shapes exist, and one flag bit tells them apart: a row that carries its name inline is
longer by the name and the word holding its length. Some FM27 rows omit an optional
block before the name flag. The walk retains such rows only when it reaches the footer.

The ordinal itself is never exposed. It is a position in a table, not an id the game shows,
and a save that added a row would renumber everything after it. The uid comes from the
boundary after the ground's body. FM27 hotfixes can store a different second identifier,
confirmed against the closing header's entries.

The home ground link in `stadiums()` comes from the fixture calendar. Once the calendar records
enough home matches, it links a club to the ground that hosted the most of its first-team home
matches. Ownership is stored separately and disagrees with the home ground for about three
grounds in ten. On FM27 `facilities()` can report the club record's training ground.
"""

from __future__ import annotations

import calendar
import datetime
import functools
import re
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from fmsave._errors import ReaderCheckError
from fmsave._frozen import FrozenMapping
from fmsave._layouts import LayoutMatch, StadiumTableLayout, find_layout
from fmsave._reader_stats import StadiumStats
from fmsave._scan import DAY_OF_YEAR_MASK, LATEST_GAME_YEAR
from fmsave.models.clubs import Club
from fmsave.models.fixtures import Fixture
from fmsave.models.stadiums import Stadium
from fmsave.readers._common import (
    GAME_DB_SECTION,
    MISSING_REFERENCE,
    build_gap_padded_struct,
    layout_mismatch,
)
from fmsave.readers.clubs import ClubIndex

# The first team of a club is the one whose home matches decide that club's home ground; a
# reserve or youth side often plays somewhere else entirely.
_FIRST_TEAM_SLOT = 0
_DATE_BYTES = 4
# One little-endian u32, which reads the third date as one int and a named row's name length.
_WORD = struct.Struct("<I")
_ALIAS_ENTRY = struct.Struct("<III")
# A stored date: the day of the year in the low bits of the first word, then the year.
_DATE_WORDS = struct.Struct("<HH")
# The date a row stores when it holds none: day 1 of 1900.
_NO_GROUND_DATE = (1, 1900)
# A ground can be older than any game date, so its dates keep their own floor rather than the
# game clock's. The oldest year any row stores across the FM26 and FM27 saves measured is in
# the 1800s, and the game's facilities screen shows such a ground's year as stored. A year
# below this floor reads as no date, as does one past the latest year a game date decodes.
_EARLIEST_GROUND_YEAR = 1800


@dataclass(frozen=True, slots=True)
class RawStadium:
    """One row of the stadium table, decoded but not yet joined to anything.

    `ordinal` is the row's own place in the table, which fixtures reference and which never
    leaves fmsave. `owner_club_index` is a public club index, or None when the row names no
    owner. `date_58_raw` is the third date's four bytes as one little-endian int, because no
    screen has been found that names it.
    """

    ordinal: int
    uid: int
    name: str | None
    all_seater: int
    u17: int
    expansion: int
    u25: int
    owner_club_index: int | None
    b33: int
    capacity: int
    pitch_length: int
    pitch_width: int
    built: datetime.date | None
    rebuilt: datetime.date | None
    date_58_raw: int
    pitch_min_length: int
    pitch_min_width: int
    pitch_max_length: int
    pitch_max_width: int
    flags: int


@dataclass(frozen=True, slots=True, repr=False)
class StadiumIndex:
    """Every row the walk read, with the lookup the fixture join goes through.

    One index is cached and shared by every reader of a save: never mutate its mappings.

    Attributes:
        rows: Every row the walk read, in table order.
        uid_by_ordinal: The stadium uid for each table ordinal, which is what a fixture's
            stored ground resolves through. Ordinals run from zero, or from one when the row
            before the located head is not accepted, and stadium uids are unique.
        locator_hits: How many places the locator pattern matched, accepted or not, which says
            how selective the acceptance test had to be.
        reached_table_end: Whether the walk stopped where the table ends, on the closing
            header the save writes after the last row. False means the walk stopped inside the
            table and the rows past that point are missing from every count taken here.
        game_db_bytes: The length of the `game_db` the table was read from.
    """

    rows: tuple[RawStadium, ...]
    uid_by_ordinal: Mapping[int, int]
    locator_hits: int
    reached_table_end: bool
    game_db_bytes: int

    def __repr__(self) -> str:
        named_rows = sum(1 for row in self.rows if row.name is not None)
        return f"<fmsave StadiumIndex {len(self.rows)} grounds, {named_rows} named>"


@dataclass(frozen=True, slots=True)
class _StadiumTableScan:
    """Everything the walk needs from a `StadiumTableLayout`, derived once.

    `locator` matches the first three rows' ordinals one stride apart. `head_struct` unpacks
    the ordinal and uid copies at a row boundary, and `row_struct` unpacks the body's fields
    from the row start. The `*_index` fields give each value's position in its result.
    """

    locator: re.Pattern[bytes]
    head_struct: struct.Struct
    head_ordinal_index: int
    head_uid_index: int
    head_uid_copy_index: int
    zero_byte_offset: int
    row_struct: struct.Struct
    all_seater_index: int
    u17_index: int
    expansion_index: int
    u25_index: int
    owner_index: int
    b33_index: int
    capacity_index: int
    pitch_length_index: int
    pitch_width_index: int
    pitch_min_length_index: int
    pitch_min_width_index: int
    pitch_max_length_index: int
    pitch_max_width_index: int
    flags_offset: int
    optional_block_flag_offset: int | None
    optional_block_bytes: int
    built_offset: int
    rebuilt_offset: int
    date_58_offset: int
    row_bytes: int
    inline_name_flag: int
    name_length_offset: int
    name_offset: int
    named_row_extra_bytes: int
    lowest_name_length: int
    highest_name_length: int
    locator_rows: int
    closing_marker_offset: int
    closing_marker: bytes
    closing_uid_offset: int
    closing_alias_entries: bool


@functools.cache
def _locator_pattern(row_bytes: int) -> re.Pattern[bytes]:
    """A pattern matching the words 1, 2 and 3 one row apart, for a row of `row_bytes`.

    It is cached per row length, because compiling it costs more than the search it drives.

    Raises:
        ValueError: A row is too short to hold three ordinal words one stride apart.
    """
    gap_bytes = row_bytes - 4
    if gap_bytes < 0:
        raise ValueError(f"row_bytes {row_bytes} is too short to hold an ordinal word")
    gap = b".{%d}" % gap_bytes
    words = [struct.pack("<I", ordinal) for ordinal in (1, 2, 3)]
    return re.compile(
        re.escape(words[0]) + gap + re.escape(words[1]) + gap + re.escape(words[2]),
        re.DOTALL,
    )


@functools.cache
def _stadium_table_scan(layout: StadiumTableLayout) -> _StadiumTableScan:
    """The layout's derived pattern, structs and bounds, built on first use for each layout.

    Raises:
        ValueError: Two fields overlap, a field ends past the row, the name length range
            leaves no length, or the locator row count is not positive.
    """
    head_specs = [
        (layout.ordinal_offset, "I", "ordinal"),
        (layout.uid_offset, "I", "uid"),
        (layout.uid_copy_offset, "I", "uid_copy"),
    ]
    row_specs = [
        (layout.all_seater_offset, "I", "all_seater"),
        (layout.u17_offset, "I", "u17"),
        (layout.expansion_offset, "I", "expansion"),
        (layout.u25_offset, "I", "u25"),
        (layout.owner_offset, "I", "owner"),
        (layout.b33_offset, "B", "b33"),
        (layout.capacity_offset, "I", "capacity"),
        (layout.pitch_length_offset, "H", "pitch_length"),
        (layout.pitch_width_offset, "H", "pitch_width"),
        (layout.pitch_min_length_offset, "H", "pitch_min_length"),
        (layout.pitch_min_width_offset, "H", "pitch_min_width"),
        (layout.pitch_max_length_offset, "H", "pitch_max_length"),
        (layout.pitch_max_width_offset, "H", "pitch_max_width"),
    ]
    head_struct, _head_start, head_indexes = build_gap_padded_struct(head_specs, start_offset=0)
    row_struct, _row_start, row_indexes = build_gap_padded_struct(row_specs, start_offset=0)
    dated_specs = [
        (layout.built_offset, _DATE_BYTES, "built"),
        (layout.rebuilt_offset, _DATE_BYTES, "rebuilt"),
        (layout.date_58_offset, _DATE_BYTES, "date_58"),
        (layout.name_length_offset, 4, "name_length"),
        (layout.flags_offset, 1, "flags"),
    ]
    for offset, field_bytes, field_name in dated_specs:
        if offset + field_bytes > layout.row_bytes:
            raise ValueError(
                f"field {field_name!r} at offset {offset} ends past the {layout.row_bytes}-byte "
                "stadium row"
            )
    for offset, format_code, field_name in (
        *head_specs,
        *row_specs,
        (layout.zero_byte_offset, "B", "zero_byte"),
    ):
        if offset + struct.calcsize(format_code) > layout.row_bytes:
            raise ValueError(
                f"field {field_name!r} at offset {offset} ends past the {layout.row_bytes}-byte "
                "stadium row"
            )
    lowest_name_length, highest_name_length = layout.name_length_range
    if lowest_name_length < 1 or highest_name_length < lowest_name_length:
        raise ValueError(f"name_length_range {layout.name_length_range} leaves no name length")
    if layout.locator_rows < 1:
        raise ValueError(f"locator_rows {layout.locator_rows} must be at least 1")
    return _StadiumTableScan(
        locator=_locator_pattern(layout.row_bytes),
        head_struct=head_struct,
        head_ordinal_index=head_indexes["ordinal"],
        head_uid_index=head_indexes["uid"],
        head_uid_copy_index=head_indexes["uid_copy"],
        zero_byte_offset=layout.zero_byte_offset,
        row_struct=row_struct,
        all_seater_index=row_indexes["all_seater"],
        u17_index=row_indexes["u17"],
        expansion_index=row_indexes["expansion"],
        u25_index=row_indexes["u25"],
        owner_index=row_indexes["owner"],
        b33_index=row_indexes["b33"],
        capacity_index=row_indexes["capacity"],
        pitch_length_index=row_indexes["pitch_length"],
        pitch_width_index=row_indexes["pitch_width"],
        pitch_min_length_index=row_indexes["pitch_min_length"],
        pitch_min_width_index=row_indexes["pitch_min_width"],
        pitch_max_length_index=row_indexes["pitch_max_length"],
        pitch_max_width_index=row_indexes["pitch_max_width"],
        flags_offset=layout.flags_offset,
        optional_block_flag_offset=layout.optional_block_flag_offset,
        optional_block_bytes=layout.optional_block_bytes,
        built_offset=layout.built_offset,
        rebuilt_offset=layout.rebuilt_offset,
        date_58_offset=layout.date_58_offset,
        row_bytes=layout.row_bytes,
        inline_name_flag=layout.inline_name_flag,
        name_length_offset=layout.name_length_offset,
        name_offset=layout.name_offset,
        named_row_extra_bytes=layout.named_row_extra_bytes,
        lowest_name_length=lowest_name_length,
        highest_name_length=highest_name_length,
        locator_rows=layout.locator_rows,
        closing_marker_offset=layout.closing_marker_offset,
        closing_marker=layout.closing_marker,
        closing_uid_offset=layout.closing_uid_offset,
        closing_alias_entries=layout.closing_alias_entries,
    )


def find_stadium_layout(game_db_schema: int | None, build: str) -> LayoutMatch[StadiumTableLayout]:
    """Look up the stadium table layout for a `game_db` schema, falling back to the build."""
    return find_layout(StadiumTableLayout, GAME_DB_SECTION, game_db_schema, build)


def _boundary_uid(
    game_db: bytes,
    offset: int,
    scan: _StadiumTableScan,
    expected: int,
    *,
    allow_alias: bool = False,
) -> int | None:
    """The preceding body's uid at the expected ordinal, checking both IDs unless deferred."""
    if offset < 0 or offset + scan.head_struct.size > len(game_db):
        return None
    field_values = scan.head_struct.unpack_from(game_db, offset)
    if field_values[scan.head_ordinal_index] != expected:
        return None
    uid: int = field_values[scan.head_uid_index]
    if not allow_alias and uid != field_values[scan.head_uid_copy_index]:
        return None
    return uid


def _row_heads_at(
    game_db: bytes,
    row_offset: int,
    scan: _StadiumTableScan,
    expected: int,
    *,
    allow_alias: bool = False,
) -> bool:
    """Whether a row with ordinal `expected` starts at this boundary."""
    return (
        row_offset + scan.row_bytes - scan.optional_block_bytes <= len(game_db)
        and _boundary_uid(game_db, row_offset, scan, expected, allow_alias=allow_alias) is not None
        and game_db[row_offset + scan.zero_byte_offset] == 0
    )


def _table_starts_here(game_db: bytes, head_offset: int, scan: _StadiumTableScan) -> bool:
    """Whether `locator_rows` rows from here read ordinals 1, 2, 3 ... one stride apart."""
    for step in range(scan.locator_rows):
        if not _row_heads_at(game_db, head_offset + step * scan.row_bytes, scan, step + 1):
            return False
    return True


@dataclass(frozen=True, slots=True)
class _LocatedHead:
    """Where the table starts, and how many places the pattern matched on the way there."""

    head_offset: int | None
    locator_hits: int


def locate_stadium_table(game_db: bytes, scan: _StadiumTableScan) -> _LocatedHead:
    """The first accepted table head, and how often the pattern matched.

    The search resumes one byte past each match rather than past its end, since the pattern
    spans three rows and a real head can sit inside another match's reach.
    """
    head_offset: int | None = None
    locator_hits = 0
    cursor = 0
    search = scan.locator.search
    while True:
        found = search(game_db, cursor)
        if found is None:
            break
        locator_hits += 1
        candidate = found.start()
        if head_offset is None and _table_starts_here(game_db, candidate, scan):
            head_offset = candidate
        cursor = candidate + 1
    return _LocatedHead(head_offset, locator_hits)


def _ground_date(game_db: bytes, offset: int) -> datetime.date | None:
    """A built or rebuilt date, or None for the no-date value and malformed values.

    Unlike a game date, a ground's date may fall before 1901: a ground built in the 1800s
    stores that year. Day 1 of 1900 is the value a row holds when it has no date.
    """
    packed, year = _DATE_WORDS.unpack_from(game_db, offset)
    day_of_year = packed & DAY_OF_YEAR_MASK
    if (day_of_year, year) == _NO_GROUND_DATE:
        return None
    if not _EARLIEST_GROUND_YEAR <= year <= LATEST_GAME_YEAR:
        return None
    days_in_year = 366 if calendar.isleap(year) else 365
    if not 1 <= day_of_year <= days_in_year:
        return None
    return datetime.date(year, 1, 1) + datetime.timedelta(days=day_of_year - 1)


def _decoded_row(
    game_db: bytes,
    row_offset: int,
    ordinal: int,
    uid: int,
    name: str | None,
    flags: int,
    scan: _StadiumTableScan,
) -> RawStadium:
    """One ground's fields, using the uid confirmed at the end of its body."""
    field_values = scan.row_struct.unpack_from(game_db, row_offset)
    owner_club_index: int | None = field_values[scan.owner_index]
    if owner_club_index == MISSING_REFERENCE:
        owner_club_index = None
    return RawStadium(
        ordinal=ordinal,
        uid=uid,
        name=name,
        all_seater=field_values[scan.all_seater_index],
        u17=field_values[scan.u17_index],
        expansion=field_values[scan.expansion_index],
        u25=field_values[scan.u25_index],
        owner_club_index=owner_club_index,
        b33=field_values[scan.b33_index],
        capacity=field_values[scan.capacity_index],
        pitch_length=field_values[scan.pitch_length_index],
        pitch_width=field_values[scan.pitch_width_index],
        built=_ground_date(game_db, row_offset + scan.built_offset),
        rebuilt=_ground_date(game_db, row_offset + scan.rebuilt_offset),
        date_58_raw=_WORD.unpack_from(game_db, row_offset + scan.date_58_offset)[0],
        pitch_min_length=field_values[scan.pitch_min_length_index],
        pitch_min_width=field_values[scan.pitch_min_width_index],
        pitch_max_length=field_values[scan.pitch_max_length_index],
        pitch_max_width=field_values[scan.pitch_max_width_index],
        flags=flags,
    )


def _row_shape(
    game_db: bytes, row_offset: int, scan: _StadiumTableScan
) -> tuple[str | None, int, int, bool] | None:
    """Name, length, flags and whether the optional block is absent."""
    shift = 0
    if scan.optional_block_flag_offset is not None:
        flag = game_db[row_offset + scan.optional_block_flag_offset]
        if flag == 0:
            shift = scan.optional_block_bytes
        elif flag != 1:
            return None
    row_length = scan.row_bytes - shift
    if row_offset + row_length > len(game_db):
        return None
    flags = game_db[row_offset + scan.flags_offset - shift]
    if not flags & scan.inline_name_flag:
        return None, row_length, flags, bool(shift)
    name_length = _WORD.unpack_from(game_db, row_offset + scan.name_length_offset - shift)[0]
    if not scan.lowest_name_length <= name_length <= scan.highest_name_length:
        return None
    text_start = row_offset + scan.name_offset - shift
    row_length += scan.named_row_extra_bytes + name_length
    if row_offset + row_length > len(game_db):
        return None
    try:
        name = game_db[text_start : text_start + name_length].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return name, row_length, flags, bool(shift)


@dataclass(frozen=True, slots=True)
class _WalkedRows:
    """The rows one walk read, and the offset it stopped at."""

    rows: list[RawStadium]
    stop_offset: int


def _ordinal_zero_row(
    game_db: bytes, head_offset: int, scan: _StadiumTableScan, layout: StadiumTableLayout
) -> RawStadium | None:
    """The row with ordinal zero, one unnamed row before the head, or None when none reads.

    The locator vouches for the rows from ordinal one on, but not for this one, so the row has
    to stand on its own: the head of a row with ordinal zero, no inline name (a named row there
    would end past the head rather than at it), and a pitch length inside the range the pitch
    check judges, which a run of zero bytes does not hold. The ground's own pitch limits are
    not required, because a few real grounds store a pitch past their own maximum. The uid
    check against the walked rows is the caller's.
    """
    row_offset = head_offset - scan.row_bytes
    if not _row_heads_at(game_db, row_offset, scan, 0):
        return None
    shape = _row_shape(game_db, row_offset, scan)
    if shape is None or shape[0] is not None or shape[1] != scan.row_bytes:
        return None
    uid = _boundary_uid(game_db, head_offset, scan, 1)
    if uid is None:
        return None
    row = _decoded_row(game_db, row_offset, 0, uid, None, shape[2], scan)
    lowest_length, highest_length = layout.pitch_length_range
    if not lowest_length <= row.pitch_length <= highest_length:
        return None
    return row


def _walk_rows(game_db: bytes, head_offset: int, scan: _StadiumTableScan) -> _WalkedRows:
    """Step through the table from its first row, stopping at the first row that is not next."""
    rows: list[RawStadium] = []
    row_offset = head_offset
    ordinal = 1
    # Short rows and differing identities require a complete walk before they can be kept.
    first_unconfirmed: tuple[int, int] | None = None
    aliases: set[tuple[int, int]] = set()
    while not _reached_table_end(game_db, row_offset, scan, ordinal):
        if not _row_heads_at(
            game_db, row_offset, scan, ordinal, allow_alias=scan.closing_alias_entries
        ):
            break
        shape = _row_shape(game_db, row_offset, scan)
        if shape is None:
            break
        name, row_length, flags, short_row = shape
        if short_row and first_unconfirmed is None:
            first_unconfirmed = (len(rows), row_offset)
        next_offset = row_offset + row_length
        uid = _boundary_uid(
            game_db, next_offset, scan, ordinal + 1, allow_alias=scan.closing_alias_entries
        )
        closing_uid = _closing_uid(game_db, next_offset, scan)
        if uid is None or (closing_uid is not None and closing_uid != uid):
            break
        if scan.closing_alias_entries:
            alternate = scan.head_struct.unpack_from(game_db, next_offset)[scan.head_uid_copy_index]
            if uid != alternate:
                if first_unconfirmed is None:
                    first_unconfirmed = (len(rows), row_offset)
                aliases.add((uid, alternate))
        rows.append(_decoded_row(game_db, row_offset, ordinal, uid, name, flags, scan))
        row_offset = next_offset
        ordinal += 1
    if first_unconfirmed is not None and not (
        _reached_table_end(game_db, row_offset, scan, ordinal)
        and (not aliases or _closing_confirms_aliases(game_db, row_offset, scan, aliases))
    ):
        return _WalkedRows(rows[: first_unconfirmed[0]], first_unconfirmed[1])
    return _WalkedRows(rows, row_offset)


def _closing_candidate(
    game_db: bytes, offset: int, scan: _StadiumTableScan
) -> tuple[int, int] | None:
    """The uid and entry count when the closing marker and that word are present."""
    uid_start = offset + scan.closing_uid_offset
    marker_start = offset + scan.closing_marker_offset
    if offset < 0 or uid_start + _WORD.size > len(game_db):
        return None
    marker = scan.closing_marker
    count = 0
    if scan.closing_alias_entries:
        count = _WORD.unpack_from(game_db, marker_start)[0]
        extra_bytes = count * _ALIAS_ENTRY.size
        uid_start += extra_bytes
        marker_start += _WORD.size + extra_bytes
        marker = marker[_WORD.size :]
    if uid_start + _WORD.size > len(game_db):
        return None
    if game_db[marker_start : marker_start + len(marker)] != marker:
        return None
    uid: int = _WORD.unpack_from(game_db, uid_start)[0]
    if count:
        # An ordinary row's capacity bytes can look like the count. A variable footer
        # is a candidate only when its three uid words agree.
        head = scan.head_struct.unpack_from(game_db, offset)
        if uid != head[scan.head_uid_index] or uid != head[scan.head_uid_copy_index]:
            return None
    return uid, count


def _closing_uid(game_db: bytes, offset: int, scan: _StadiumTableScan) -> int | None:
    """The closing uid, giving a well-framed continuing row priority over counted candidates."""
    candidate = _closing_candidate(game_db, offset, scan)
    if candidate is None:
        return None
    uid, count = candidate
    if not count:
        return uid
    ordinal: int = scan.head_struct.unpack_from(game_db, offset)[scan.head_ordinal_index]
    if not _row_heads_at(game_db, offset, scan, ordinal):
        return uid
    # A count divisible by 256 can resemble a row's zero byte and capacity.
    # Check the boundary at the body's length for either a continuing row or a footer.
    shape = _row_shape(game_db, offset, scan)
    if shape is None:
        return uid
    next_offset = offset + shape[1]
    if _row_heads_at(game_db, next_offset, scan, ordinal + 1, allow_alias=True):
        return None
    next_footer = _closing_candidate(game_db, next_offset, scan)
    if next_footer is not None and next_footer[0] == _boundary_uid(
        game_db, next_offset, scan, ordinal + 1
    ):
        return None
    return uid


def _closing_confirms_aliases(
    game_db: bytes, offset: int, scan: _StadiumTableScan, aliases: set[tuple[int, int]]
) -> bool:
    """Every differing pair encountered in the walk must also occur in the confirmed footer."""
    count_at = offset + scan.closing_marker_offset
    count = _WORD.unpack_from(game_db, count_at)[0]
    if count < len(aliases):
        return False
    start = count_at + _WORD.size
    for entry_at in range(start, start + count * _ALIAS_ENTRY.size, _ALIAS_ENTRY.size):
        _, uid, alternate = _ALIAS_ENTRY.unpack_from(game_db, entry_at)
        aliases.discard((uid, alternate))
        if not aliases:
            return True
    return False


def _reached_table_end(
    game_db: bytes, stop_offset: int, scan: _StadiumTableScan, expected_ordinal: int
) -> bool:
    """Recognise the closing header before decoding it as a ground.

    Its marker, next ordinal and three copies of the last ground's uid must agree.
    """
    uid = _closing_uid(game_db, stop_offset, scan)
    return uid is not None and uid == _boundary_uid(game_db, stop_offset, scan, expected_ordinal)


def read_stadium_index(game_db: bytes, layout: StadiumTableLayout, file_name: str) -> StadiumIndex:
    """Walk the stadium table and build the uid lookup the fixture join needs.

    Raises:
        ReaderCheckError: No table head was accepted, or two rows carry the same stadium uid.
            A repeated uid would merge two grounds' home clubs into one row and let whichever
            row came last claim the other's owner, so it is a raise rather than a count.
    """
    scan = _stadium_table_scan(layout)
    located = locate_stadium_table(game_db, scan)
    if located.head_offset is None:
        raise layout_mismatch(file_name, "no stadium table found")
    walked = _walk_rows(game_db, located.head_offset, scan)
    uid_by_ordinal: dict[int, int] = {}
    ordinals_by_uid: dict[int, int] = {}
    for row in walked.rows:
        if row.uid in ordinals_by_uid:
            raise layout_mismatch(file_name, "a stadium uid appears in two rows")
        ordinals_by_uid[row.uid] = row.ordinal
        uid_by_ordinal[row.ordinal] = row.uid
    rows = walked.rows
    # A uid the walk already read means the bytes before the head are not this table's first
    # row, so they are left out rather than raised on: the walked table is still sound.
    first_row = _ordinal_zero_row(game_db, located.head_offset, scan, layout)
    if first_row is not None and first_row.uid not in ordinals_by_uid:
        rows = [first_row, *rows]
        uid_by_ordinal = {first_row.ordinal: first_row.uid, **uid_by_ordinal}
    return StadiumIndex(
        rows=tuple(rows),
        uid_by_ordinal=FrozenMapping(uid_by_ordinal),
        locator_hits=located.locator_hits,
        reached_table_end=_reached_table_end(
            game_db, walked.stop_offset, scan, len(walked.rows) + 1
        ),
        game_db_bytes=len(game_db),
    )


def _pitch_within_limits(row: RawStadium, layout: StadiumTableLayout) -> bool:
    """Whether the pitch is a plausible length and fits inside the ground's own limits."""
    lowest_length, highest_length = layout.pitch_length_range
    return (
        lowest_length <= row.pitch_length <= highest_length
        and row.pitch_min_length <= row.pitch_length <= row.pitch_max_length
        and row.pitch_min_width <= row.pitch_width <= row.pitch_max_width
    )


@dataclass(frozen=True, slots=True)
class _TableCounts:
    """What one pass over the rows counted, before the calendar link is built."""

    named_rows: int
    owners_set: int
    owners_resolved: int
    capacity_set: int
    capacity_within_all_seater: int
    pitch_checked: int
    pitch_within_limits: int


def _table_counts(
    index: StadiumIndex, uid_by_club_index: Mapping[int, int], layout: StadiumTableLayout
) -> _TableCounts:
    """Count the rows, the owners and the two distributions the table's own gates judge.

    Every decoded ground contributes to the pitch distribution.
    """
    rows = index.rows
    named_rows = 0
    owners_set = 0
    owners_resolved = 0
    capacity_set = 0
    capacity_within_all_seater = 0
    pitch_checked = 0
    pitch_within_limits = 0
    for row in rows:
        if row.name is not None:
            named_rows += 1
        pitch_checked += 1
        if _pitch_within_limits(row, layout):
            pitch_within_limits += 1
        owner_club_index = row.owner_club_index
        if owner_club_index is not None:
            owners_set += 1
            if owner_club_index in uid_by_club_index:
                owners_resolved += 1
        if row.capacity:
            capacity_set += 1
        if row.capacity <= row.all_seater:
            capacity_within_all_seater += 1
    return _TableCounts(
        named_rows=named_rows,
        owners_set=owners_set,
        owners_resolved=owners_resolved,
        capacity_set=capacity_set,
        capacity_within_all_seater=capacity_within_all_seater,
        pitch_checked=pitch_checked,
        pitch_within_limits=pitch_within_limits,
    )


def stadium_table_stats(
    index: StadiumIndex, club_index: ClubIndex, layout: StadiumTableLayout
) -> StadiumStats:
    """What the table alone says, for the checks the shared index is enforced on.

    The three home-ground counts are zero here: they need the fixture calendar, which is read
    after this index, and the index is handed out on the strength of the table's own shape.
    """
    counts = _table_counts(index, club_index.uid_by_club_index, layout)
    return StadiumStats(
        rows=len(index.rows),
        table_end_reached=int(index.reached_table_end),
        named_rows=counts.named_rows,
        owners_set=counts.owners_set,
        owners_resolved=counts.owners_resolved,
        capacity_set=counts.capacity_set,
        capacity_within_all_seater=counts.capacity_within_all_seater,
        pitch_checked=counts.pitch_checked,
        pitch_within_limits=counts.pitch_within_limits,
        clubs_with_home_ground=0,
        owning_clubs_with_home_ground=0,
        owning_clubs_home_ground_owned=0,
    )


def home_grounds(fixtures: Sequence[Fixture], minimum_fixtures: int) -> dict[int, int]:
    """The ground each club plays most of its first-team home matches at, as club uid -> uid.

    Only a club's own first team counts: a reserve or youth side often plays elsewhere, and
    counting its matches would move the vote to a ground the club does not call home. A club
    with fewer than `minimum_fixtures` such matches in the calendar gets no entry at all, so no
    ground is called a club's home on the strength of one or two records. Two grounds used
    equally often leave the lower uid, so the answer never depends on calendar order.
    """
    votes: dict[int, dict[int, int]] = {}
    for fixture in fixtures:
        club_uid = fixture.home_club_uid
        stadium_uid = fixture.stadium_uid
        if club_uid is None or stadium_uid is None:
            continue
        if fixture.home_team_slot != _FIRST_TEAM_SLOT:
            continue
        counts = votes.setdefault(club_uid, {})
        counts[stadium_uid] = counts.get(stadium_uid, 0) + 1
    return {
        club_uid: max(counts.items(), key=lambda entry: (entry[1], -entry[0]))[0]
        for club_uid, counts in votes.items()
        if sum(counts.values()) >= minimum_fixtures
    }


def build_stadiums(
    index: StadiumIndex,
    club_index: ClubIndex,
    fixtures: Sequence[Fixture] | None,
    layout: StadiumTableLayout,
) -> tuple[tuple[Stadium, ...], StadiumStats]:
    """Build one row per walked ground, and count what the stadium checks judge.

    The owner comes from the table and the home clubs from the calendar, which are two
    different claims about the same ground and are kept apart in the record. A None
    calendar is unavailable, not an observed empty calendar: both derived home-club
    fields remain None while intrinsic table fields and owner joins are still read.
    """
    if fixtures is None and not index.reached_table_end:
        raise ReaderCheckError("stadium table end was not reached; independent table is incomplete")
    uid_by_club_index = club_index.uid_by_club_index
    club_by_uid = club_index.club_by_uid
    counts = _table_counts(index, uid_by_club_index, layout)
    ground_by_club_uid = (
        {} if fixtures is None else home_grounds(fixtures, layout.home_ground_minimum_fixtures)
    )
    # The uids and the names of a ground's home clubs are taken off the same club records, so
    # the two tuples a row carries are the same length and in the same order by construction.
    home_clubs_by_stadium_uid: dict[int, list[Club]] = {}
    for club_uid, stadium_uid in ground_by_club_uid.items():
        home_club = club_by_uid.get(club_uid)
        if home_club is not None:
            home_clubs_by_stadium_uid.setdefault(stadium_uid, []).append(home_club)
    for home_clubs in home_clubs_by_stadium_uid.values():
        home_clubs.sort(key=lambda home_club: home_club.uid)

    rows: list[Stadium] = []
    owner_uid_by_stadium_uid: dict[int, int] = {}
    for raw_stadium in index.rows:
        owner_club_index = raw_stadium.owner_club_index
        owner_club_uid = (
            None if owner_club_index is None else uid_by_club_index.get(owner_club_index)
        )
        if owner_club_uid is not None:
            owner_uid_by_stadium_uid[raw_stadium.uid] = owner_club_uid
        owner_club = None if owner_club_uid is None else club_by_uid.get(owner_club_uid)
        home_clubs = home_clubs_by_stadium_uid.get(raw_stadium.uid, ())
        rows.append(
            Stadium(
                uid=raw_stadium.uid,
                name=raw_stadium.name,
                total_capacity=raw_stadium.all_seater,
                seated_capacity=raw_stadium.u17,
                expansion_capacity=raw_stadium.expansion,
                capacity=raw_stadium.capacity or None,
                owner_club_uid=owner_club_uid,
                owner_club_name=None if owner_club is None else owner_club.name,
                home_club_uids=None
                if fixtures is None
                else tuple(home_club.uid for home_club in home_clubs),
                home_club_names=None
                if fixtures is None
                else tuple(home_club.name for home_club in home_clubs),
                pitch_length_dm=raw_stadium.pitch_length,
                pitch_width_dm=raw_stadium.pitch_width,
                pitch_min_length_dm=raw_stadium.pitch_min_length,
                pitch_min_width_dm=raw_stadium.pitch_min_width,
                pitch_max_length_dm=raw_stadium.pitch_max_length,
                pitch_max_width_dm=raw_stadium.pitch_max_width,
                built_date=raw_stadium.built,
                rebuilt_date=raw_stadium.rebuilt,
                unknown=FrozenMapping(
                    {
                        "u17": raw_stadium.u17,
                        "u25": raw_stadium.u25,
                        "b33": raw_stadium.b33,
                        "date_58": raw_stadium.date_58_raw,
                        "flags_156": raw_stadium.flags,
                    }
                ),
            )
        )

    owning_club_uids = set(owner_uid_by_stadium_uid.values())
    owning_clubs_with_home_ground = 0
    owning_clubs_home_ground_owned = 0
    for club_uid, stadium_uid in ground_by_club_uid.items():
        if club_uid not in owning_club_uids:
            continue
        owning_clubs_with_home_ground += 1
        if owner_uid_by_stadium_uid.get(stadium_uid) == club_uid:
            owning_clubs_home_ground_owned += 1

    stats = StadiumStats(
        rows=len(index.rows),
        table_end_reached=int(index.reached_table_end),
        named_rows=counts.named_rows,
        owners_set=counts.owners_set,
        owners_resolved=counts.owners_resolved,
        capacity_set=counts.capacity_set,
        capacity_within_all_seater=counts.capacity_within_all_seater,
        pitch_checked=counts.pitch_checked,
        pitch_within_limits=counts.pitch_within_limits,
        clubs_with_home_ground=len(ground_by_club_uid),
        owning_clubs_with_home_ground=owning_clubs_with_home_ground,
        owning_clubs_home_ground_owned=owning_clubs_home_ground_owned,
    )
    return tuple(rows), stats
