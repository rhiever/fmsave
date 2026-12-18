"""A club's monthly finance snapshots and its sponsor contracts, inside its own club record.

Both structures sit inside the club record the club scan already found, so this reader works
span by span rather than searching all of `game_db`. In each record it looks for the chain of
monthly snapshots first: a tagged row count followed by that many fixed-size rows, all of whose
balances and weekly wage figures are inside the bounds the layout carries. The sponsor
contracts follow a counted prefix after the finance chain. That prefix identifies the club's
primary sponsor list, including an explicit empty list; later runs belong to other data.

Only the clubs of the one or two league nations a save tracks keep a series at all, so most
clubs yield no row, which is ordinary rather than a fault.
"""

from __future__ import annotations

import functools
import struct
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from fmsave._frozen import FrozenMapping
from fmsave._layouts import (
    FinanceChainLayout,
    SponsorChainLayout,
    find_layout,
    fm27_27_0_0,
    fm27_27_1_0,
)
from fmsave._reader_stats import FinanceStats
from fmsave._scan import decode_date
from fmsave.models.common import CodedValue
from fmsave.models.finances import FinanceMonth, Sponsorship, SponsorType
from fmsave.readers._common import GAME_DB_SECTION, build_gap_padded_struct
from fmsave.readers.clubs import ClubIndex, ClubRecordSpan

_MONTHS_PER_YEAR = 12
_ROW_COUNT_STRUCT = struct.Struct("<I")
_BALANCE = struct.Struct("<i")
_AMOUNT_HIGH_BIT = 1 << 31

_FINANCE_ROW_FIELDS = (
    "balance",
    "transfer_allocated",
    "transfer_remaining",
    "wage_budget",
    "wage_payroll",
    "income_excluding_transfers",
    "net_transfers",
    "wage_bill",
    "net",
    "expenditure_excluding_transfers",
    "total_income",
    "total_expenditure",
)


@dataclass(frozen=True, slots=True)
class FinanceLayouts:
    """The layouts the finance reader uses."""

    chains: FinanceChainLayout
    sponsors: SponsorChainLayout

    def for_clubs(self, club_index: ClubIndex) -> FinanceLayouts:
        """Use the finance suffix paired with the club layout that passed the table walk."""
        if club_index.table_layout is fm27_27_0_0.CLUB_TABLE:
            return replace(self, sponsors=fm27_27_0_0.SPONSOR_CHAINS)
        if club_index.table_layout is fm27_27_1_0.CLUB_TABLE:
            return replace(self, sponsors=fm27_27_1_0.SPONSOR_CHAINS)
        return self


def find_finance_layouts(game_db_schema: int | None, build: str) -> FinanceLayouts:
    """Look up the finance layouts for a `game_db` schema, falling back to the build."""
    return FinanceLayouts(
        chains=find_layout(FinanceChainLayout, GAME_DB_SECTION, game_db_schema, build).layout,
        sponsors=find_layout(SponsorChainLayout, GAME_DB_SECTION, game_db_schema, build).layout,
    )


@dataclass(frozen=True, slots=True)
class _FinanceRowReader:
    """One layout's row struct and the positions of the fields in what it unpacks.

    `row_struct` unpacks a whole row from its start; `index_by_name` gives each field's place in
    the result, and `tag_index`, `balance_index`, `wage_budget_index` and `wage_payroll_index`
    are the four the locator judges a candidate row by. The last five are the ones it also
    balances a row of a short chain by.
    """

    row_struct: struct.Struct
    index_by_name: Mapping[str, int]
    tag_index: int
    balance_index: int
    wage_budget_index: int
    wage_payroll_index: int
    net_index: int
    income_excluding_transfers_index: int
    expenditure_excluding_transfers_index: int
    total_income_index: int
    total_expenditure_index: int


