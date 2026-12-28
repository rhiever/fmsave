"""Read active bids from a counted FM27 transfer section."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from itertools import chain
from struct import Struct
from typing import NamedTuple

from fmsave._errors import ReaderCheckError
from fmsave._layouts.fm27_27_1_1 import BUILD as FM27_27_1_1_BUILD
from fmsave._layouts.fm27_27_2_0 import BUILD as FM27_27_2_0_BUILD
from fmsave._layouts.fm27_27_2_1 import BUILD as FM27_27_2_1_BUILD
from fmsave._scan import decode_date, read_u16
from fmsave.models.clubs import Club
from fmsave.models.common import CodedValue
from fmsave.models.players import Player
from fmsave.models.transfer_offers import (
    LoanOffer,
    TransferAppearanceFee,
    TransferInstallmentFee,
    TransferOffer,
    TransferOfferStatus,
)
from fmsave.readers._common import MISSING_REFERENCE, layout_mismatch
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.player_scan import PlayerRecords
from fmsave.table import Table

TRANSFER_SECTION = "transfer_man"
TRANSFER_SCHEMAS = frozenset({35, 36})

_SECTION_TAG = b"\x03\x01tad."
_LOAN_MONTHLY_FEES_SCHEMA = 36
_PRIMARY_COUNT_AT = 9
_PRIMARY_START = 13
_ROW_TAG = b"\x14\x00"
_U32 = Struct("<I")
_BID_FIELDS = Struct("<I x I x I I")
_PERSON_SELECTOR_AT = 3
_ORDINAL_AT = 21
_STATUS_AT = 29
_SELLER_TEAM_AT = 69
_SUBMITTED_DATE_AT = 75
_TRANSFER_DATE_AT = 60
_TRANSFER_PRE_TERMS_LIST_AT = 117
_PLAYING_WAGE_PERCENT_AT = 162
_UNUSED_WAGE_PERCENT_AT = 168
_UNUSED_MONTHLY_FEE_AT = 174
_MAX_LOAN_WAGE_PERCENT = 200
_APPEARANCE_TERM = Struct("<BIB")
_INSTALLMENT_TERM = Struct("<BIBB")
_FEE_TERM_TAG = 2
_OPTIONAL_TERMS_TAG = b"\x01\x02"
_OPTIONAL_TERMS_WIDTHS = (7, 6, 6, 6, 6, 14, 31)
_PERCENTAGES_FROM_ROW_END = 23
_DATE_LINK_FIELDS = Struct("<B 4x I I")
_TRANSFER_KIND = 2
_LOAN_KIND = 3
_ACTIVE_STATUSES = {
    _TRANSFER_KIND: frozenset({TransferOfferStatus.SUBMITTED, TransferOfferStatus.CONTRACT}),
    _LOAN_KIND: frozenset({TransferOfferStatus.SUBMITTED}),
}
_LIST_ROW_KIND = 9
_OTHER_ROW_BYTES = {4: 118, 7: 118, 8: 120, 10: 123}
_EXTENDED_TERM_WIDTH = 9


@dataclass(frozen=True, slots=True)
class _PrimaryBidParties:
    id: int
    person_selector: int
    buyer_team_id: int
    seller_team_id: int
    status: int


@dataclass(frozen=True, slots=True)
class ActiveTransferBid(_PrimaryBidParties):
    """A primary permanent bid awaiting a response or in the contract phase."""

    fee: int
    appearance_fees: tuple[TransferAppearanceFee, ...]
    installment_fees: tuple[TransferInstallmentFee, ...]
    international_appearance_fees: tuple[TransferAppearanceFee, ...]
    next_sale_profit_percent: int | None
    submitted_on: date | None
    transfer_date: date | None


@dataclass(frozen=True, slots=True)
class ActiveLoanBid(_PrimaryBidParties):
    """A primary loan bid awaiting a response."""

    playing_monthly_fee: int | None
    unused_monthly_fee: int | None
    playing_wage_percent: int | None
    unused_wage_percent: int | None


class ActiveTransferBids(NamedTuple):
    transfers: tuple[ActiveTransferBid, ...]
    loans: tuple[ActiveLoanBid, ...]


class _ManagedOffers[OfferT](NamedTuple):
    rows: tuple[OfferT, ...]
    unjoined_selectors: tuple[int, ...]


def has_verified_loan_offer_layout(build: str, schema: int | None) -> bool:
    """Whether the loan status and wage shares were verified for this layout."""
    return schema == _LOAN_MONTHLY_FEES_SCHEMA and build in (
        FM27_27_1_1_BUILD,
        FM27_27_2_0_BUILD,
        FM27_27_2_1_BUILD,
    )


def _layout_error(file_name: str, detail: str) -> ReaderCheckError:
    return layout_mismatch(file_name, detail, TRANSFER_SECTION, share_detail=True)


def _checked_u32(data: bytes, offset: int, file_name: str) -> int:
    if offset + _U32.size > len(data):
        raise _layout_error(file_name, "the transfer list count is truncated")
    return _U32.unpack_from(data, offset)[0]


def _counted_items_end(data: bytes, start: int, width: int, file_name: str) -> int:
    if start >= len(data):
        raise _layout_error(file_name, "the transfer terms list count is missing")
    end = start + 1 + data[start] * width
    if end > len(data):
        raise _layout_error(file_name, "the transfer terms list is truncated")
    return end


def _extended_terms_end(data: bytes, start: int, file_name: str) -> int:
    count = _checked_u32(data, start, file_name)
    end = start + _U32.size + count * _EXTENDED_TERM_WIDTH
    if end > len(data):
        raise _layout_error(file_name, "the extended transfer terms list is truncated")
    return end


def _terms_end(data: bytes, flag_at: int, base_end: int, tail_bytes: int, file_name: str) -> int:
    if flag_at >= len(data):
        raise _layout_error(file_name, "the transfer terms flag is missing")
    if data[flag_at] == 0:
        return base_end
    if not data.startswith(_OPTIONAL_TERMS_TAG, flag_at):
        raise _layout_error(file_name, "the transfer terms flag is invalid")
    cursor = flag_at + len(_OPTIONAL_TERMS_TAG)
    for width in _OPTIONAL_TERMS_WIDTHS:
        cursor = _counted_items_end(data, cursor, width, file_name)
    return _extended_terms_end(data, cursor, file_name) + tail_bytes


def _transfer_terms_flag_at(data: bytes, start: int, file_name: str) -> int:
    return _counted_items_end(data, start + _TRANSFER_PRE_TERMS_LIST_AT, 20, file_name) + 8


def _list_row_end(data: bytes, start: int, file_name: str) -> int:
    cursor = start + 117
    for width in (7, 7, 17, 14, 7):
        cursor = _counted_items_end(data, cursor, width, file_name)
    # Only the zero form is known between these two sets of lists.
    if cursor >= len(data) or data[cursor] != 0:
        raise _layout_error(file_name, "the transfer row list marker is invalid")
    cursor += 1
    for width in (17, 14):
        cursor = _counted_items_end(data, cursor, width, file_name)
    return cursor + 12


def _row_end(data: bytes, start: int, file_name: str) -> int:
    if not data.startswith(_ROW_TAG, start + 1):
        raise _layout_error(file_name, "the transfer row tag is invalid")
    kind = data[start]
    if kind == _TRANSFER_KIND:
        flag_at = _transfer_terms_flag_at(data, start, file_name)
        end = _terms_end(data, flag_at, flag_at + 21, 27, file_name)
    elif kind == _LOAN_KIND:
        extended_terms_at = _counted_items_end(data, start + 195, 31, file_name)
        flag_at = _extended_terms_end(data, extended_terms_at, file_name)
        end = _terms_end(data, flag_at, flag_at + 5, 11, file_name)
    elif kind == _LIST_ROW_KIND:
        end = _list_row_end(data, start, file_name)
    else:
        width = _OTHER_ROW_BYTES.get(kind)
        if width is None:
            raise _layout_error(file_name, "the transfer row kind is unknown")
        end = start + width
    if end > len(data):
        raise _layout_error(file_name, "the transfer row is truncated")
    return end


def _finish_primary_lists(
    data: bytes, cursor: int, people: list[int | None], file_name: str
) -> None:
    linked_slots = _checked_u32(data, cursor, file_name)
    cursor += _U32.size
    if linked_slots > len(data) - cursor:
        raise _layout_error(file_name, "the linked transfer list cannot hold its declared slots")
    for _ in range(linked_slots):
        if cursor >= len(data):
            raise _layout_error(file_name, "the linked transfer list is truncated")
        if data[cursor] == 0:
            cursor += 1
            continue
        end = _row_end(data, cursor, file_name)
        ordinal = _U32.unpack_from(data, cursor + _ORDINAL_AT)[0]
        person = _U32.unpack_from(data, cursor + _PERSON_SELECTOR_AT)[0]
        if not 0 <= ordinal < len(people) or people[ordinal] not in (None, person):
            raise _layout_error(file_name, "a linked transfer conflicts with its primary slot")
        cursor = end

    scheduled_slots = _checked_u32(data, cursor, file_name)
    cursor += _U32.size
    if scheduled_slots > (len(data) - cursor) // _DATE_LINK_FIELDS.size:
        raise _layout_error(file_name, "the dated transfer list is truncated")
    for _ in range(scheduled_slots):
        tag, ordinal, person = _DATE_LINK_FIELDS.unpack_from(data, cursor)
        if tag != 1 or not 0 <= ordinal < len(people) or people[ordinal] not in (None, person):
            raise _layout_error(file_name, "a dated transfer conflicts with its primary slot")
        cursor += _DATE_LINK_FIELDS.size


def _appearance_fees(items: bytes) -> tuple[TransferAppearanceFee, ...]:
    return tuple(
        TransferAppearanceFee(fee, appearances)
        for kind, fee, appearances in _APPEARANCE_TERM.iter_unpack(items)
        if kind == _FEE_TERM_TAG
    )


def _bid_fees(
    data: bytes, flag_at: int, file_name: str
) -> tuple[
    tuple[TransferInstallmentFee, ...],
    tuple[TransferAppearanceFee, ...],
    tuple[TransferAppearanceFee, ...],
]:
    if data[flag_at] == 0:
        return (), (), ()
    installments_at = flag_at + len(_OPTIONAL_TERMS_TAG)
    league_at = _counted_items_end(data, installments_at, _INSTALLMENT_TERM.size, file_name)
    international_at = _counted_items_end(data, league_at, _APPEARANCE_TERM.size, file_name)
    end = _counted_items_end(data, international_at, _APPEARANCE_TERM.size, file_name)
    installments = tuple(
        TransferInstallmentFee(fee, months // interval, interval)
        for kind, fee, months, interval in _INSTALLMENT_TERM.iter_unpack(
            data[installments_at + 1 : league_at]
        )
        if kind == _FEE_TERM_TAG and 0 < interval <= months and months % interval == 0
    )
    return (
        installments,
        _appearance_fees(data[league_at + 1 : international_at]),
        _appearance_fees(data[international_at + 1 : end]),
    )


def _next_sale_profit_percent(data: bytes, flag_at: int, row_end: int) -> int | None:
    if data[flag_at] == 0:
        return None
    percentages_at = row_end - _PERCENTAGES_FROM_ROW_END
    other_percent, profit_percent = data[percentages_at : percentages_at + 2]
    if other_percent == 0 and 0 < profit_percent <= 100:
        return profit_percent
    return None


def _loan_wage_percent(data: bytes, offset: int) -> int | None:
    percentage = read_u16(data, offset)
    return percentage if percentage <= _MAX_LOAN_WAGE_PERCENT else None


def read_active_transfer_bids(
    data: bytes, file_name: str, *, read_loan_wage_percentages: bool = False
) -> ActiveTransferBids:
    """Read the active primary bids and verify the following list boundaries."""
    if not data.startswith(_SECTION_TAG):
        raise _layout_error(file_name, "the transfer section header is invalid")
    count = _checked_u32(data, _PRIMARY_COUNT_AT, file_name)
    has_loan_monthly_fees = read_u16(data, len(_SECTION_TAG)) == _LOAN_MONTHLY_FEES_SCHEMA
    has_loan_wage_percentages = read_loan_wage_percentages and has_loan_monthly_fees
    cursor = _PRIMARY_START
    if count > len(data) - cursor:
        raise _layout_error(file_name, "the transfer list cannot hold its declared slots")

    people: list[int | None] = []
    bids: list[ActiveTransferBid] = []
    loans: list[ActiveLoanBid] = []
    for ordinal in range(count):
        if cursor >= len(data):
            raise _layout_error(file_name, "the transfer list is truncated")
        if data[cursor] == 0:
            people.append(None)
            cursor += 1
            continue
        end = _row_end(data, cursor, file_name)
        if _U32.unpack_from(data, cursor + _ORDINAL_AT)[0] != ordinal:
            raise _layout_error(file_name, "a transfer row has the wrong ordinal")
        person, buyer, _registration_team, fee = _BID_FIELDS.unpack_from(
            data, cursor + _PERSON_SELECTOR_AT
        )
        people.append(person)
        status = data[cursor + _STATUS_AT]
        kind = data[cursor]
        if status in _ACTIVE_STATUSES.get(kind, ()):
            seller = _U32.unpack_from(data, cursor + _SELLER_TEAM_AT)[0]
            if kind == _LOAN_KIND:
                if seller != MISSING_REFERENCE and buyer != MISSING_REFERENCE:
                    loans.append(
                        ActiveLoanBid(
                            ordinal,
                            person,
                            buyer,
                            seller,
                            status,
                            playing_monthly_fee=fee if has_loan_monthly_fees else None,
                            unused_monthly_fee=(
                                _U32.unpack_from(data, cursor + _UNUSED_MONTHLY_FEE_AT)[0]
                                if has_loan_monthly_fees
                                else None
                            ),
                            playing_wage_percent=(
                                _loan_wage_percent(data, cursor + _PLAYING_WAGE_PERCENT_AT)
                                if has_loan_wage_percentages
                                else None
                            ),
                            unused_wage_percent=(
                                _loan_wage_percent(data, cursor + _UNUSED_WAGE_PERCENT_AT)
                                if has_loan_wage_percentages
                                else None
                            ),
                        )
                    )
            elif seller != MISSING_REFERENCE:
                flag_at = _transfer_terms_flag_at(data, cursor, file_name)
                installments, league, international = _bid_fees(data, flag_at, file_name)
                bids.append(
                    ActiveTransferBid(
                        id=ordinal,
                        person_selector=person,
                        buyer_team_id=buyer,
                        seller_team_id=seller,
                        fee=fee,
                        appearance_fees=league,
                        installment_fees=installments,
                        international_appearance_fees=international,
                        next_sale_profit_percent=_next_sale_profit_percent(data, flag_at, end),
                        submitted_on=decode_date(data, cursor + _SUBMITTED_DATE_AT),
                        transfer_date=decode_date(data, cursor + _TRANSFER_DATE_AT),
                        status=status,
                    )
                )
        cursor = end
    _finish_primary_lists(data, cursor, people, file_name)
    return ActiveTransferBids(tuple(bids), tuple(loans))


def _club_for_team(clubs: ClubIndex, team_id: int) -> Club | None:
    owner = clubs.affiliate_team_to_club.get(team_id) or clubs.team_to_club.get(team_id)
    return None if owner is None else clubs.club_by_uid.get(owner[0])


def build_managed_transfer_offers(
    bids: tuple[ActiveTransferBid, ...],
    loans: tuple[ActiveLoanBid, ...],
    clubs: ClubIndex,
    managed_uids: frozenset[int],
    records: PlayerRecords,
    players: Table[Player],
) -> tuple[_ManagedOffers[TransferOffer], _ManagedOffers[LoanOffer]]:
    """Join managed-club bids and report the selectors that did not join to players."""
    offers: list[TransferOffer] = []
    loan_offers: list[LoanOffer] = []
    unjoined_transfers: list[int] = []
    unjoined_loans: list[int] = []
    for bid in chain(bids, loans):
        buyer = _club_for_team(clubs, bid.buyer_team_id)
        seller = _club_for_team(clubs, bid.seller_team_id)
        buyer_uid = buyer.uid if buyer is not None else None
        seller_uid = seller.uid if seller is not None else None
        if buyer_uid not in managed_uids and seller_uid not in managed_uids:
            continue
        position = records.position_by_pindex.get(bid.person_selector - 1)
        player = None if position is None else players.get_by_uid(records.uids[position])
        if player is None:
            unjoined = unjoined_loans if isinstance(bid, ActiveLoanBid) else unjoined_transfers
            unjoined.append(bid.person_selector)
            continue
        status = CodedValue.from_raw(TransferOfferStatus, bid.status)
        if isinstance(bid, ActiveLoanBid):
            loan_offers.append(
                LoanOffer(
                    id=bid.id,
                    player_uid=player.uid,
                    player_name=player.name,
                    borrower_team_id=bid.buyer_team_id,
                    borrower_club_uid=buyer_uid,
                    borrower_club_name=buyer.name if buyer is not None else None,
                    lender_team_id=bid.seller_team_id,
                    lender_club_uid=seller_uid,
                    lender_club_name=seller.name if seller is not None else None,
                    status=status,
                    playing_monthly_fee=bid.playing_monthly_fee,
                    unused_monthly_fee=bid.unused_monthly_fee,
                    playing_wage_percent=bid.playing_wage_percent,
                    unused_wage_percent=bid.unused_wage_percent,
                )
            )
            continue
        offers.append(
            TransferOffer(
                id=bid.id,
                player_uid=player.uid,
                player_name=player.name,
                buyer_team_id=bid.buyer_team_id,
                buyer_club_uid=buyer_uid,
                buyer_club_name=buyer.name if buyer is not None else None,
                seller_team_id=bid.seller_team_id,
                seller_club_uid=seller_uid,
                seller_club_name=seller.name if seller is not None else None,
                fee=bid.fee,
                appearance_fees=bid.appearance_fees,
                installment_fees=bid.installment_fees,
                international_appearance_fees=bid.international_appearance_fees,
                next_sale_profit_percent=bid.next_sale_profit_percent,
                submitted_on=bid.submitted_on,
                transfer_date=bid.transfer_date,
                status=status,
            )
        )
    return (
        _ManagedOffers(tuple(offers), tuple(unjoined_transfers)),
        _ManagedOffers(tuple(loan_offers), tuple(unjoined_loans)),
    )
