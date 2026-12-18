"""In-memory stadium table fragments for tests, written from observed format facts.

This module must never import fmsave: a wrong offset inside fmsave has to fail tests built
here. All names are fictional.

A row is 181 bytes when it carries no inline name. A named row sets bit 0x10 of the flags
byte, writes a u32 name length where the unnamed row's last 23 bytes begin, then the name, and
then those 23 bytes, so it is 185 bytes plus the name.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence

from tests.fixtures.container import packed_date

# The date every stadium row that carries no date holds: day 1 of 1900, which is before the
# earliest year a game date decodes, so it reads as no date at all.
NULL_DATE = packed_date(1, 1900)

# The row length of a stadium that carries no inline name, and the bytes a named row adds on
# top of that plus its name: the u32 length in front of the text.
STADIUM_ROW_BYTES = 181
STADIUM_NAME_LENGTH_BYTES = 4
# Bit 0x10 of the flags byte at +156 says the row carries its name inline.
STADIUM_INLINE_NAME_FLAG = 0x10
# The u32 an owner field holds when the ground belongs to no club.
STADIUM_NO_OWNER = 0xFFFFFFFF
# The closing header's bytes after the next ordinal and two allocation uid words.
STADIUM_CLOSING_MARKER = b"\x00\x00\x00\x00\x01"
STADIUM_TABLE_LEADING_BYTES = 64
STADIUM_TABLE_TRAILING_BYTES = 32

# Where each field sits inside a row, counted from the row start.
_ORDINAL_AT = 0
_UID_AT = 4
_ZERO_BYTE_AT = 12
_ALL_SEATER_AT = 13
_U17_AT = 17
_EXPANSION_AT = 21
_U25_AT = 25
_OWNER_AT = 29
_B33_AT = 33
_CAPACITY_AT = 34
_PITCH_AT = 38
_BUILT_AT = 50
_REBUILT_AT = 54
_DATE_58_AT = 58
_PITCH_MINIMUM_AT = 67
_PITCH_MAXIMUM_AT = 71
_FLAGS_AT = 156
_NAME_LENGTH_AT = 158


def stadium_row_bytes(
    *,
    ordinal: int,
    uid: int,
    all_seater: int,
    expansion: int,
    owner_club_index: int | None,
    capacity: int,
    pitch: tuple[int, int] = (1050, 680),
    pitch_minimum: tuple[int, int] = (900, 550),
    pitch_maximum: tuple[int, int] = (1200, 900),
    built: bytes = NULL_DATE,
    rebuilt: bytes = NULL_DATE,
    date_58: bytes = NULL_DATE,
    u17: int = 0,
    u25: int = 0,
    b33: int = 0,
    flags: int = 0,
    name: str | None = None,
) -> bytes:
    """One stadium body with its ordinal and uid for `stadium_table_bytes`.

    `owner_club_index=None` writes the no-owner word. With a `name`, bit 0x10 of the flags
    byte is set, the name's byte length is written at +158 and the name at +162, and the row
    is 185 bytes plus the name; without one the row is 181 bytes.
    """
    name_bytes = b"" if name is None else name.encode("utf-8")
    written_flags = flags | (STADIUM_INLINE_NAME_FLAG if name is not None else 0)
    row = bytearray(STADIUM_ROW_BYTES)
    struct.pack_into("<III", row, _ORDINAL_AT, ordinal, uid, uid)
    row[_ZERO_BYTE_AT] = 0
    struct.pack_into("<IIII", row, _ALL_SEATER_AT, all_seater, u17, expansion, u25)
    struct.pack_into(
        "<I", row, _OWNER_AT, STADIUM_NO_OWNER if owner_club_index is None else owner_club_index
    )
    row[_B33_AT] = b33
    struct.pack_into("<I", row, _CAPACITY_AT, capacity)
    struct.pack_into("<HH", row, _PITCH_AT, *pitch)
    row[_BUILT_AT : _BUILT_AT + len(built)] = built
    row[_REBUILT_AT : _REBUILT_AT + len(rebuilt)] = rebuilt
    row[_DATE_58_AT : _DATE_58_AT + len(date_58)] = date_58
    struct.pack_into("<HH", row, _PITCH_MINIMUM_AT, *pitch_minimum)
    struct.pack_into("<HH", row, _PITCH_MAXIMUM_AT, *pitch_maximum)
    row[_FLAGS_AT] = written_flags
    if name is None:
        return bytes(row)
    # The 23 bytes an unnamed row holds from +158 move to after the name, behind its length.
    tail = bytes(row[_NAME_LENGTH_AT:])
    return bytes(row[:_NAME_LENGTH_AT]) + struct.pack("<I", len(name_bytes)) + name_bytes + tail


def stadium_table_bytes(
    rows: Sequence[bytes],
    *,
    leading_bytes: int = STADIUM_TABLE_LEADING_BYTES,
    trailing_bytes: int = STADIUM_TABLE_TRAILING_BYTES,
) -> bytes:
    """Write each body's uid at the boundary that follows it."""
    next_ordinal = 1 if not rows else struct.unpack_from("<I", rows[-1], 0)[0] + 1
    previous_uid = 0 if not rows else max(0, struct.unpack_from("<I", rows[0], _UID_AT)[0] - 1)
    framed = bytearray(leading_bytes)
    for row in rows:
        ordinal, uid = struct.unpack_from("<II", row)
        framed += struct.pack("<III", ordinal, previous_uid, previous_uid) + row[_ZERO_BYTE_AT:]
        previous_uid = uid
    framed += struct.pack("<III", next_ordinal, previous_uid, previous_uid)
    framed += STADIUM_CLOSING_MARKER + struct.pack("<I", previous_uid)
    framed += bytes(trailing_bytes)
    return bytes(framed)