@functools.cache
def _finance_row_reader(layout: FinanceChainLayout) -> _FinanceRowReader:
    """The layout's row struct, built on first use for each layout.

    Raises:
        ValueError: Two row fields overlap, or a field starts before the row's tag byte.
    """
    row_struct, _start_offset, index_by_name = build_gap_padded_struct(
        [
            (0, "B", "tag"),
            (layout.balance_offset, "i", "balance"),
            (layout.transfer_allocated_offset, "i", "transfer_allocated"),
            (layout.transfer_remaining_offset, "i", "transfer_remaining"),
            (layout.wage_budget_offset, "I", "wage_budget"),
            (layout.wage_payroll_offset, "I", "wage_payroll"),
            (layout.income_excluding_transfers_offset, "i", "income_excluding_transfers"),
            (layout.net_transfers_offset, "i", "net_transfers"),
            (layout.wage_bill_offset, "i", "wage_bill"),
            (layout.net_offset, "i", "net"),
            (
                layout.expenditure_excluding_transfers_offset,
                "i",
                "expenditure_excluding_transfers",
            ),
            (layout.total_income_offset, "i", "total_income"),
            (layout.total_expenditure_offset, "i", "total_expenditure"),
        ],
        start_offset=0,
    )
    return _FinanceRowReader(
        row_struct=row_struct,
        index_by_name=FrozenMapping(index_by_name),
        tag_index=index_by_name["tag"],
        balance_index=index_by_name["balance"],
        wage_budget_index=index_by_name["wage_budget"],
        wage_payroll_index=index_by_name["wage_payroll"],
        net_index=index_by_name["net"],
        income_excluding_transfers_index=index_by_name["income_excluding_transfers"],
        expenditure_excluding_transfers_index=index_by_name["expenditure_excluding_transfers"],
        total_income_index=index_by_name["total_income"],
        total_expenditure_index=index_by_name["total_expenditure"],
    )


@functools.cache
def _sponsor_kind_labels(kind_names: tuple[tuple[int, str], ...]) -> Mapping[int, SponsorType]:
    """The label each named kind code reads as; a code the layout does not name is absent.

    Raises:
        ValueError: A code is named twice, or a name is not a `SponsorType` member.
    """
    labels: dict[int, SponsorType] = {}
    for code, member_name in kind_names:
        if code in labels:
            raise ValueError(f"sponsor kind {code} is named twice")
        try:
            labels[code] = SponsorType[member_name]
        except KeyError:
            raise ValueError(
                f"sponsor kind {code} names {member_name!r}, which is not a SponsorType member"
            ) from None
    return FrozenMapping(labels)


@functools.cache
def _sponsor_row_struct(layout: SponsorChainLayout) -> tuple[struct.Struct, Mapping[str, int]]:
    """The layout's sponsor row struct and the position of each field in what it unpacks.

    The two dates stay in the struct only so the build-time overlap check covers their bytes;
    their values are read by `decode_date`, never from the unpacked tuple.

    Raises:
        ValueError: Two row fields overlap, or a field starts before the row's tag byte.
    """
    row_struct, _start_offset, index_by_name = build_gap_padded_struct(
        [
            (0, "B", "tag"),
            (layout.type_offset, "B", "type"),
            (layout.start_offset, "I", "start"),
            (layout.end_offset, "I", "end"),
            (layout.flag10_offset, "B", "flag10"),
            (layout.total_offset, "I", "total"),
            (layout.u15_offset, "H", "u15"),
            (layout.b17_offset, "B", "b17"),
            (layout.enum18_offset, "B", "enum18"),
            (layout.b19_offset, "B", "b19"),
            (layout.annual_offset, "I", "annual"),
        ],
        start_offset=0,
    )
    return row_struct, FrozenMapping(index_by_name)


def searched_record(span: ClubRecordSpan, layout: FinanceChainLayout) -> bool:
    """Whether a club record is long enough to be searched for a finance chain.

    Every record holding a chain on the saves measured is at least 2,347 bytes, so this filter
    costs no club its series and skips most records. It is the one place the size is judged: the
    locator and the pass that counts searched records both ask here.
    """
    return span.record_end - span.record_start >= layout.minimum_record_bytes


