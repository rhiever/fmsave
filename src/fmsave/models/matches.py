"""Per-match player records: what one player did in one match the save still holds.

Stored match histories may omit older matches and are not guaranteed season or career totals.
Rows do not mark their histories as truncated, so summing them can undercount a player's season.
Use `player_season_stats()` for the stored current-season totals. Records also cover club
friendlies, internationals and matches for a club's other teams.

A record's `competition_id` belongs to the **stage** id space, the same space `stages()`,
`fixtures()`, the league tables and `Suspension.competition_id` use, so all of them join.

The position is a bit mask. The labels available for that mask depend on the match layout.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from typing import ClassVar

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class MatchPosition(IntEnum):
    """Position labels used by the per-match reader.

    A member's value is its bit index in the match record's 16-bit position mask. FM27 builds
    27.1.1+2511875, 27.2.0+2531741, and 27.2.1+2536568 with game database schema 4000
    label the goalkeeper and 13 outfield positions.
    Wing-back labels identify the formation slots. Other supported layouts label the goalkeeper.
    Zero, combined, and unnamed masks read as UNKNOWN with their raw values kept.
    """

    UNKNOWN = -1
    GOALKEEPER = 0
    DEFENDER_RIGHT = 2
    DEFENDER_LEFT = 3
    DEFENDER_CENTRE = 4
    WING_BACK_RIGHT = 5
    WING_BACK_LEFT = 6
    DEFENSIVE_MIDFIELDER = 7
    MIDFIELDER_RIGHT = 8
    MIDFIELDER_LEFT = 9
    MIDFIELDER_CENTRE = 10
    ATTACKING_MIDFIELDER_RIGHT = 11
    ATTACKING_MIDFIELDER_LEFT = 12
    ATTACKING_MIDFIELDER_CENTRE = 13
    STRIKER_CENTRE = 14


@dataclass(frozen=True, slots=True)
class PlayerMatchStats:
    """One player's record of one match the save still holds.

    These rows are retained match histories, not guaranteed season or career totals. Older
    matches can be missing, and a row does not mark its history as truncated. Rows also cover
    club friendlies, internationals and matches for a club's other teams, so filter on
    `competition_id` before adding rows up.

    `competition_id` belongs to the **stage** id space, the same space `stages()`, `fixtures()`,
    the league tables and `Suspension.competition_id` use, so all of them join.

    Attributes:
        player_uid: Uid of the player the record belongs to, which is the player whose object
            holds it (unconfirmed).
        player_name: Denormalised name of player_uid (unconfirmed).
        date: The date the match was played.
        competition_id: Id of the competition, in the **stage** id space. It is stored on the
            record itself rather than reached through a stage.
        opponent_team_id: The opposing team's id, exactly as stored. It is a team id and never
            a club index, and a reserve or youth side has its own.
        opponent_club_uid: Uid of the club fielding the opposing team, or None when no club
            lists that team.
        opponent_club_name: Denormalised name of opponent_club_uid, or None when the team does
            not resolve.
        opponent_club_short_name: Denormalised short name of opponent_club_uid, or None when
            the team does not resolve.
        opponent_team_slot: The opposing team's slot in its club's team list, 0 for the first
            entry, or None when the team does not resolve (unconfirmed).
        has_stats: Whether the record holds statistics for the match. A record without them
            keeps the date, the competition and the opponent and nothing else, so every field
            below that can be None is None when this is false. On the saves measured, such a
            record is a match of his team that he did not play in (unconfirmed).
        position: The position played, as a coded value over the mask the record stores. See
            `MatchPosition` for layout coverage. Unnamed masks keep their raw value and read as
            UNKNOWN. None when the save holds no statistics for the match.
        minutes: Minutes played, or None when the save holds no statistics for the match.
        entered_at_minute: The minute the player came on as a substitute. None for starters
            or when the save holds no statistics for the match.
        left_at_minute: The minute the player left the pitch. None when the player stayed on
            until the final whistle or the save holds no statistics for the match. Use
            `has_stats` to distinguish these cases.
        goals: Goals scored, or None when the save holds no statistics for the match.
        assists: Assists, or None when the save holds no statistics for the match.
        rating: The retained match rating to one decimal place. None when the save stores
            zero or holds no statistics for the match. The full match report can show a
            rating when retained history has none, and its rating can differ by one tenth
            (unconfirmed).
        passes_attempted: Passes attempted, or None when the save holds no statistics for the
            match (unconfirmed).
        passes_completed: Passes completed, or None when the save holds no statistics for the
            match (unconfirmed).
        stats_in_range: fmsave's own sanity flag, not a value the save stores: true when the
            save holds this match's statistics and its minutes, rating and goals are all inside
            the bounds a match can reach. A false flag never blanks a value; every number is
            kept exactly as stored so a caller can see what the save holds (unconfirmed).
        unknown: Numeric fields with no known meaning. "role_code" moves with the position
            played but its meaning is not established, and it is absent from the mapping for a
            match the save holds no statistics for; "tag" is stored beside the date and is
            always read; "rating_raw" is the stored rating, kept only where it is zero, which
            is the one value `rating` itself cannot carry (unconfirmed).
    """

    player_uid: int
    player_name: str | None
    date: datetime.date
    competition_id: int
    opponent_team_id: int
    opponent_club_uid: int | None
    opponent_club_name: str | None
    opponent_club_short_name: str | None
    opponent_team_slot: int | None
    has_stats: bool
    position: CodedValue[MatchPosition] | None
    minutes: int | None
    left_at_minute: int | None
    goals: int | None
    assists: int | None
    rating: float | None
    passes_attempted: int | None
    passes_completed: int | None
    stats_in_range: bool
    unknown: Mapping[str, int]
    entered_at_minute: int | None = field(default=None, kw_only=True)

    UNKNOWN_KEYS: ClassVar[tuple[str, ...]] = ("tag", "role_code", "rating_raw")


# FM26 match screens matched assists, minutes played and substitution departure
# minutes. FM27 uses the same match-record fields.
register_field_statuses(
    PlayerMatchStats,
    verified=(
        "date",
        "competition_id",
        "opponent_team_id",
        "opponent_club_uid",
        "opponent_club_name",
        "opponent_club_short_name",
        "position",
        "goals",
        "assists",
        "minutes",
        "left_at_minute",
        "entered_at_minute",
    ),
    unconfirmed=(
        "player_uid",
        "player_name",
        "opponent_team_slot",
        "has_stats",
        "rating",
        "passes_attempted",
        "passes_completed",
        "stats_in_range",
        "unknown",
    ),
)
