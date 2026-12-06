"""Active transfer bids between clubs."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date
from enum import IntEnum

from fmsave._status import register_field_statuses
from fmsave.models.common import CodedValue


class TransferOfferStatus(IntEnum):
    """An active club-to-club bid's stage.

    SUBMITTED is a bid awaiting the other club's response. CONTRACT is an accepted bid in
    the contract phase.
    """

    UNKNOWN = -1
    SUBMITTED = 0
    CONTRACT = 5


@dataclass(frozen=True, slots=True)
class TransferAppearanceFee:
    """A payment triggered by the player's appearances in the specified competition type.

    Attributes:
        fee: The payment amount in the save's base currency (unconfirmed).
        appearances: The number of appearances that triggers the payment (unconfirmed).
    """

    fee: int
    appearances: int


@dataclass(frozen=True, slots=True)
class TransferInstallmentFee:
    """A transfer fee paid in scheduled installments.

    Attributes:
        fee: The total across all installments, in the save's base currency (unconfirmed).
        count: The number of installments (unconfirmed).
        interval_months: The number of months between installments (unconfirmed).
    """

    fee: int
    count: int
    interval_months: int


@dataclass(frozen=True, slots=True)
class TransferOffer:
    """An active player transfer bid involving a managed club.

    Attributes:
        id: The offer's slot in this save's transfer list (unconfirmed).
        player_uid: The player record's join key (unconfirmed).
        player_name: The player's display name when available (unconfirmed).
        buyer_team_id: The buying team as stored by the offer (unconfirmed).
        buyer_club_uid: The club of the buying team, if resolved (unconfirmed).
        buyer_club_name: The buying club's name, if resolved (unconfirmed).
        seller_team_id: The selling team as stored by the offer (unconfirmed).
        seller_club_uid: The club of the selling team, if resolved (unconfirmed).
        seller_club_name: The selling club's name, if resolved (unconfirmed).
        fee: The stored base bid amount, in the save's base currency (unconfirmed).
        appearance_fees: Payments triggered by league appearances (unconfirmed).
        submitted_on: The date the bid was submitted, if readable (unconfirmed).
        transfer_date: The proposed date of the move, if readable (unconfirmed).
        status: The bid's current stage and raw code (unconfirmed).
        installment_fees: Additional payments made in scheduled installments (unconfirmed).
        international_appearance_fees: Payments triggered by international appearances
            (unconfirmed).
        next_sale_profit_percent: The seller's percentage of profit on the player's next
            sale, if included (unconfirmed).
    """

    id: int
    player_uid: int
    player_name: str | None
    buyer_team_id: int
    buyer_club_uid: int | None
    buyer_club_name: str | None
    seller_team_id: int
    seller_club_uid: int | None
    seller_club_name: str | None
    fee: int
    appearance_fees: tuple[TransferAppearanceFee, ...]
    submitted_on: date | None
    transfer_date: date | None
    status: CodedValue[TransferOfferStatus]
    installment_fees: tuple[TransferInstallmentFee, ...] = ()
    international_appearance_fees: tuple[TransferAppearanceFee, ...] = ()
    next_sale_profit_percent: int | None = None


@dataclass(frozen=True, slots=True)
class LoanOffer:
    """A submitted player loan bid involving a managed club.

    Attributes:
        id: The offer's slot in this save's transfer list (unconfirmed).
        player_uid: The player record's join key (unconfirmed).
        player_name: The player's display name when available (unconfirmed).
        borrower_team_id: The team bidding to borrow the player (unconfirmed).
        borrower_club_uid: The borrowing club's UID when resolved (unconfirmed).
        borrower_club_name: The borrowing club's name when resolved (unconfirmed).
        lender_team_id: The team lending the player (unconfirmed).
        lender_club_uid: The lending club's UID when resolved (unconfirmed).
        lender_club_name: The lending club's name when resolved (unconfirmed).
        status: The bid's current stage and raw code (unconfirmed).
        playing_monthly_fee: The monthly fee when the player is used, in the save's base currency,
            if available (unconfirmed).
        unused_monthly_fee: The monthly fee when the player goes unused, in the save's base
            currency, if available (unconfirmed).
        playing_wage_percent: Proposed share of the player's wage when the player is used,
            if available. Both 0% and unspecified contributions appear as 0 (unconfirmed).
        unused_wage_percent: Proposed share of the player's wage when the player goes unused,
            if available. Both 0% and unspecified contributions appear as 0 (unconfirmed).
    """

    id: int
    player_uid: int
    player_name: str | None
    borrower_team_id: int
    borrower_club_uid: int | None
    borrower_club_name: str | None
    lender_team_id: int
    lender_club_uid: int | None
    lender_club_name: str | None
    status: CodedValue[TransferOfferStatus]
    playing_monthly_fee: int | None = None
    unused_monthly_fee: int | None = None
    playing_wage_percent: int | None = None
    unused_wage_percent: int | None = None

    def __setstate__(self, state: list[object]) -> None:
        """Restore a pickled offer, including records without the newer loan terms."""
        record_fields = fields(self)
        missing_fields = len(record_fields) - len(state)
        if missing_fields in (2, 3):
            state = [*state, *([None] * missing_fields)]
        for record_field, value in zip(record_fields, state, strict=True):
            object.__setattr__(self, record_field.name, value)


register_field_statuses(TransferAppearanceFee, unconfirmed=("fee", "appearances"))
register_field_statuses(TransferInstallmentFee, unconfirmed=("fee", "count", "interval_months"))
register_field_statuses(
    TransferOffer,
    unconfirmed=(
        "id",
        "player_uid",
        "player_name",
        "buyer_team_id",
        "buyer_club_uid",
        "buyer_club_name",
        "seller_team_id",
        "seller_club_uid",
        "seller_club_name",
        "fee",
        "appearance_fees",
        "submitted_on",
        "transfer_date",
        "status",
        "installment_fees",
        "international_appearance_fees",
        "next_sale_profit_percent",
    ),
)


register_field_statuses(
    LoanOffer,
    unconfirmed=(
        "id",
        "player_uid",
        "player_name",
        "borrower_team_id",
        "borrower_club_uid",
        "borrower_club_name",
        "lender_team_id",
        "lender_club_uid",
        "lender_club_name",
        "status",
        "playing_monthly_fee",
        "unused_monthly_fee",
        "playing_wage_percent",
        "unused_wage_percent",
    ),
)