def locate_finance_chain(
    game_db: bytes, span: ClubRecordSpan, layout: FinanceChainLayout
) -> tuple[int, int, int] | None:
    """(first row offset, row count, chains found) for a club record, or None for no chain.

    A record shorter than the layout's minimum is not searched at all, which costs no club a
    series and skips most records. A chain is accepted only when its stored count is inside the
    layout's range, the whole chain fits inside the record, and every row carries the tag, a
    balance inside the layout's range and weekly wage figures no larger than its ceiling. The
    search resumes past an accepted chain, so a row inside it can never open a chain of its
    own, and the count says whether a second chain follows the one that is returned.

    Only a record holding no such chain falls back to its first short chain, one whose count is
    inside the layout's short range and whose rows pass those tests and also balance: a count
    of one or two is no evidence alone, and a stray tag byte in front of one rarely balances.
    Money must also move in at least one of its rows, since a row of zeros balances whatever
    bytes it was read from. A short chain is returned as the one chain found.
    """
    if not searched_record(span, layout):
        return None
    record_start = span.record_start
    record_end = span.record_end
    reader = _finance_row_reader(layout)
    unpack_row = reader.row_struct.unpack_from
    row_bytes = layout.row_bytes
    tag = layout.tag
    tag_byte = bytes((tag,))
    tag_index = reader.tag_index
    balance_index = reader.balance_index
    wage_budget_index = reader.wage_budget_index
    wage_payroll_index = reader.wage_payroll_index
    net_index = reader.net_index
    income_excluding_transfers_index = reader.income_excluding_transfers_index
    expenditure_excluding_transfers_index = reader.expenditure_excluding_transfers_index
    total_income_index = reader.total_income_index
    total_expenditure_index = reader.total_expenditure_index
    lowest_count, highest_count = layout.count_range
    lowest_short_count, highest_short_count = layout.short_count_range
    lowest_balance, highest_balance = layout.balance_range
    weekly_maximum = layout.weekly_maximum
    unpack_row_count = _ROW_COUNT_STRUCT.unpack_from
    find_tag = game_db.find

    def rows_check_out(head: int, chain_end: int, *, balanced: bool) -> bool:
        money_moved = not balanced
        for row_offset in range(head, chain_end, row_bytes):
            row = unpack_row(game_db, row_offset)
            if (
                row[tag_index] != tag
                or not lowest_balance <= row[balance_index] <= highest_balance
                or row[wage_budget_index] > weekly_maximum
                or row[wage_payroll_index] > weekly_maximum
            ):
                return False
            if balanced:
                if (
                    row[net_index] != row[total_income_index] - row[total_expenditure_index]
                    or not 0
                    <= row[expenditure_excluding_transfers_index]
                    <= row[total_expenditure_index]
                    or not 0 <= row[income_excluding_transfers_index] <= row[total_income_index]
                ):
                    return False
                money_moved = money_moved or bool(
                    row[total_income_index] or row[total_expenditure_index]
                )
        return money_moved

    # The row count sits in front of the first row, so a head cannot start before there is room
    # for it inside the record.
    position = record_start - min(layout.count_offset, 0)
    first_chain: tuple[int, int] | None = None
    first_short_chain: tuple[int, int] | None = None
    chains_found = 0
    head = find_tag(tag_byte, position, record_end)
    while head >= 0:
        row_count: int = unpack_row_count(game_db, head + layout.count_offset)[0]
        chain_end = head + row_bytes * row_count
        if chain_end <= record_end:
            if lowest_count <= row_count <= highest_count:
                if rows_check_out(head, chain_end, balanced=False):
                    chains_found += 1
                    if first_chain is None:
                        first_chain = (head, row_count)
                    head = find_tag(tag_byte, chain_end, record_end)
                    continue
            elif (
                first_short_chain is None
                and lowest_short_count <= row_count <= highest_short_count
                and rows_check_out(head, chain_end, balanced=True)
            ):
                first_short_chain = (head, row_count)
        head = find_tag(tag_byte, head + 1, record_end)
    if first_chain is not None:
        return first_chain[0], first_chain[1], chains_found
    if first_short_chain is not None:
        return first_short_chain[0], first_short_chain[1], 1
    return None


@dataclass(frozen=True, slots=True)
class _SponsorChainResult:
    first_row: int
    row_count: int
    valid: bool
    suffix_start: int
    reversed_date_rows: frozenset[int] = frozenset()
    unsupported_amount_rows: frozenset[int] = frozenset()
    amount_rejection_reasons: frozenset[str] = frozenset()
    rejection_reason: str | None = None


def locate_sponsor_chain(
    game_db: bytes, search_start: int, record_end: int, layout: SponsorChainLayout
) -> tuple[int, int] | None:
    """The owned primary list when every row passes, or None for absent/invalid data."""
    result = _inspect_sponsor_chain(game_db, search_start, record_end, layout)
    return (result.first_row, result.row_count) if result is not None and result.valid else None


