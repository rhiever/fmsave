"""Contract records in a player's registration chain and their stored terms.

Each chain record can carry a wage and start date. Some also carry an end date, squad status,
contract type, and clauses. A chain can include future offers. When no chain record supplies
its terms, the player's own record can still supply a start or end date. See
`readers/contracts.py` for the assembly rules.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from datetime import date
from enum import IntEnum
from typing import ClassVar

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue, ContractEndSource


class SquadStatus(IntEnum):
    """The squad status agreed in a player's contract, as shown on the contract screen.

    It is the role the club agreed to, not a record of how much the player actually plays: a
    player on CUP_GOALKEEPER terms, for example, can still make league appearances all
    season. A code is named only where an in-game label confirms that exact code; a code an
    outside name table would name is not named on that basis alone. Every code that is not
    named is UNKNOWN and keeps its raw number.

    The game offers two sets of labels, one for goalkeepers and one for everyone else, and
    they do not share every code. FIRST_CHOICE_GOALKEEPER, CUP_GOALKEEPER,
    DOMESTIC_CUP_GOALKEEPER, CONTINENTAL_CUP_GOALKEEPER, BACKUP and
    GOALKEEPER_EMERGENCY_BACKUP are offered only for goalkeepers, and every holder of them
    is one. EMERGENCY_BACKUP and GOALKEEPER_EMERGENCY_BACKUP are separate codes that the
    game displays with the same words, "Emergency Backup", one for outfield players and one
    for goalkeepers, so the code says which list the status came from.

    BREAKTHROUGH_PROSPECT, FUTURE_PROSPECT and YOUNGSTER are not in either list: they are
    youth statuses the senior contract screen does not offer.
    """

    UNKNOWN = -1
    STAR_PLAYER = 1
    IMPORTANT_PLAYER = 2
    REGULAR_STARTER = 3
    SQUAD_PLAYER = 4
    IMPACT_SUB = 5
    FRINGE_PLAYER = 7
    EMERGENCY_BACKUP = 9
    BREAKTHROUGH_PROSPECT = 10
    FUTURE_PROSPECT = 11
    YOUNGSTER = 13
    B_TEAM_REGULAR = 14
    FIRST_CHOICE_GOALKEEPER = 15
    CUP_GOALKEEPER = 16
    DOMESTIC_CUP_GOALKEEPER = 17
    CONTINENTAL_CUP_GOALKEEPER = 18
    BACKUP = 20
    GOALKEEPER_EMERGENCY_BACKUP = 21
    SURPLUS_TO_REQUIREMENTS = 22


class ContractType(IntEnum):
    """A player's contract type code."""

    UNKNOWN = -1
    FULL_TIME = 1
    YOUTH = 3


class ContractOfferStatus(IntEnum):
    """The recorded response to a future contract offer.

    An accepted offer can still require the club's confirmation.
    """

    UNKNOWN = -1
    OPEN = 1
    ACCEPTED = 2
    NOT_ACCEPTED = 3


class ClauseKind(IntEnum):
    """A contract clause's kind.

    Only kinds whose meaning is confirmed in game are named; every other code is UNKNOWN and
    keeps its raw number. Each code is a distinct kind. MINIMUM_FEE_RELEASE_DOMESTIC (0x12)
    and MINIMUM_FEE_RELEASE_DOMESTIC_HIGHER_DIVISION (0x11) are separate clauses the game
    words differently, "Minimum Fee Release Clause (Domestic)" and "Minimum Fee Release
    Clause (Domestic Clubs in Higher Division)"; no contract in the corpus carries both.

    RELEGATION_RELEASE and NON_PROMOTION_RELEASE are the clauses the game calls a relegation
    release clause and a non promotion release clause, and each one's value is a release fee
    like the other release kinds. Neither ever carries a parameter.

    A clause's value is the fee for a release clause, the amount paid for a bonus, or the
    new weekly wage for SALARY_AFTER_LEAGUE_APPEARANCES and SALARY_AFTER_INTERNATIONAL_CAPS.

    YEARLY_SALARY_RISE, SELL_ON_FEE_PERCENTAGE and TOP_DIVISION_RELEGATION_SALARY_DROP
    store a percentage in parameter. OPTIONAL_EXTENSION_BY_CLUB stores the number of years.
    The appearance, cap and seasonal landmark clauses store the count that triggers the
    wage rise, extension or bonus. GOAL_BONUS and ASSIST_BONUS pay per goal or assist.
    Both LEAGUE_APPEARANCE_EXTENSION kinds extend the contract by one year. Code 0x1A
    requires the club to avoid relegation in the final season. The final-season promotion
    condition reported for code 0x19 in FM27 is unconfirmed in FM26.

    MINIMUM_FEE_RELEASE_DOMESTIC and MINIMUM_FEE_RELEASE_DOMESTIC_HIGHER_DIVISION store days
    to expiry from the contract start (None means no expiry). The meaning of the parameter
    on some MINIMUM_FEE_RELEASE clauses is unconfirmed.
    """

    UNKNOWN = -1
    MINIMUM_FEE_RELEASE = 0x00
    RELEGATION_RELEASE = 0x01
    NON_PROMOTION_RELEASE = 0x02
    YEARLY_SALARY_RISE = 0x03
    SELL_ON_FEE_PERCENTAGE = 0x08
    SEASONAL_LANDMARK_GOAL_BONUS = 0x0A
    SALARY_AFTER_LEAGUE_APPEARANCES = 0x0D
    TOP_DIVISION_RELEGATION_SALARY_DROP = 0x0F
    MINIMUM_FEE_RELEASE_FOREIGN = 0x10
    MINIMUM_FEE_RELEASE_DOMESTIC_HIGHER_DIVISION = 0x11
    MINIMUM_FEE_RELEASE_DOMESTIC = 0x12
    SALARY_AFTER_INTERNATIONAL_CAPS = 0x13
    OPTIONAL_EXTENSION_BY_CLUB = 0x16
    LEAGUE_APPEARANCE_EXTENSION = 0x19
    LEAGUE_APPEARANCE_EXTENSION_AVOID_RELEGATION = 0x1A
    APPEARANCE_FEE = 0x20
    GOAL_BONUS = 0x21
    SHUTOUT_BONUS = 0x22
    INTERNATIONAL_CAP_BONUS = 0x25
    UNUSED_SUBSTITUTE_FEE = 0x26
    ASSIST_BONUS = 0x27
    SEASONAL_LANDMARK_ASSIST_BONUS = 0x28
    SEASONAL_LANDMARK_COMBINED_GOALS_AND_ASSISTS = 0x29


