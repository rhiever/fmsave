"""Clubs and the teams they field."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import ClassVar

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class ClubGender(IntEnum):
    """The gender code stored for a club."""

    UNKNOWN = -1
    MEN = 0
    WOMEN = 1


class TeamType(IntEnum):
    """Observed FM27 team types. The labels are unconfirmed."""

    UNKNOWN = -1
    FIRST_TEAM = 0
    RESERVES = 1
    B_TEAM = 3
    U23 = 9
    U21 = 10
    U19 = 11
    U18 = 12
    C_TEAM = 13
    AMATEUR = 14
    TEAM_II = 15
    TEAM_2 = 16
    TEAM_III = 17
    U20 = 18


@dataclass(frozen=True, slots=True)
class Team:
    """One team in a club's team list.

    A club's team list holds its own stored team slots, in stored order, then the teams it
    fields at the clubs it controls, such as a B or C team stored as a club of its own.
    FM27 validation reports verify the age limit and custom names when the complete
    team table decodes and matches the club records.

    Attributes:
        team_id: The team's id, which player records use to name their team (unconfirmed).
        slot: Position in the club's team list, 0 for the first entry. Use team_type
            to distinguish sides where it is available (unconfirmed).
        club_uid: Uid of the club whose record stores this team: the club listing it for its
            own teams, and the affiliate club itself for an affiliate team (unconfirmed).
        is_affiliate: Whether the team belongs to an affiliate club the listing club controls
            (unconfirmed).
        team_type: Stored team type, or None when the metadata table cannot be read.
            Unknown types retain their raw code (unconfirmed).
        raw_max_age: Stored age limit code, or None when unavailable (unconfirmed).
        name: Custom long team name, or None when none is stored or available (unconfirmed).
        short_name: Custom short team name, or None when none is stored or available
            (unconfirmed).
    """

    COMPUTED_FIELDS: ClassVar[tuple[str, ...]] = ("max_age",)

    team_id: int
    slot: int
    club_uid: int
    is_affiliate: bool
    team_type: CodedValue[TeamType] | None = None
    raw_max_age: int | None = None
    name: str | None = None
    short_name: str | None = None

    @property
    def max_age(self) -> int | None:
        """Age limit in years, or None for unavailable, 100, or 255 (unconfirmed)."""
        return None if self.raw_max_age in (100, 255) else self.raw_max_age


@dataclass(frozen=True, slots=True)
class Club:
    """A club from the save's game database.

    Club names are not unique: look clubs up by uid.

    Attributes:
        uid: fmsave's join key for this club within the save. The value 0 is valid. Use
            unique_id to match clubs across careers (unconfirmed).
        name: Full club name (unconfirmed).
        short_name: Short club name (unconfirmed).
        nation_id: Save-local id of the nation whose league the club plays in, or None when the
            game stores no such nation, as for some school, university and amateur clubs
            (unconfirmed).
        fa_nation_id: Save-local id of the nation whose football association the club belongs to. It
            can differ from nation_id and is None when the save stores no such association
            (unconfirmed).
        city_id: Id of the club's city, or None when the save stores the missing-id marker
            instead (unconfirmed).
        teams: The club's own teams in stored order, including slots no player is registered
            with, then the teams of the affiliate clubs it controls; an empty tuple when the
            team list cannot be read (unconfirmed).
        parent_club_uid: Uid of the club that controls this one, when another club lists one
            of this club's teams among its affiliate teams, else None (unconfirmed).
        parent_club_name: Denormalised full name of parent_club_uid; None wherever
            parent_club_uid is (unconfirmed).
        reputation: Club reputation from 1 to 10000, or None when it cannot be read.
        last_league_position: League position at the end of the last completed season, or
            None when it cannot be read. It is not the position in the current table.
        unique_id: The club's Unique ID in the game database, for matching across separate
            careers. None when it cannot be read (unconfirmed).
        gender: The club's stored gender code, or None when no team list parses. Unknown
            codes keep their raw value (unconfirmed).
    """

    uid: int
    name: str
    short_name: str
    nation_id: int | None
    fa_nation_id: int | None
    city_id: int | None
    teams: tuple[Team, ...]
    parent_club_uid: int | None
    parent_club_name: str | None
    reputation: int | None
    last_league_position: int | None
    unique_id: int | None = None
    gender: CodedValue[ClubGender] | None = None


register_field_statuses(
    Team,
    unconfirmed=(
        "team_id",
        "slot",
        "club_uid",
        "is_affiliate",
        "team_type",
        "raw_max_age",
        "name",
        "short_name",
        "max_age",
    ),
)
register_field_statuses(
    Club,
    verified=("reputation", "last_league_position"),
    unconfirmed=(
        "uid",
        "unique_id",
        "gender",
        "name",
        "short_name",
        "nation_id",
        "fa_nation_id",
        "city_id",
        "teams",
        "parent_club_uid",
        "parent_club_name",
    ),
)
