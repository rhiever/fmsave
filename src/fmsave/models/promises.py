"""Promises made to players by a human manager."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import IntEnum

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class PromiseKind(IntEnum):
    """A kind of promise shown on a player's Promises screen."""

    UNKNOWN = -1
    PLAYING_TIME = 1
    PREFERRED_POSITION_AND_ROLE = 208


@dataclass(frozen=True, slots=True)
class PlayerPromise:
    """One saved promise to a player from the human manager at the managed club.

    Attributes:
        club_uid: The managed club's UID (unconfirmed).
        player_uid: The recipient's player UID, or None when the link cannot be resolved
            (unconfirmed).
        kind: The stored promise kind. Unnamed codes keep their raw numbers (unconfirmed).
        made_on: The date attached to the promise when it was made (unconfirmed).
        deadline: The stored date when the promise is due (unconfirmed).
    """

    club_uid: int
    player_uid: int | None
    kind: CodedValue[PromiseKind]
    made_on: date | None
    deadline: date | None


register_field_statuses(
    PlayerPromise, unconfirmed=("club_uid", "player_uid", "kind", "made_on", "deadline")
)