def _inspect_sponsor_chain(
    game_db: bytes,
    search_start: int,
    record_end: int,
    layout: SponsorChainLayout,
    *,
    counted_sponsor_count_at: int | None = None,
) -> _SponsorChainResult | None:
    """The structurally owned primary sponsor list, including an explicit empty list.

    The counted prefix determines one list position. Missing, truncated or invalid prefix
    data yields None; later sponsor-shaped bytes are never a fallback. A positive count
    requires every row to pass tag, flag, calendar-date and monetary checks. Once ownership
    is established, historical contract dates use the ordinary game date format; an
    empirical search-year window is unnecessary. Lists with invalid rows are marked
    invalid so coverage cannot hide missing rows. Some layouts identify reversed dates
    for partial reads. A club-table boundary match can also let readers retain the
    neighbors of an unsupported amount row.
    """
    if search_start < 0 or record_end > len(game_db) or search_start >= record_end:
        return None
    count_at = search_start + layout.prefix_count_offset
    if count_at >= record_end:
        return None
    if game_db[search_start : search_start + len(layout.prefix_marker)] != layout.prefix_marker:
        return None

    def valid_prefix_date(at: int) -> bool:
        return game_db[at : at + 4] == layout.prefix_marker or decode_date(game_db, at) is not None

    if any(not valid_prefix_date(search_start + offset) for offset in layout.prefix_date_offsets):
        return None
    entries_start = count_at + 1
    entries_end = entries_start + game_db[count_at] * layout.prefix_entry_bytes
    primary_count_at = entries_end + layout.prefix_suffix_bytes - 1
    if primary_count_at >= record_end:
        return None
    for entry_at in range(entries_start, entries_end, layout.prefix_entry_bytes):
        reserved_at = entry_at + layout.prefix_entry_reserved_offset
        if (
            game_db[reserved_at : reserved_at + len(layout.prefix_entry_reserved)]
            != layout.prefix_entry_reserved
        ):
            return None
    if any(
        game_db[entries_end + offset : entries_end + offset + len(expected)] != expected
        for offset, expected in layout.prefix_suffix_fixed
    ) or any(
        not valid_prefix_date(entries_end + offset) for offset in layout.prefix_suffix_date_offsets
    ):
        return None
    first_row = primary_count_at - layout.count_offset
    row_count = game_db[primary_count_at]
    run_end = first_row + layout.row_bytes * row_count
    rejected = _SponsorChainResult(first_row, row_count, valid=False, suffix_start=entries_end)
    if run_end > record_end:
        return replace(rejected, rejection_reason="truncated_run")
    if row_count == 0:
        return _SponsorChainResult(first_row, 0, valid=True, suffix_start=entries_end)

    row_struct, index_by_name = _sponsor_row_struct(layout)
    reversed_date_rows: set[int] = set()
    unsupported_amount_rows: set[int] = set()
    amount_rejection_reasons: set[str] = set()
    can_retain_neighbors = (
        layout.recover_neighbors_of_unsupported_amounts
        and counted_sponsor_count_at == primary_count_at
    )
    for row_offset in range(first_row, run_end, layout.row_bytes):
        row = row_struct.unpack_from(game_db, row_offset)
        if row[index_by_name["tag"]] != layout.tag:
            return replace(rejected, rejection_reason="row_tag")
        if row[index_by_name["flag10"]] > layout.flag10_maximum:
            return replace(rejected, rejection_reason="row_flag")
        start = decode_date(game_db, row_offset + layout.start_offset)
        end = decode_date(game_db, row_offset + layout.end_offset)
        if start is None or end is None:
            return replace(rejected, rejection_reason="row_date")
        total: int = row[index_by_name["total"]]
        annual: int = row[index_by_name["annual"]]
        total_above_maximum = total > layout.value_maximum
        if total_above_maximum or annual > total:
            reason = "total_above_maximum" if total_above_maximum else "annual_exceeds_total"
            both_in_range = max(total, annual) <= layout.value_maximum
            both_high_bit = min(total, annual) >= _AMOUNT_HIGH_BIT
            if not (can_retain_neighbors and end >= start and (both_in_range or both_high_bit)):
                return replace(rejected, rejection_reason=reason)
            unsupported_amount_rows.add(row_offset)
            amount_rejection_reasons.add("unsupported_amount" if total_above_maximum else reason)
        if (end - start).days < layout.minimum_row_days:
            if not layout.recover_reversed_dates or end >= start:
                return replace(rejected, rejection_reason="row_duration")
            reversed_date_rows.add(row_offset)
    if reversed_date_rows or unsupported_amount_rows:
        return _SponsorChainResult(
            first_row,
            row_count,
            valid=False,
            suffix_start=entries_end,
            reversed_date_rows=frozenset(reversed_date_rows),
            unsupported_amount_rows=frozenset(unsupported_amount_rows),
            amount_rejection_reasons=frozenset(amount_rejection_reasons),
        )
    return _SponsorChainResult(first_row, row_count, valid=True, suffix_start=entries_end)