# The example table: 102 rows, ordinals 0 to 101, whose uids run from the base. Row 0 is the
# unnamed ground every table starts with, one row before the run of ordinals 1, 2, 3 the
# table is found by. Row 10 is a fully filled ground owned by the first club, row 20 belongs
# to the second and stores no capacity, row 30 names a club index no club record holds, row 99
# has no owner at all, row 100 carries an inline name, and row 101 is an ordinary unnamed
# ground.
CAREER_STADIUM_UID_BASE = 610_000
CAREER_FIRST_STADIUM_ORDINAL = 0
CAREER_STADIUM_ROW_COUNT = 102
CAREER_NAMED_STADIUM_ORDINAL = 100
CAREER_LAST_STADIUM_ORDINAL = 101
CAREER_NAMED_STADIUM = "Example Park"
CAREER_STADIUM_BUILT_DAY = 100
CAREER_STADIUM_BUILT_YEAR = 1950
CAREER_STADIUM_REBUILT_DAY = 50
CAREER_STADIUM_REBUILT_YEAR = 1990
CAREER_STADIUM_U17 = 5_000
CAREER_STADIUM_U25 = 4_000
CAREER_STADIUM_B33 = 10
# Club indexes the example club records hold, and one no club record holds at all.
FIRST_OWNER_CLUB_INDEX = 1
SECOND_OWNER_CLUB_INDEX = 2
UNLISTED_OWNER_CLUB_INDEX = 3


def career_stadium_rows() -> list[bytes]:
    """The example table's 102 rows, in ordinal order."""
    rows: list[bytes] = []
    for ordinal in range(CAREER_FIRST_STADIUM_ORDINAL, CAREER_LAST_STADIUM_ORDINAL + 1):
        uid = CAREER_STADIUM_UID_BASE + ordinal
        if ordinal == 10:
            rows.append(
                stadium_row_bytes(
                    ordinal=ordinal,
                    uid=uid,
                    all_seater=5_010,
                    expansion=6_010,
                    owner_club_index=FIRST_OWNER_CLUB_INDEX,
                    capacity=5_010,
                    built=packed_date(CAREER_STADIUM_BUILT_DAY, CAREER_STADIUM_BUILT_YEAR),
                    rebuilt=packed_date(CAREER_STADIUM_REBUILT_DAY, CAREER_STADIUM_REBUILT_YEAR),
                    u17=CAREER_STADIUM_U17,
                    u25=CAREER_STADIUM_U25,
                    b33=CAREER_STADIUM_B33,
                )
            )
            continue
        owner_club_index = None
        if ordinal == 20:
            owner_club_index = SECOND_OWNER_CLUB_INDEX
        elif ordinal == 30:
            owner_club_index = UNLISTED_OWNER_CLUB_INDEX
        rows.append(
            stadium_row_bytes(
                ordinal=ordinal,
                uid=uid,
                all_seater=5_000 + ordinal,
                expansion=6_000 + ordinal,
                owner_club_index=owner_club_index,
                capacity=0,
                name=(CAREER_NAMED_STADIUM if ordinal == CAREER_NAMED_STADIUM_ORDINAL else None),
            )
        )
    return rows


def hotfix_stadium_row(row: bytes) -> bytes:
    """Adapt a full-length fictional stadium row to the hotfix layout."""
    shifted = row[:62] + bytes(3) + row[62:]
    return shifted[:79] + b"\x01" + shifted[80:]
