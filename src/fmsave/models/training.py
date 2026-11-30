"""Training calendars, saved schedules and mentoring groups of the club a manager runs.

The save keeps one calendar per **team**, not one per club: the first team, the reserves, the
youth side and the teams the club fields at the clubs it controls each have their own, and no
club but the managed one has any at all. So the rows here are the teams of one club, and each
carries the team it belongs to.

**Which week runs which schedule is settled.** The save writes each week as its start date
followed by a schedule name, and the name belongs to the date written before it: a manager's
own Training screen showed the same schedule against the same week for four consecutive weeks,
where pairing each name with the following week -- what one earlier reader of this format did
-- would have been a week out on every one of them. The week's own start date is not in doubt
either: consecutive weeks step exactly seven days on every pair of every calendar measured.

**Each week also holds its seven days, three sessions a day**, in the order the Training
screen lists them. A session keeps its stored code and uses the label confirmed for that
edition. A code without a confirmed label reads as `TrainingSession.UNKNOWN`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import IntEnum
from typing import ClassVar

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class CoachingCategory(IntEnum):
    """An FM27 Coach Assignments category identified by its flag position."""

    UNKNOWN = -1
    FITNESS = 0
    GOALKEEPING = 1
    DEFENDING_TACTICAL = 2
    DEFENDING_TECHNICAL = 3
    POSSESSION_TACTICAL = 4
    POSSESSION_TECHNICAL = 5
    ATTACKING_TACTICAL = 6
    ATTACKING_TECHNICAL = 7
    SET_PIECES = 8


@dataclass(frozen=True, slots=True)
class CoachAssignment:
    """A coach's checked categories for one team.

    Attributes:
        staff_uid: Save-local staff UID, or None if the person's header is unresolved (unconfirmed).
        person_selector: The coach's reference in the training entry (unconfirmed).
        categories: Checked categories, empty when the coach has none. Raw codes are the
            category flag indexes (unconfirmed).
    """

    staff_uid: int | None
    person_selector: int
    categories: tuple[CodedValue[CoachingCategory], ...]


class TrainingSession(IntEnum):
    """What a training session is, as shown on the game's training calendar.

    FM26 and FM27 use different codes. Existing members keep their FM27 values, and
    members verified only on FM26 use negative values outside the stored range. Use
    `CodedValue.raw` for the original code in either edition.

    Both FM26 codes 13 and 14 display the day's fixture and are labelled MATCH. Unknown
    codes keep their original number and use the UNKNOWN label.
    """

    UNKNOWN = -1
    OUTFIELD = -2
    ATTACKING = -3
    PHYSICAL = -4
    RESISTANCE = -5
    MATCH_FOCUS = -6
    PASSING_STYLE = 0
    BUILD_UP = 1
    CHANCE_CREATION = 2
    PRESSING_INTENSITY = 5
    PRESSING_TRAP = 6
    REST = 300
    RECOVERY = 301
    LIGHT_CONDITIONING = 302
    CONDITIONING = 303
    TRAVEL = 402
    MATCH = 500


@dataclass(frozen=True, slots=True)
class TrainingDay:
    """One day of a week of a team's training calendar.

    Attributes:
        day: The date, which is the week's start plus the day's place in the week; None when
            the week's start does not decode.
        sessions: The day's three sessions in the order the Training screen lists them, top to
            bottom. Each session keeps its raw code alongside the label for its edition.
    """

    day: date | None
    sessions: tuple[CodedValue[TrainingSession], ...]


@dataclass(frozen=True, slots=True)
class TrainingWeek:
    """One week of a team's training calendar.

    Attributes:
        week_start: The day the week starts, None when the stored date does not decode.
        schedule_name: Name of the schedule the week runs, exactly as the save holds it. A
            schedule is a user's own file, so this is whatever it was called.
        days: The week's seven days in calendar order, starting on `week_start`. Empty when a
            week is built from only its start and name.
    """

    week_start: date | None
    schedule_name: str
    days: tuple[TrainingDay, ...] = ()


@dataclass(frozen=True, slots=True)
class TrainingSchedule:
    """One schedule the save keeps in the manager's own library of saved schedules.

    Attributes:
        folder: The folder the schedule is filed under (unconfirmed).
        name: The schedule's name (unconfirmed).
        unknown: Numeric fields with no known meaning: the id the save stores with the
            schedule, which is not the key a week's name is matched on. Where the save stores
            the same schedule twice, the copies differ only in this id (unconfirmed).
    """

    folder: str
    name: str
    unknown: Mapping[str, int]

    UNKNOWN_KEYS: ClassVar[tuple[str, ...]] = ("schedule_id",)


@dataclass(frozen=True, slots=True)
class TeamTraining:
    """One team's training calendar, with the library of schedules the save holds beside it.

    Attributes:
        team_id: The team whose calendar this is, as the save stores it.
        club_uid: Uid of the club that fields `team_id`, None for a team no club lists. For a
            team the managed club fields at a club it controls, this is the managed club.
        club_name: Denormalised full name of club_uid.
        team_slot: The team's place in that club's own team list, 0 for its first team; None
            when the team resolves to no club. Which side each slot is, such as a reserve or
            a youth team, is not known (unconfirmed).
        weeks: Every week of the calendar, in stored order, running from before the save's
            date to well after it.
        schedule_library: The schedules the manager has saved, in stored order, or None when
            reading the library is unsupported. An empty tuple means an observed empty library.
            One library is stored per save rather than per team, so every row carries the same
            one. It holds only saved schedules: the game's own built-in ones are not in it, although a
            week may well name one. **The save may store a schedule more than once**: most
            saves measured hold twice as many entries as the Schedules screen lists, the same
            schedules over under two runs of ids, so count the distinct `(folder, name)` pairs
            rather than the entries to compare with a screen (unconfirmed).
        coach_assignments: The stored staff entries for this team and their checked categories,
            in stored order. May include unassigned staff absent from the in-game screen.
            None when the assignments cannot be decoded, including on FM26. An empty tuple
            means the team has no stored entries (unconfirmed).
    """

    team_id: int
    club_uid: int | None
    club_name: str | None
    team_slot: int | None
    weeks: tuple[TrainingWeek, ...]
    schedule_library: tuple[TrainingSchedule, ...] | None
    coach_assignments: tuple[CoachAssignment, ...] | None = None


@dataclass(frozen=True, slots=True)
class MentoringGroup:
    """One mentoring group of one team of the managed club.

    Attributes:
        team_id: The team the group belongs to, as the save stores it.
        club_uid: Uid of the club that fields `team_id`, None for a team no club lists.
        club_name: Denormalised full name of club_uid.
        team_slot: The team's place in that club's own team list, 0 for its first team; None
            when the team resolves to no club (unconfirmed).
        group_number: The number the save stores with the group, which runs from one up
            within a team (unconfirmed).
        label: The group's label as the save stores it: the game's default wording with its
            number, or the name the group was given in game.
        member_uids: Uid of each member, in stored order, None for a member whose stored
            selector names no player record.
        member_names: Denormalised name of each entry of `member_uids`, aligned with it and
            None wherever that uid is.
    """

    team_id: int
    club_uid: int | None
    club_name: str | None
    team_slot: int | None
    group_number: int
    label: str
    member_uids: tuple[int | None, ...]
    member_names: tuple[str | None, ...]


# The date is pinned by the seven-day step holding on every pair of every calendar, and the
# name beside it by a Training screen: four consecutive weeks showed the schedule this pairing
# gives them and not the one the other pairing would. The team key and its club join are
# structural: every block's team is a team of the managed club and each appears once. The slot
# is the club record's own order, which no screen has named.
register_field_statuses(
    TrainingWeek,
    verified=("week_start", "schedule_name", "days"),
)
# The training calendar matched the dates and session order over three weeks in FM27 and
# four weeks in FM26. Each layout labels only the codes confirmed on its own edition.
register_field_statuses(
    TrainingDay,
    verified=("day", "sessions"),
)
register_field_statuses(
    TrainingSchedule,
    unconfirmed=("folder", "name", "unknown"),
)
register_field_statuses(
    TeamTraining,
    verified=("team_id", "club_uid", "club_name", "weeks"),
    unconfirmed=("team_slot", "schedule_library", "coach_assignments"),
)
register_field_statuses(
    CoachAssignment,
    unconfirmed=("staff_uid", "person_selector", "categories"),
)
register_field_statuses(
    MentoringGroup,
    verified=(
        "team_id",
        "club_uid",
        "club_name",
        "label",
        "member_uids",
        "member_names",
    ),
    unconfirmed=("team_slot", "group_number"),
)