def read_current_balance(
    game_db: bytes, span: ClubRecordSpan, layouts: FinanceLayouts
) -> int | None:
    """A club's balance on the save's date, or None.

    The word sits in the fixed suffix of the sponsor prefix behind the club's monthly finance
    chain, so it is read only when the chain is found and the prefix and its suffix pass their
    checks. None means the build has no layout for it, the record holds no chain, the prefix
    fails its checks, or the value is outside the chain layout's balance range.
    """
    balance_offset = layouts.sponsors.balance_offset
    # The word must lie inside the suffix, before the primary sponsor count that closes it.
    if balance_offset is None or not (
        0 <= balance_offset <= layouts.sponsors.prefix_suffix_bytes - 1 - _BALANCE.size
    ):
        return None
    chain_layout = layouts.chains
    located_chain = locate_finance_chain(game_db, span, chain_layout)
    if located_chain is None:
        return None
    head, row_count, _chains_found = located_chain
    sponsor_result = _inspect_sponsor_chain(
        game_db, head + chain_layout.row_bytes * row_count, span.record_end, layouts.sponsors
    )
    if sponsor_result is None:
        return None
    balance: int = _BALANCE.unpack_from(game_db, sponsor_result.suffix_start + balance_offset)[0]
    lowest_balance, highest_balance = chain_layout.balance_range
    return balance if lowest_balance <= balance <= highest_balance else None


