"""Active transfer bids between clubs."""

from __future__ import annotations

from dataclasses import dataclass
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
