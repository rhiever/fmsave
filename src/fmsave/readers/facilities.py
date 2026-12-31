"""The facilities rating a club keeps behind its monthly finance chain, club record by record.

The rating sits a fixed number of bytes past the **end** of the chain, so it moves down the
record as a career adds months to the chain: an offset counted from the record's head lands on
it only while the chain holds one particular number of rows, which is what an earlier reading
of this format got wrong. So this reader locates the chain exactly as the finance reader does
and then steps forward from where that chain ends.

Only a club with a chain has a rating, and only the clubs of the one or two league nations a
save tracks keep a chain, so most clubs yield no row at all. That is ordinary rather than a
fault, and it is the same population `finances()` covers.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence

from fmsave._layouts import FacilityByteLayout, find_layout
from fmsave._reader_stats import FacilityStats
from fmsave._scan import decode_date, read_u32
from fmsave.models.common import CodedValue
from fmsave.models.facilities import (
    AcademyCoaching,
    ClubFacilities,
    CorporateFacilities,
    YouthRecruitment,
)
from fmsave.readers._common import GAME_DB_SECTION
from fmsave.readers.clubs import ClubIndex, ClubRecordSpan
from fmsave.readers.finances import FinanceLayouts, locate_finance_chain, searched_record

# The secondary club record has two six-date calendars with a one-byte separator.
_NULL_DATE = b"\x01\x00\x6c\x07"
_CALENDAR_SEPARATOR = re.compile(_NULL_DATE + b"\x01")
_DATE_BYTES = 4
_CALENDAR_BYTES = 6 * _DATE_BYTES
_POST_LIST_HEADER_BYTES = 10
_GRADE_HEADER_BYTES = 9
_SELECTOR_BYTES = 4
# Counts above this bound may use a shape this reader has not verified.
_MAX_RATING_LIST_COUNT = 255
_MAX_GRADE = 20

# An optional 19-byte block follows the calendar and repeats the club ordinal. Both
# variants carry the same fixed block before the youth rating group.
_YOUTH_EXTENSION_FLAG = 15
_YOUTH_EXTENSION_BYTES = 19
_YOUTH_FLAGS_OFFSET = 63
_REPEATED_CALENDAR_YOUTH_FLAGS = re.compile(
    rb"[\x01\x02][\x01-\x04]{7}[\x01-\x03][\x01-\x04]{10}\x00\x01{4}"
)
_YOUTH_FLAGS = re.compile(rb"[\x01\x02][\x00-\x04]{7}[\x01-\x03][\x00-\x04]{15}")
_YOUTH_FLAGS_BYTES = 24
_YOUTH_PREFIX_BYTES = 12
_YOUTH_GROUP_BYTES = 9


def find_facility_layout(game_db_schema: int | None, build: str) -> FacilityByteLayout:
    """Look up the facility-byte layout for a `game_db` schema, falling back to the build."""
    return find_layout(FacilityByteLayout, GAME_DB_SECTION, game_db_schema, build).layout


def _grade_headers(
    game_db: bytes,
    floor: int,
    list_end: int,
    selector_ceiling: int,
    *,
    allow_calendar_variants: bool,
) -> list[tuple[int, int]]:
    """Possible secondary row starts whose counted list ends just before the calendar."""
    last_header = list_end - _GRADE_HEADER_BYTES
    if last_header < floor or game_db[list_end] != 1:
        return []
    found: list[tuple[int, int]] = []
    limit = min(_MAX_RATING_LIST_COUNT, (last_header - floor) // _SELECTOR_BYTES)
    for count in range(limit + 1):
        start = last_header - count * _SELECTOR_BYTES
        # The high count byte is zero under this reader's count bound.
        if game_db[start + 7] != count or game_db[start + 8] != 0:
            continue
        # The signed byte can be nonzero. Keep a conservative signature for the
        # backward search, which can otherwise find a list count inside a record.
        adjustment = game_db[start + 6]
        if 20 < adjustment < 236 if allow_calendar_variants else adjustment != 0:
            continue
        if max(game_db[start + 4], game_db[start + 5]) > _MAX_GRADE:
            continue
        selector = read_u32(game_db, start)
        if selector < selector_ceiling:
            found.append((start, selector))
    return found


def _valid_calendar(game_db: bytes, start: int) -> bool:
    if decode_date(game_db, start) is None:
        return False
    return all(
        game_db.startswith(_NULL_DATE, at) or decode_date(game_db, at) is not None
        for at in range(start + _DATE_BYTES, start + _CALENDAR_BYTES, _DATE_BYTES)
    )


def _youth_grade(
    game_db: bytes,
    calendar_end: int,
    flag: int,
    limit: int,
    *,
    allow_calendar_variants: bool,
    expected_youth_ratings: tuple[int, int] | None = None,
) -> int | None:
    flags = calendar_end + _YOUTH_FLAGS_OFFSET + flag * _YOUTH_EXTENSION_BYTES
    date_at = flags + _YOUTH_FLAGS_BYTES
    grade_at = date_at + _YOUTH_PREFIX_BYTES
    if grade_at + _YOUTH_GROUP_BYTES > limit:
        return None
    flag_pattern = _YOUTH_FLAGS if allow_calendar_variants else _REPEATED_CALENDAR_YOUTH_FLAGS
    if not flag_pattern.fullmatch(game_db, flags, date_at):
        return None
    if decode_date(game_db, date_at) is None and not (
        allow_calendar_variants and game_db.startswith(_NULL_DATE, date_at)
    ):
        return None
    grade, coaching, recruitment, marker = game_db[grade_at : grade_at + 4]
    if expected_youth_ratings is not None and (coaching, recruitment) != expected_youth_ratings:
        return None
    if allow_calendar_variants:
        if any(value > _MAX_GRADE and value != 255 for value in (coaching, recruitment)):
            return None
        if marker > 9 and marker not in (254, 255):
            return None
    elif max(coaching, recruitment) > _MAX_GRADE or marker not in (0, 254):
        return None
    if grade > _MAX_GRADE or not game_db.startswith(b"\xff" * 5, grade_at + 4):
        return None
    return grade


def _extension_flag(game_db: bytes, calendar_end: int, limit: int, selector: int) -> int | None:
    # A present extension must carry a complete matching club ordinal.
    extension = calendar_end + _YOUTH_EXTENSION_FLAG
    flag = game_db[extension] if extension < limit else -1
    if flag == 1 and (
        extension + 1 + _SELECTOR_BYTES > limit or read_u32(game_db, extension + 1) != selector
    ):
        return None
    return flag


def _secondary_club_grades(
    game_db: bytes,
    club_index: ClubIndex,
    floor: int,
    selector_ceiling: int,
    *,
    allow_calendar_variants: bool,
) -> dict[int, tuple[int, int | None]]:
    """Resolve unique secondary records to UIDs through their primary club ordinals."""
    club_uids = club_index.uid_by_club_index
    rows: dict[int, tuple[int, int] | None] = {}
    rows_with_extra_headers: dict[int, tuple[int, int] | None] = {}
    starts: list[tuple[int, int]] = []
    club_count = club_index.table_row_count if allow_calendar_variants else None
    consecutive_rows: dict[int, tuple[int, int] | None] = {}
    previous: tuple[int, int] | None = None
    overlapping: set[int] = set()
    for marker in _CALENDAR_SEPARATOR.finditer(game_db, floor + _CALENDAR_BYTES - _DATE_BYTES):
        second_calendar = marker.end()
        calendar_end = second_calendar + _CALENDAR_BYTES
        if calendar_end > len(game_db):
            break
        first_calendar = second_calendar - 1 - _CALENDAR_BYTES
        headers = _grade_headers(
            game_db,
            floor,
            first_calendar - _POST_LIST_HEADER_BYTES,
            selector_ceiling,
            allow_calendar_variants=allow_calendar_variants,
        )
        if not headers or not _valid_calendar(game_db, first_calendar):
            continue
        if allow_calendar_variants:
            calendars_match = _valid_calendar(game_db, second_calendar)
        else:
            calendars_match = (
                game_db[first_calendar : second_calendar - 1]
                == game_db[second_calendar:calendar_end]
            )
        if not calendars_match:
            continue
        prior = previous
        previous = (headers[0][1], calendar_end) if len(headers) == 1 else None
        # Keep every possible start as a boundary for other calendars, including
        # rows whose owner we cannot identify.
        starts.extend((start, calendar_end) for start, _ in headers)
        target_rows = rows
        if len(headers) != 1:
            if club_count is None:
                continue
            target_rows = rows_with_extra_headers
            headers = [header for header in headers if header[1] < club_count]
            if len(headers) != 1:
                # Long lists can reach back into the preceding club. Only use
                # the next ordinal after a single header, with no competing
                # forward ordinal. An independent row still takes precedence.
                if prior is None:
                    continue
                ordinal, end = prior
                forward = [(p, k) for p, k in headers if p >= end and k > ordinal]
                if len(forward) != 1 or forward[0][1] != ordinal + 1:
                    continue
                if all(p < end or k == ordinal + 1 for p, k in headers):
                    overlapping.add(calendar_end)
                headers = forward
                target_rows = consecutive_rows
        ((start, selector),) = headers
        if selector in club_uids:
            target_rows[selector] = None if selector in target_rows else (start, calendar_end)

    starts.sort()
    primary_youth_ratings = (
        {span.club_uid: span.youth_ratings for span in club_index.record_spans}
        if rows_with_extra_headers or consecutive_rows
        else {}
    )
    ratings: dict[int, tuple[int, int | None]] = {}
    # A candidate recovered from a collision cannot replace an independently matched row.
    candidates: dict[int, tuple[int, int, int, int]] = {}
    for selector, row in (consecutive_rows | rows_with_extra_headers | rows).items():
        if row is None:
            continue
        start, calendar_end = row
        next_row = bisect_right(starts, (start, len(game_db)))
        while next_row < len(starts) and starts[next_row][1] == calendar_end:
            next_row += 1
        limit = starts[next_row][0] if next_row < len(starts) else len(game_db)
        if calendar_end > limit:
            continue
        flag = _extension_flag(game_db, calendar_end, limit, selector)
        if flag is None:
            continue
        candidates[selector] = (start, calendar_end, flag, limit)

    # Only independent neighbors that passed boundary and ownership checks can
    # disambiguate an overlapping header.
    for selector, (start, calendar_end, flag, limit) in candidates.items():
        uid = club_uids[selector]
        needs_corroboration = selector not in rows
        if (
            selector in consecutive_rows
            and selector not in rows_with_extra_headers
            and selector not in rows
        ):
            # An alternative start can cut the preceding row short. Check its
            # extension up to this start and reject duplicate ordinals.
            preceding = rows.get(selector - 1)
            if (
                preceding is None
                or _extension_flag(game_db, preceding[1], start, selector - 1) is None
            ):
                continue
        # When every alternative overlaps the preceding calendar, consecutive
        # independent neighbors can establish ownership even if the ratings
        # differ between tables. Still require a complete youth group.
        following = candidates.get(selector + 1)
        bracketed = (
            calendar_end in overlapping
            and selector - 1 in rows
            and selector - 1 in candidates
            and selector + 1 in rows
            and following is not None
            and following[0] == limit
        )
        expected_youth_ratings = primary_youth_ratings.get(uid) if needs_corroboration else None
        if needs_corroboration and (
            expected_youth_ratings is None or max(expected_youth_ratings) > _MAX_GRADE
        ):
            continue
        youth_grade = (
            _youth_grade(
                game_db,
                calendar_end,
                flag,
                limit,
                allow_calendar_variants=allow_calendar_variants,
                expected_youth_ratings=None if bracketed else expected_youth_ratings,
            )
            if flag in (0, 1)
            else None
        )
        if needs_corroboration and youth_grade is None:
            continue
        ratings[uid] = (game_db[start + _SELECTOR_BYTES], youth_grade)
    return ratings


def read_club_facilities(
    game_db: bytes,
    club_index: ClubIndex,
    record_spans: Sequence[ClubRecordSpan],
    finance_layouts: FinanceLayouts,
    layout: FacilityByteLayout,
    managed_club_exists: bool,
    stadium_uid_by_ordinal: Mapping[int, int] | None = None,
    *,
    read_fm27_grades: bool = False,
    allow_calendar_variants: bool = False,
) -> tuple[tuple[ClubFacilities, ...], FacilityStats]:
    """Facilities ratings in club index order, with what the pass counted.

    A club whose record holds no finance chain yields no row, so a save whose clubs keep none
    yields an empty table. A club whose record ends before the rating would sit is counted as
    a club with a chain and yields no row either, which no club of any save measured does and
    which the checks see as a rating the offset did not land on. A rating outside the layout's
    range is returned exactly as stored, labelled UNKNOWN like any unnamed code, and counted:
    blanking it would hide the one measurement that says whether the offset still lands on the
    rating at all. A zero whose layout margin either side is all zero too belongs to a club
    that never filled the block the rating sits in: it is returned the same way, as a zero
    labelled UNKNOWN, but counted as unset rather than out of range, so the checks judge the
    offset on the clubs that do store a rating.

    `record_spans` are the spans the finance chains are searched in, as for
    `read_club_finances`.
    """
    chain_layout = finance_layouts.chains
    offset_after_chain = layout.offset_after_chain
    lowest_value, highest_value = layout.value_range
    unset_margin = layout.unset_margin
    span_by_club_uid = {span.club_uid: span for span in record_spans}
    grades = {}
    if read_fm27_grades and club_index.table_layout is not None and record_spans:
        grades = _secondary_club_grades(
            game_db,
            club_index,
            record_spans[-1].record_end,
            club_index.table_layout.count_range[1],
            allow_calendar_variants=allow_calendar_variants,
        )
    rows: list[ClubFacilities] = []
    clubs_with_series = 0
    in_range = 0
    unset = 0
    for club in club_index.clubs:
        span = span_by_club_uid.get(club.uid)
        if span is None or not searched_record(span, chain_layout):
            continue
        located_chain = locate_finance_chain(game_db, span, chain_layout)
        if located_chain is None:
            continue
        clubs_with_series += 1
        head, row_count, _chains_found = located_chain
        rating_offset = head + chain_layout.row_bytes * row_count + offset_after_chain
        if rating_offset >= min(span.record_end, len(game_db)):
            continue
        value = game_db[rating_offset]
        if lowest_value <= value <= highest_value:
            in_range += 1
        elif value == 0 and _unset_block(game_db, rating_offset, unset_margin, span.record_end):
            unset += 1
        academy = recruitment = None
        if span.youth_ratings is not None:
            academy_code, recruitment_code = span.youth_ratings
            academy = CodedValue.from_raw(AcademyCoaching, academy_code)
            recruitment = CodedValue.from_raw(YouthRecruitment, recruitment_code)
        training_stadium_uid = (
            stadium_uid_by_ordinal.get(span.training_stadium_ordinal)
            if stadium_uid_by_ordinal is not None and span.training_stadium_ordinal is not None
            else None
        )
        training_grade, youth_grade = grades.get(club.uid, (None, None))
        rows.append(
            ClubFacilities(
                club_uid=club.uid,
                club_name=club.name,
                corporate_facilities=CodedValue.from_raw(CorporateFacilities, value),
                academy_coaching=academy,
                youth_recruitment=recruitment,
                training_stadium_uid=training_stadium_uid,
                training_facilities=training_grade,
                youth_facilities=youth_grade,
            )
        )
    return (
        tuple(rows),
        FacilityStats(
            clubs_with_series=clubs_with_series,
            rows=len(rows),
            in_range=in_range,
            managed_club_exists=managed_club_exists,
            unset=unset,
        ),
    )


def _unset_block(game_db: bytes, rating_offset: int, margin: int, record_end: int) -> bool:
    """Whether the `margin` bytes either side of a zero rating, inside the record, are zero too."""
    block_end = rating_offset + margin + 1
    if block_end > min(record_end, len(game_db)):
        return False
    return not any(game_db[rating_offset - margin : block_end])