def month_labels(clock: date, row_count: int, month_lag: int) -> tuple[date, ...]:
    """The first day of the month each row of a series covers, oldest first.

    The last row is `month_lag` months before the month the save's clock falls in, so with a
    lag of one it is the month before it. A simulation clock on a month's last day counts as
    the day after it because the series then includes that month.
    """
    next_day = clock + timedelta(days=1)
    closed_by = next_day if next_day.day == 1 else clock
    last_month_number = closed_by.year * _MONTHS_PER_YEAR + closed_by.month - 1 - month_lag
    return tuple(
        date(month_number // _MONTHS_PER_YEAR, month_number % _MONTHS_PER_YEAR + 1, 1)
        for month_number in range(last_month_number - row_count + 1, last_month_number + 1)
    )


def read_club_finances(
    game_db: bytes,
    club_index: ClubIndex,
    record_spans: Sequence[ClubRecordSpan],
    clock: date,
    layouts: FinanceLayouts,
    managed_club_exists: bool,
    *,
    month_label_clock: date | None = None,
) -> tuple[tuple[FinanceMonth, ...], tuple[Sponsorship, ...], FinanceStats]:
    """Every club's monthly finance rows and sponsor contracts, with what the pass counted.

    Clubs come in club index order and each club's months oldest first; its sponsors keep the
    order the save stores them in. A club whose record holds no chain yields no row at all,
    which is what most clubs of a save look like, and a save whose clubs hold none yields an
    empty table. Nothing here is a structural error, so this takes no file name: every value it
    reads lies inside a record the club scan has already accepted, and a record that holds no
    chain is a fact about the save rather than a layout that has moved.

    `month_label_clock` can precede the displayed `clock` when the month has yet to close.
    Each club's chain is searched in its span from `record_spans`, which `own_record_spans`
    cuts short at any record the club scan did not accept, so a club never takes the series
    of a rejected club stored after it.
    """
    chain_layout = layouts.chains
    reader = _finance_row_reader(chain_layout)
    unpack_row = reader.row_struct.unpack_from
    index_by_name = reader.index_by_name
    field_indexes = tuple(index_by_name[field_name] for field_name in _FINANCE_ROW_FIELDS)
    row_bytes = chain_layout.row_bytes
    month_lag = chain_layout.month_lag
    label_clock = month_label_clock or clock
    sponsor_layout = layouts.sponsors
    span_by_club_uid = {span.club_uid: span for span in record_spans}

    months: list[FinanceMonth] = []
    sponsorships: list[Sponsorship] = []
    records_searched = 0
    clubs_with_series = 0
    clubs_with_two_chains = 0
    net_identity_rows = 0
    balance_steps = 0
    balance_continuous_steps = 0
    opening_balance_steps = 0
    expenditure_split_rows = 0
    clubs_with_sponsors = 0
    clubs_with_empty_sponsor_lists = 0
    sponsor_lists_rejected = 0
    sponsor_lists_with_inferred_dates = 0
    sponsor_rejection_reasons: Counter[str] = Counter()
    for club in club_index.clubs:
        span = span_by_club_uid.get(club.uid)
        if span is None or not searched_record(span, chain_layout):
            continue
        records_searched += 1
        located_chain = locate_finance_chain(game_db, span, chain_layout)
        if located_chain is None:
            continue
        head, row_count, chains_found = located_chain
        clubs_with_series += 1
        if chains_found > 1:
            clubs_with_two_chains += 1
        previous_balance: int | None = None
        previous_net = 0
        for step_index, (month, row_offset) in enumerate(
            zip(
                month_labels(label_clock, row_count, month_lag),
                range(head, head + row_bytes * row_count, row_bytes),
                strict=True,
            )
        ):
            row = unpack_row(game_db, row_offset)
            (
                balance,
                transfer_allocated,
                transfer_remaining,
                wage_budget,
                wage_payroll,
                income_excluding_transfers,
                net_transfers,
                wage_bill,
                net,
                expenditure_excluding_transfers,
                total_income,
                total_expenditure,
            ) = (row[field_index] for field_index in field_indexes)
            months.append(
                FinanceMonth(
                    club_uid=club.uid,
                    club_name=club.name,
                    month=month,
                    balance=balance,
                    transfer_budget_allocated=transfer_allocated,
                    transfer_budget_remaining=transfer_remaining,
                    wage_budget_weekly=wage_budget,
                    wage_payroll_weekly=wage_payroll,
                    income_excluding_transfers=income_excluding_transfers,
                    net_transfers=net_transfers,
                    wage_bill=wage_bill,
                    net=net,
                    expenditure_excluding_transfers=expenditure_excluding_transfers,
                    total_income=total_income,
                    total_expenditure=total_expenditure,
                )
            )
            if net == total_income - total_expenditure:
                net_identity_rows += 1
            if 0 <= expenditure_excluding_transfers <= total_expenditure:
                expenditure_split_rows += 1
            if previous_balance is not None:
                balance_steps += 1
                if balance == previous_balance + net:
                    balance_continuous_steps += 1
                elif step_index == 1 and balance == previous_balance + previous_net + net:
                    # The oldest row holds an opening balance, before its own month's net.
                    balance_continuous_steps += 1
                    opening_balance_steps += 1
            previous_balance = balance
            previous_net = net
        sponsor_result = _inspect_sponsor_chain(
            game_db,
            head + row_bytes * row_count,
            span.record_end,
            sponsor_layout,
            counted_sponsor_count_at=span.sponsor_count_at,
        )
        if sponsor_result is None:
            continue
        if sponsor_result.rejection_reason is not None:
            sponsor_lists_rejected += 1
            sponsor_rejection_reasons[sponsor_result.rejection_reason] += 1
            continue
        if sponsor_result.row_count == 0:
            clubs_with_empty_sponsor_lists += 1
            continue
        club_sponsors, date_rejections, inferred_dates = _club_sponsorships(
            game_db, club.uid, club.name, sponsor_result, sponsor_layout, clock
        )
        sponsor_lists_with_inferred_dates += inferred_dates
        # Count skipped rows separately from dates inferred for returned rows.
        skipped_rows = sponsor_result.row_count - len(club_sponsors)
        if skipped_rows:
            sponsor_lists_rejected += 1
            sponsor_rejection_reasons.update(sponsor_result.amount_rejection_reasons)
            if date_rejections:
                sponsor_rejection_reasons["unrecovered_reversed_dates"] += 1
                sponsor_rejection_reasons.update(date_rejections)
        if club_sponsors:
            clubs_with_sponsors += 1
            sponsorships.extend(club_sponsors)
    return (
        tuple(months),
        tuple(sponsorships),
        FinanceStats(
            records_searched=records_searched,
            clubs_with_series=clubs_with_series,
            clubs_with_two_chains=clubs_with_two_chains,
            rows=len(months),
            net_identity_rows=net_identity_rows,
            balance_steps=balance_steps,
            balance_continuous_steps=balance_continuous_steps,
            opening_balance_steps=opening_balance_steps,
            expenditure_split_rows=expenditure_split_rows,
            clubs_with_sponsors=clubs_with_sponsors,
            sponsor_rows=len(sponsorships),
            clubs_with_empty_sponsor_lists=clubs_with_empty_sponsor_lists,
            sponsor_lists_rejected=sponsor_lists_rejected,
            sponsor_lists_with_inferred_dates=sponsor_lists_with_inferred_dates,
            sponsor_lists_strict=sponsor_layout.reject_invalid_lists,
            sponsor_rejection_reasons=tuple(sorted(sponsor_rejection_reasons.items())),
            managed_club_exists=managed_club_exists,
        ),
    )


def _sponsor_date_rejection(
    later: date | None, earlier: date | None, total: int, annual: int, clock: date
) -> str | None:
    """Explain why a reversed-date row cannot be recovered, if any check fails."""
    if later is None or earlier is None:
        return "reversed_dates_invalid_date"
    if later >= clock:
        return "reversed_dates_not_historical"
    if annual == 0:
        return "reversed_dates_no_annual_amount"
    anniversary = later - timedelta(days=1)
    years = anniversary.year - earlier.year
    if years <= 0 or (anniversary.month, anniversary.day) != (earlier.month, earlier.day):
        return "reversed_dates_non_anniversary"
    if abs(total - years * annual) * 366 > annual:
        return "reversed_dates_amount_mismatch"
    return None


def _club_sponsorships(
    game_db: bytes,
    club_uid: int,
    club_name: str,
    chain: _SponsorChainResult,
    layout: SponsorChainLayout,
    clock: date,
) -> tuple[list[Sponsorship], set[str], bool]:
    """Return one club's sponsor rows, skipped date reasons, and whether any dates were inferred."""
    row_struct, index_by_name = _sponsor_row_struct(layout)
    kind_labels = _sponsor_kind_labels(layout.kind_names)
    unpack_row = row_struct.unpack_from
    first_row, row_count = chain.first_row, chain.row_count
    rows: list[Sponsorship] = []
    date_rejections: set[str] = set()
    inferred_dates = False
    for row_offset in range(first_row, first_row + layout.row_bytes * row_count, layout.row_bytes):
        if row_offset in chain.unsupported_amount_rows:
            continue
        row = unpack_row(game_db, row_offset)
        kind_code = row[index_by_name["type"]]
        start = decode_date(game_db, row_offset + layout.start_offset)
        end = decode_date(game_db, row_offset + layout.end_offset)
        total = row[index_by_name["total"]]
        annual = row[index_by_name["annual"]]
        dates_reordered = row_offset in chain.reversed_date_rows
        if dates_reordered:
            rejection = _sponsor_date_rejection(start, end, total, annual, clock)
            if rejection == "reversed_dates_non_anniversary":
                inferred_dates = True
            elif rejection is not None:
                date_rejections.add(rejection)
                continue
            start, end = end, start
        rows.append(
            Sponsorship(
                club_uid=club_uid,
                club_name=club_name,
                kind=CodedValue(
                    label=kind_labels.get(kind_code, SponsorType.UNKNOWN), raw=kind_code
                ),
                start=start,
                end=end,
                total_value=total,
                annual_value=annual,
                unknown=FrozenMapping(
                    {
                        "flag10": row[index_by_name["flag10"]],
                        "u15": row[index_by_name["u15"]],
                        "b17": row[index_by_name["b17"]],
                        "enum18": row[index_by_name["enum18"]],
                        "b19": row[index_by_name["b19"]],
                    }
                ),
                dates_reordered=dates_reordered,
            )
        )
    return rows, date_rejections, inferred_dates
