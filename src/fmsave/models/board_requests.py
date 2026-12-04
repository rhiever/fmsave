"""Pending board requests and board work in progress at the managed club."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import IntEnum, StrEnum

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class BoardRequestKind(IntEnum):
    """A type of request named in the board's request list."""

    UNKNOWN = -1
    IMPROVE_TRAINING_FACILITIES = 3004
    IMPROVE_YOUTH_FACILITIES = 3005
    CUT_BACK_YOUTH_RECRUITMENT = 3013
    AFFILIATE_CLUB = 3014
    COACHES_ALLOWED = 3018


class BoardRequestStatus(StrEnum):
    """The two live states shown in the board's request list."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"


@dataclass(frozen=True, slots=True)
class BoardRequest:
    """One pending request or scheduled piece of board work at the managed club.

    Attributes:
        club_uid: The managed club's UID (unconfirmed).
        kind: The request type and its raw code (unconfirmed).
        status: Pending or in progress (unconfirmed).
        target_team_id: The team of a coaches-allowed request when the save links it to the club
            (unconfirmed).
        requested_on: When a pending request was made (unconfirmed).
        started_on: When scheduled board work began (unconfirmed).
        expected_completion_on: When the board work is expected to finish (unconfirmed).
    """

    club_uid: int
    kind: CodedValue[BoardRequestKind]
    status: BoardRequestStatus
    target_team_id: int | None
    requested_on: date | None
    started_on: date | None
    expected_completion_on: date | None


register_field_statuses(
    BoardRequest,
    unconfirmed=(
        "club_uid",
        "kind",
        "status",
        "target_team_id",
        "requested_on",
        "started_on",
        "expected_completion_on",
    ),
)
