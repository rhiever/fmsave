"""Player contract renewals awaiting a response."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue
from fmsave.models.contracts import Clause, ContractBonus, SquadStatus


@dataclass(frozen=True, slots=True)
class PendingContractRenewal:
    """A submitted renewal offer for a player at the managed club.

    Attributes:
        club_uid: The offering club's UID (unconfirmed).
        player_uid: The player's UID (unconfirmed).
        submitted_on: The date the offer was submitted (unconfirmed).
        proposed_end: The proposed contract end date (unconfirmed).
        weekly_wage: The proposed weekly wage in the save's base currency (unconfirmed).
        loyalty_bonus: The proposed loyalty bonus in the save's base currency (unconfirmed).
        agent_fee: The proposed agent fee in the save's base currency (unconfirmed).
        playing_time: The proposed playing time and its raw code (unconfirmed).
        clauses: The offer's stored release fees, appearance fees, and other clauses (unconfirmed).
        award_bonuses: The offer's stored award bonuses (unconfirmed).
    """

    club_uid: int
    player_uid: int
    submitted_on: date
    proposed_end: date
    weekly_wage: int
    loyalty_bonus: int
    agent_fee: int
    playing_time: CodedValue[SquadStatus]
    clauses: tuple[Clause, ...]
    award_bonuses: tuple[ContractBonus, ...]


register_field_statuses(
    PendingContractRenewal,
    unconfirmed=(
        "club_uid",
        "player_uid",
        "submitted_on",
        "proposed_end",
        "weekly_wage",
        "loyalty_bonus",
        "agent_fee",
        "playing_time",
        "clauses",
        "award_bonuses",
    ),
)