@dataclass(frozen=True, slots=True)
class Clause:
    """One clause attached to a contract, such as a release fee, an extension option or a bonus.

    Every named kind is confirmed in game, and so is what a clause's value holds for each of
    them (see ClauseKind). A status covers a field across every kind, so parameter still ships
    unconfirmed: a minority of MINIMUM_FEE_RELEASE clauses carry one whose meaning no in-game
    reading pins.

    Attributes:
        kind: The clause's kind.
        parameter: The clause's parameter, whose meaning depends on kind; None when the
            save stores no parameter (unconfirmed).
        value: The clause's money value, in the save's own money unit and not converted;
            None when the save stores no value.
    """

    kind: CodedValue[ClauseKind]
    parameter: int | None
    value: int | None


@dataclass(frozen=True, slots=True)
class ContractBonus:
    """A competition or award bonus from a player's contract.

    Attributes:
        target_code: Raw target code from the corresponding bonus list (unconfirmed).
        value: Raw amount in the save's money unit (unconfirmed).
    """

    target_code: int
    value: int


@dataclass(frozen=True, slots=True)
class ContractChainEntry:
    """One record in a player's registration chain.

    Attributes:
        club_uid: Uid of the contracting club, or None when the team does not resolve
            (unconfirmed).
        club_name: Denormalised name of club_uid (unconfirmed).
        team_id: Id of the contracting team, exactly as stored (unconfirmed).
        wage: Weekly wage, in the save's base currency (unconfirmed).
        start: Start date stored on this record (unconfirmed).
        end: End date from this record's own terms, or None when terms or the end date are
            unavailable.
        has_terms: Whether the reader found this record's terms, which can include an end date,
            squad status, contract type, and clauses. An offer can carry terms before it is
            accepted (unconfirmed).
        offer_status: Recorded offer response for an FM27 entry starting after the save date,
            when its offer header is readable. Unrecognized codes keep their raw value with
            the UNKNOWN label. None means the status is unavailable (unconfirmed).
    """

    club_uid: int | None
    club_name: str | None
    team_id: int
    wage: int
    start: date | None
    end: date | None
    has_terms: bool
    offer_status: CodedValue[ContractOfferStatus] | None = field(default=None, repr=False)

    def __setstate__(self, state: list[object]) -> None:
        """Restore entries pickled before the offer status was added."""
        record_fields = fields(self)
        if len(state) == len(record_fields) - 1:
            state = [*state, None]
        for record_field, value in zip(record_fields, state, strict=True):
            object.__setattr__(self, record_field.name, value)


