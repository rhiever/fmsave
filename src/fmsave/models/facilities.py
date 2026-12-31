"""The facilities ratings a club's own record carries.

One row per club that keeps a monthly finance series, which is the clubs of the one or two
league nations a save tracks rather than every club it holds. The game's Facilities screen shows the
corporate rating as a word, and the save keeps it as a number.

**Every code from 0 to 20 has a word.** Nineteen were read off a club's own Facilities
screen, one club per code, and the words rise with the number: several numbers share a word,
which is what a rating shown as a word rather than a number looks like. Two more are named
because they are bracketed, not because a pattern was extrapolated. A code outside that range
is `UNKNOWN` and keeps its raw number: a word nobody has seen displayed is silently wrong where
a raw number is plainly incomplete.

The counted FM27 club table also supplies both academy ratings when the club stores them.
Each academy code keeps its raw value, with labels for the codes matched to screen text.
A stored FM27 training ground can be joined to its UID in the stadium table.
Recognized secondary club records in FM27 27.1.1, 27.2.0, and 27.2.1 carry Training and Youth
Facilities scores from 0 to 20 on the game's editor scale.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from types import MappingProxyType

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class CorporateFacilities(IntEnum):
    """How good a club's corporate facilities are, in the game's own words.

    A member's value is one code its word was displayed against; every code the word covers
    reads as that member and keeps its own raw number.

    **Twenty codes are named by a screen.** A club's Facilities screen displayed each word
    against that exact stored number. FM26 screens named fifteen: 1 and 2 Basic, 5
    Fairly Basic, 6, 7 and 9 Adequate, 10, 11 and 12 Average, 13 and 15 Good, and 17, 18, 19
    and 20 Excellent. FM27 screens also show 0 None, 3 and 4 Fairly Basic, 14 Good, and
    16 Excellent. FM27 checks reproduced several of the FM26 labels.

    Code 8 sits between 7 and 9, both displayed Adequate, so it takes the same label.

    **NONE is 0.** The club whose screen showed None stores a zero in an otherwise empty block,
    which is how a club that has no corporate facilities at all reads.
    """

    UNKNOWN = -1
    NONE = 0
    BASIC = 1
    FAIRLY_BASIC = 5
    ADEQUATE = 6
    AVERAGE = 10
    GOOD = 13
    EXCELLENT = 17

    @classmethod
    def _missing_(cls, value: object) -> CorporateFacilities | None:
        """The further codes each word covers, and no other code."""
        return _FURTHER_CODES.get(value) if isinstance(value, int) else None


# Additional codes that share an observed label, including the bracketed code 8.
_FURTHER_CODES: Mapping[int, CorporateFacilities] = MappingProxyType(
    {
        2: CorporateFacilities.BASIC,
        3: CorporateFacilities.FAIRLY_BASIC,
        4: CorporateFacilities.FAIRLY_BASIC,
        7: CorporateFacilities.ADEQUATE,
        8: CorporateFacilities.ADEQUATE,
        9: CorporateFacilities.ADEQUATE,
        11: CorporateFacilities.AVERAGE,
        12: CorporateFacilities.AVERAGE,
        14: CorporateFacilities.GOOD,
        15: CorporateFacilities.GOOD,
        16: CorporateFacilities.EXCELLENT,
        18: CorporateFacilities.EXCELLENT,
        19: CorporateFacilities.EXCELLENT,
        20: CorporateFacilities.EXCELLENT,
    }
)


class AcademyCoaching(IntEnum):
    """The club's Academy Coaching rating as shown in Facilities."""

    UNKNOWN = -1
    BASIC = 1
    AVERAGE = 9
    ADEQUATE = 11
    GOOD = 14
    EXCELLENT = 17
    EXCEPTIONAL = 20

    @classmethod
    def _missing_(cls, value: object) -> AcademyCoaching | None:
        if value == 8:
            return cls.AVERAGE
        if value in (12, 13):
            return cls.ADEQUATE
        if value in (15, 16):
            return cls.GOOD
        if value in (18, 19):
            return cls.EXCELLENT
        return None


class YouthRecruitment(IntEnum):
    """The club's Youth Recruitment rating as shown in Facilities."""

    UNKNOWN = -1
    LIMITED = 1
    FAIRLY_BASIC = 8
    ABOVE_AVERAGE = 12
    GOOD = 15
    EXCELLENT = 18
    EXCEPTIONAL = 20

    @classmethod
    def _missing_(cls, value: object) -> YouthRecruitment | None:
        if value in (13, 14):
            return cls.ABOVE_AVERAGE
        if value == 16:
            return cls.GOOD
        if value in (17, 19):
            return cls.EXCELLENT
        return None


@dataclass(frozen=True, slots=True)
class ClubFacilities:
    """One club's facility ratings, as its own record stores them.

    Attributes:
        club_uid: Uid of the club (unconfirmed).
        club_name: Denormalised full name of club_uid (unconfirmed).
        corporate_facilities: How good the club's corporate facilities are. Every code from 0
            to 20 carries a word, and a code outside that range is UNKNOWN with the raw number
            kept. A club that stores no rating reads NONE with raw 0, as its screen shows.
        academy_coaching: The Academy Coaching rating, or None when unavailable (unconfirmed).
        youth_recruitment: The Youth Recruitment rating, or None when unavailable (unconfirmed).
        training_stadium_uid: UID of the Training Stadium in FM27, or None when unavailable
            (unconfirmed).
        training_facilities: Training Facilities score from 0 to 20 on supported FM27
            saves, or None when the club's grade is unavailable (unconfirmed).
        youth_facilities: Youth Facilities score from 0 to 20 on supported FM27 saves,
            or None when the club's grade is unavailable (unconfirmed).
    """

    club_uid: int
    club_name: str
    corporate_facilities: CodedValue[CorporateFacilities]
    academy_coaching: CodedValue[AcademyCoaching] | None = None
    youth_recruitment: CodedValue[YouthRecruitment] | None = None
    training_stadium_uid: int | None = None
    training_facilities: int | None = None
    youth_facilities: int | None = None


# The global registry describes FM26. FM27 validation checks its build and schemas separately.
register_field_statuses(
    ClubFacilities,
    verified=("corporate_facilities",),
    unconfirmed=(
        "club_uid",
        "club_name",
        "academy_coaching",
        "youth_recruitment",
        "training_stadium_uid",
        "training_facilities",
        "youth_facilities",
    ),
)
