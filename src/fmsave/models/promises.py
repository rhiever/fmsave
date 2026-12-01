"""Promises made to players by a human manager."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date
from enum import IntEnum

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue
from fmsave.models.tactics import TacticPosition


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
        position: Preferred position with its raw position mask. Unmapped masks read as UNKNOWN.
            None for other promise kinds or builds without decoded position and role (unconfirmed).
        role: The preferred role when the position and code have a known label (unconfirmed).
        role_code: The stored preferred role code, including unmapped codes. None when the
            position and role are unavailable (unconfirmed).
    """

    club_uid: int
    player_uid: int | None
    kind: CodedValue[PromiseKind]
    made_on: date | None
    deadline: date | None
    position: CodedValue[TacticPosition] | None = None
    role: str | None = None
    role_code: int | None = None

    def __setstate__(self, state: list[object]) -> None:
        """Restore a pickled promise, including the original record without position or role."""
        record_fields = fields(self)
        if len(state) == len(record_fields) - 3:
            state = [*state, None, None, None]
        for record_field, value in zip(record_fields, state, strict=True):
            object.__setattr__(self, record_field.name, value)


register_field_statuses(
    PlayerPromise,
    unconfirmed=(
        "club_uid",
        "player_uid",
        "kind",
        "made_on",
        "deadline",
        "position",
        "role",
        "role_code",
    ),
)
