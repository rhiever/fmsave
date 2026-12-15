"""Saved competition objectives for the managed club."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class CompetitionObjectiveKind(IntEnum):
    """Kinds matched to objectives shown in Club Vision."""

    UNKNOWN = -1
    CHALLENGE_FOR_CUP = 265
    REACH_LATTER_STAGES = 1802
    REACH_KNOCKOUT_STAGE = 1803
    BE_COMPETITIVE = 1825
    CHALLENGE_FOR_LEAGUE_TITLE = 2565
    AVOID_RELEGATION = 2596


@dataclass(frozen=True, slots=True)
class CompetitionObjective:
    """One saved competition objective with a resolved competition.

    Attributes:
        club_uid: The UID of the managed club (unconfirmed).
        kind: The objective kind, or UNKNOWN, and its stored code (unconfirmed).
        competition_id: The competition's save-local ID from `competitions()` (unconfirmed).
        competition_name: The name from the supplied competition name map, when available
            (unconfirmed).
        audience_code: The raw objective group code (unconfirmed).
    """

    club_uid: int
    kind: CodedValue[CompetitionObjectiveKind]
    competition_id: int
    competition_name: str | None
    audience_code: int


register_field_statuses(
    CompetitionObjective,
    unconfirmed=("club_uid", "kind", "competition_id", "competition_name", "audience_code"),
)
