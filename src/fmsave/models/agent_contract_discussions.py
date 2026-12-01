"""Saved discussions with agents about renewing player contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue
from fmsave.models.contracts import SquadStatus


@dataclass(frozen=True, slots=True)
class AgentContractDiscussion:
    """Terms recorded after an agent was asked about renewing a player's contract.

    Attributes:
        club_uid: The managed club's UID (unconfirmed).
        player_uid: The player's UID when the stored selector resolves (unconfirmed).
        discussed_on: The date of the discussion (unconfirmed).
        proposed_end: The end date requested by the agent (unconfirmed).
        weekly_wage_min: The lower weekly wage in the save's base currency (unconfirmed).
        weekly_wage_max: The upper weekly wage in the save's base currency (unconfirmed).
        playing_time: The requested playing time and its raw code (unconfirmed).
    """

    club_uid: int
    player_uid: int | None
    discussed_on: date
    proposed_end: date
    weekly_wage_min: int
    weekly_wage_max: int
    playing_time: CodedValue[SquadStatus]


register_field_statuses(
    AgentContractDiscussion,
    unconfirmed=(
        "club_uid",
        "player_uid",
        "discussed_on",
        "proposed_end",
        "weekly_wage_min",
        "weekly_wage_max",
        "playing_time",
    ),
)