@dataclass(frozen=True, slots=True)
class Contract:
    """A player's contract as it stands at the save's in-game date.

    Every field below that a chain record fills comes from one record: the contract in
    effect. A record that carries its terms always wins over one that does not, even one at
    the player's own club, so a player on loan has the contract of the club that loaned him
    out. Among the records of the winning kind it is the latest to start of those at the
    player's own club that have started and have not ended; failing that, the latest running
    record at the club his earliest running record names; failing that, the record with the
    latest start on or before the in-game date. Records that start later stay in `chain`
    and never fill these fields. A future start date alone says nothing about whether the
    move is agreed. When no record has started, those fields are None or
    empty and `chain` still lists every record.

    Attributes:
        player_uid: Uid of the player this contract belongs to (unconfirmed).
        player_name: Denormalised name of player_uid (unconfirmed).
        club_uid: Uid of the contracting club of the record in effect, or None when no
            record is in effect or its team does not resolve (unconfirmed).
        club_name: Denormalised name of club_uid (unconfirmed).
        team_id: Id of the contracting team of the record in effect, or None
            (unconfirmed).
        wage: Weekly wage from the record in effect, in the save's base currency
            (unconfirmed).
        start: Contract start date, from the record in effect (unconfirmed).
        end: Contract end date.
        end_source: Where end was read from.
        squad_status: Squad status from the terms of the record in effect, the role agreed in
            the contract rather than how much the player plays, or None when that record
            gives no terms up.
        kind: The contract's type from the terms of the record in effect, or None when it
            gives no terms up.
        clauses: Clauses from the terms of the record in effect, or () when it gives no terms
            up.
        on_loan: Whether the player is on loan from the club of the contract in effect:
            True when he is registered with another club's team and the save holds a loan
            for him there that has not ended, False when it does not, and None when his
            club or the contract in effect is unknown. A player registered with a team his
            own club controls, such as a B team, is a player of that club, not on loan.
        loan_parent_club_uid: Uid of the club of the contract in effect when on_loan is
            True, else None. It is club_uid under another name, so it carries the same
            status (unconfirmed).
        loan_parent_club_name: Denormalised name of loan_parent_club_uid (unconfirmed).
        loan_start: Date the loan began when on_loan is True, else None. It is also None
            when the loan's stored start does not decode as a game date, which keeps an
            unreadable start from costing the player his loan; no save read so far holds
            such a loan.
        loan_end: Date the loan ends when on_loan is True, else None.
        event_count: Contract event count from the terms of the record in effect, or None
            (unconfirmed).
        chain: Every chain record, oldest first (unconfirmed).
        chain_club_uids: Uid of the contracting club for each chain record, in the same
            order as chain; None where the team does not resolve (unconfirmed).
        chain_club_names: Denormalised names for chain_club_uids, in the same order
            (unconfirmed).
        chain_club_uids_with_terms: Club Uids in chain order for records with readable terms
            and a resolved team (unconfirmed).
        chain_club_names_with_terms: Denormalised names for chain_club_uids_with_terms, in
            the same order (unconfirmed).
        unknown: Numeric fields with no known meaning, from the terms of the record in
            effect; a key is present only when its value was read (unconfirmed).
        competition_bonuses: Competition bonus records from the contract in effect
            (unconfirmed).
        award_bonuses: Award bonus records from the contract in effect (unconfirmed).
    """

    player_uid: int
    player_name: str | None
    club_uid: int | None
    club_name: str | None
    team_id: int | None
    wage: int | None
    start: date | None
    end: date | None
    end_source: ContractEndSource
    squad_status: CodedValue[SquadStatus] | None
    kind: CodedValue[ContractType] | None
    clauses: tuple[Clause, ...]
    on_loan: bool | None
    loan_parent_club_uid: int | None
    loan_parent_club_name: str | None
    loan_start: date | None
    loan_end: date | None
    event_count: int | None
    chain: tuple[ContractChainEntry, ...]
    chain_club_uids: tuple[int | None, ...]
    chain_club_names: tuple[str | None, ...]
    chain_club_uids_with_terms: tuple[int, ...]
    chain_club_names_with_terms: tuple[str | None, ...]
    unknown: Mapping[str, int]
    competition_bonuses: tuple[ContractBonus, ...] = ()
    award_bonuses: tuple[ContractBonus, ...] = ()

    UNKNOWN_KEYS: ClassVar[tuple[str, ...]] = (
        "money_a",
        "money_b",
        "money_c",
        "e2",
        "e8",
        "e12",
        "e16",
        "e20",
        "e24",
        "e37",
        "e38",
        "e39",
    )


register_field_statuses(
    Clause,
    verified=("kind", "value"),
    unconfirmed=("parameter",),
)
register_field_statuses(ContractBonus, unconfirmed=("target_code", "value"))
# `end` is the same agreed-terms field Contract.end is taken from, and the contract end the
# game displays confirmed it; `start` has no displayed label behind it on either class.
register_field_statuses(
    ContractChainEntry,
    verified=("end",),
    unconfirmed=("club_uid", "club_name", "team_id", "wage", "start", "has_terms", "offer_status"),
)
register_field_statuses(
    Contract,
    verified=(
        "end",
        "end_source",
        "squad_status",
        "kind",
        "clauses",
        "on_loan",
        "loan_start",
        "loan_end",
    ),
    unconfirmed=(
        "player_uid",
        "player_name",
        "club_uid",
        "club_name",
        "team_id",
        "wage",
        "start",
        "loan_parent_club_uid",
        "loan_parent_club_name",
        "event_count",
        "chain",
        "chain_club_uids",
        "chain_club_names",
        "chain_club_uids_with_terms",
        "chain_club_names_with_terms",
        "unknown",
        "competition_bonuses",
        "award_bonuses",
    ),
)
