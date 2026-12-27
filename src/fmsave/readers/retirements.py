"""Read the current retirement announcements from the retirement manager."""

from __future__ import annotations

import warnings
from datetime import date

from fmsave._errors import CorruptSaveError, ReaderCheckWarning
from fmsave._scan import decode_date, read_u32
from fmsave.readers._common import section_label

RETIREMENT_SECTION = "retirement_manager"
RETIREMENT_SCHEMA = 2
_SECTION_HEADER_SIZE = 8
_COUNT_SIZE = 4
_RETIREMENT_RECORD_SIZE = 24
_LIST_RECORD_SIZES = (
    10,
    10,
    _RETIREMENT_RECORD_SIZE,
    _RETIREMENT_RECORD_SIZE,
    _RETIREMENT_RECORD_SIZE,
)
_ANNOUNCED_LIST_INDEX = 3
_RETIREMENT_TAG = 2


def read_announced_retirements(
    section: bytes, game_date: date, file_name: str
) -> tuple[dict[int, tuple[date, date]], dict[str, int]]:
    """Read person indexes and dates for announcements in effect on the save date."""
    label = section_label(file_name, RETIREMENT_SECTION)
    cursor = _SECTION_HEADER_SIZE
    announced_start = announced_end = 0
    for list_index, row_size in enumerate(_LIST_RECORD_SIZES):
        count = read_u32(section, cursor)
        start = cursor + _COUNT_SIZE
        cursor = start + count * row_size
        if cursor > len(section):
            raise CorruptSaveError(f"{label}: a retirement list runs past the end of the section")
        if list_index == _ANNOUNCED_LIST_INDEX:
            announced_start, announced_end = start, cursor

    retirements: dict[int, tuple[date, date]] = {}
    conflicts: set[int] = set()
    unreadable_dates = 0
    for offset in range(announced_start, announced_end, _RETIREMENT_RECORD_SIZE):
        if section[offset] != _RETIREMENT_TAG:
            raise CorruptSaveError(f"{label}: an announced retirement has an unexpected row tag")
        announced_on = decode_date(section, offset + 17)
        retires_on = decode_date(section, offset + 13)
        if announced_on is None or retires_on is None:
            unreadable_dates += 1
        elif announced_on <= game_date < retires_on:
            pindex = read_u32(section, offset + 1) - 1
            dates = announced_on, retires_on
            if retirements.setdefault(pindex, dates) != dates:
                conflicts.add(pindex)
    anomalies: dict[str, int] = {}
    if unreadable_dates:
        anomalies["retirement_rows_with_unreadable_dates"] = unreadable_dates
        warnings.warn(
            f"{label}: omitted {unreadable_dates} retirement announcements with an unreadable date",
            ReaderCheckWarning,
            stacklevel=2,
        )
    if conflicts:
        anomalies["people_with_conflicting_retirement_dates"] = len(conflicts)
        for pindex in conflicts:
            del retirements[pindex]
        warnings.warn(
            f"{label}: omitted retirement dates for {len(conflicts)} people with conflicting dates",
            ReaderCheckWarning,
            stacklevel=2,
        )
    return retirements, anomalies
