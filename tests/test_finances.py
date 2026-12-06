from __future__ import annotations

import copy
import dataclasses
import pickle
import struct
import warnings
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

import fmsave
import fmsave._save as save_module
from fmsave import FinanceMonth, Sponsorship, SponsorType
from fmsave._checks import (
    FINANCES_READER,
    SPONSORSHIPS_READER,
    evaluate_finances,
    evaluate_sponsorships,
)
from fmsave._layouts import FULL_SAVE_MINIMUM_GAME_DB_BYTES, GateBounds, find_layout
from fmsave._reader_stats import FinanceStats
from fmsave._save import FINANCE_TABLES_CACHE_KEY, SPONSORSHIPS_TABLE_CACHE_KEY
from fmsave.export import record_to_dict
from fmsave.readers._common import GAME_DB_SECTION
from fmsave.readers.clubs import (
    ClubIndex,
    ClubRecordSpan,
    find_club_layouts,
    own_record_spans,
    read_club_index,
)
from fmsave.readers.finances import (
    _sponsor_kind_labels,  # pyright: ignore[reportPrivateUsage]
    _sponsor_row_struct,  # pyright: ignore[reportPrivateUsage]
    find_finance_layouts,
    locate_finance_chain,
    locate_sponsor_chain,
    month_labels,
    read_club_finances,
)
from tests.fixtures.career import (
    ATHLETIC_UID,
    BUILD_STRING,
    FINANCE_MONTH_VALUES,
    GAME_DB_SCHEMA,
    NORTHBRIDGE_UID,
    SPONSOR_A,
    SPONSOR_C,
    career_finance_rows,
)
from tests.fixtures.finances import (
    chain_gap_bytes,
    club_finance_bytes,
    finance_chain_bytes,
    finance_row_bytes,
    sponsor_chain_bytes,
    sponsor_row_bytes,
)
from tests.fixtures.game_db import club_record_bytes, game_db_body

FILE_NAME = "career example.fm"
CLOCK = date(2031, 3, 1)
BOUNDS = find_layout(GateBounds, GAME_DB_SECTION, GAME_DB_SCHEMA, BUILD_STRING).layout
LAYOUTS = find_finance_layouts(GAME_DB_SCHEMA, BUILD_STRING)
FULL_SIZE_GAME_DB_BYTES = 100 * 1024 * 1024
FRAGMENT_GAME_DB_BYTES = 1024 * 1024
# Enough zero bytes in front of a chain that the record holding it passes the size filter.
CHAIN_PADDING_BYTES = 1_600
EXAMPLE_CLUB_UID = 4001


def test_finances_lists_every_club_with_a_series_in_club_index_order(
    career_save_path: Path,
) -> None:
    with fmsave.open(career_save_path) as career_save:
        months = tuple(career_save.finances())
    assert [month.club_uid for month in months] == [NORTHBRIDGE_UID] * 3 + [ATHLETIC_UID] * 3
    assert [month.month for month in months[:3]] == [
        date(2030, 12, 1),
        date(2031, 1, 1),
        date(2031, 2, 1),
    ]


def test_a_month_row_carries_the_money_the_save_stores(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        months = tuple(career_save.finances())
    latest = months[2]
    assert latest == FinanceMonth(
        club_uid=NORTHBRIDGE_UID,
        club_name="Northbridge FC",
        month=date(2031, 2, 1),
        balance=950_000,
        transfer_budget_allocated=450_000,
        transfer_budget_remaining=300_000,
        wage_budget_weekly=30_000,
        wage_payroll_weekly=26_000,
        income_excluding_transfers=150_000,
        net_transfers=40_000,
        wage_bill=95_000,
        net=-50_000,
        expenditure_excluding_transfers=160_000,
        total_income=150_000,
        total_expenditure=200_000,
    )
    assert months[1].net_transfers == -30_000


def test_fm26_finance_statuses_do_not_use_fm27_evidence(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as save:
        report = fmsave.validate_save(save)
    assert report.game == "FM26"
    for field_name in (
        "income_excluding_transfers",
        "net_transfers",
        "wage_bill",
        "expenditure_excluding_transfers",
        "total_income",
        "total_expenditure",
        "transfer_budget_allocated",
    ):
        assert fmsave.field_status(FinanceMonth, field_name) == "unconfirmed"
        assert report.field_statuses[f"FinanceMonth.{field_name}"] == "unconfirmed"


def test_the_finance_stats_count_the_rows_and_their_arithmetic(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        stats = career_finance_stats(career_save)
    assert stats.balance_steps == 4
    assert stats.balance_continuous_steps == 4
    assert stats.net_identity_rows == 6
    assert stats.expenditure_split_rows == 6
    assert stats.rows == 6
    assert stats.clubs_with_series == 2
    assert stats.clubs_with_two_chains == 0
    assert stats.clubs_with_sponsors == 2
    assert stats.sponsor_rows == 3
    assert stats.managed_club_exists is True


def career_finance_stats(career_save: fmsave.Save) -> FinanceStats:
    """What one finance decode over an open save counted."""
    context = career_save._context
    with context.section(GAME_DB_SECTION) as game_db:
        club_index = context.club_index()
        _months, _sponsors, stats = read_club_finances(
            game_db, club_index, own_spans(game_db, club_index), CLOCK, LAYOUTS, True
        )
    return stats


def test_sponsorships_lists_the_first_run_of_each_club(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        sponsors = tuple(career_save.sponsorships())
    assert [sponsor.club_uid for sponsor in sponsors] == [
        NORTHBRIDGE_UID,
        NORTHBRIDGE_UID,
        ATHLETIC_UID,
    ]
    assert [sponsor.total_value for sponsor in sponsors] == [3_000_000, 400_000, 500_000]


def test_a_sponsor_row_carries_its_dates_values_and_unknown_bytes(
    career_save_path: Path,
) -> None:
    with fmsave.open(career_save_path) as career_save:
        sponsors = tuple(career_save.sponsorships())
    first, second, third = sponsors
    assert first.kind.label is SponsorType.GENERAL
    assert first.kind.raw == SPONSOR_A["sponsor_type"]
    assert first.start == date(2030, 7, 1)
    assert first.end == date(2033, 6, 30)
    assert first.total_value == 3_000_000
    assert first.annual_value == 1_000_000
    assert dict(first.unknown) == {"flag10": 1, "u15": 77, "b17": 0, "enum18": 2, "b19": 5}
    assert second.end == date(2028, 12, 31)
    assert second.annual_value == 0
    assert third.kind.raw == SPONSOR_C["sponsor_type"]
    assert third.club_name == "Example Athletic"


def test_month_labels_run_oldest_first_from_the_month_before_the_clock() -> None:
    assert month_labels(date(2031, 3, 1), 3, 1) == (
        date(2030, 12, 1),
        date(2031, 1, 1),
        date(2031, 2, 1),
    )
    assert month_labels(date(2031, 1, 15), 2, 1) == (date(2030, 11, 1), date(2030, 12, 1))


@pytest.mark.parametrize(
    ("clock", "last_month"),
    [
        pytest.param(date(2025, 8, 31), date(2025, 8, 1), id="31-day-month"),
        pytest.param(date(2025, 11, 30), date(2025, 11, 1), id="30-day-month"),
        pytest.param(date(2027, 2, 28), date(2027, 2, 1), id="february"),
        pytest.param(date(2028, 2, 29), date(2028, 2, 1), id="leap-february"),
        pytest.param(date(2025, 12, 31), date(2025, 12, 1), id="year-end"),
    ],
)
def test_a_clock_on_a_months_last_day_already_holds_that_months_row(
    clock: date, last_month: date
) -> None:
    assert month_labels(clock, 2, 1)[-1] == last_month


@pytest.mark.parametrize(
    "clock",
    [date(2026, 3, 30), date(2028, 2, 28), date(2026, 3, 1)],
    ids=["30th-of-a-31-day-month", "28th-of-a-leap-february", "first-day"],
)
def test_a_clock_before_a_months_last_day_holds_the_month_before(clock: date) -> None:
    assert month_labels(clock, 1, 1) == (
        date(clock.year - (clock.month == 1), (clock.month - 2) % 12 + 1, 1),
    )


@pytest.mark.parametrize(
    ("displayed_clock", "simulation_date", "expected_latest", "info_schema"),
    [
        pytest.param((6, 30, 0), (6, 29), (5, 1), 47, id="month-end-midnight"),
        pytest.param((6, 30, 13), (6, 29), (5, 1), 47, id="month-end-before-close"),
        pytest.param((6, 30, 66), (6, 30), (6, 1), 47, id="month-end-after-close"),
        pytest.param((7, 1, 0), (6, 30), (6, 1), 47, id="next-month-midnight"),
        pytest.param((6, 30, 0), None, (6, 1), 47, id="missing-simulation-clock"),
        pytest.param((6, 30, 0), (6, 29), (5, 1), 99, id="metadata-schema-fallback"),
    ],
)
def test_finance_month_end_uses_the_simulation_clock(
    tmp_path: Path,
    displayed_clock: tuple[int, int, int],
    simulation_date: tuple[int, int] | None,
    expected_latest: tuple[int, int],
    info_schema: int,
) -> None:
    from tests.fixtures.container import SectionFrame, packed_date, section_body
    from tests.test_fm27_experimental import fm27_fragment

    year = 2032
    displayed = date(year, *displayed_clock[:2])
    simulation = (
        packed_date(date(year, *simulation_date).timetuple().tm_yday, year, 72)
        if simulation_date is not None
        else packed_date(1, 1900)
    )
    data = one_club_game_db(club_finance_bytes(rows=career_finance_rows(), sponsors=()))
    path = fm27_fragment(
        tmp_path,
        game_db=data,
        info_schema=info_schema,
        game_info_date=simulation,
        summary_date=packed_date(displayed.timetuple().tm_yday, year, displayed_clock[2]),
        extra_sections=(SectionFrame("humans", section_body(".dat", 24, bytes(40))),),
    )

    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path)
    with save, warnings.catch_warnings():
        warnings.simplefilter("error", fmsave.UnknownBuildWarning)
        assert save.info.game_date == displayed
        assert save.finances()[-1].month == date(year, *expected_latest)


def own_spans(game_db: bytes, club_index: ClubIndex) -> tuple[ClubRecordSpan, ...]:
    return own_record_spans(
        game_db, club_index, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING).records
    )


def record_with_chain_bytes(
    chain: bytes, *, padding_bytes: int = CHAIN_PADDING_BYTES, trailer: bytes = b""
) -> tuple[bytes, int]:
    """Zero padding, one chain, then a trailer, and the offset of the chain's first row."""
    return bytes(padding_bytes) + chain + trailer, padding_bytes + struct.calcsize("<I")


def example_span(record: bytes, *, record_end: int | None = None) -> ClubRecordSpan:
    return ClubRecordSpan(
        club_uid=EXAMPLE_CLUB_UID,
        record_start=0,
        record_end=len(record) if record_end is None else record_end,
        team_list_end=None,
    )


def test_a_chain_is_found_only_where_its_count_and_its_rows_check_out() -> None:
    rows = career_finance_rows()
    record, head = record_with_chain_bytes(finance_chain_bytes(rows))
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) == (head, 3, 1)

    over_the_weekly_maximum = finance_row_bytes(
        **{**FINANCE_MONTH_VALUES[0], "wage_budget_weekly": 20_000_001}  # pyright: ignore[reportArgumentType]
    )
    broken_rows = (over_the_weekly_maximum, *rows[1:])
    broken, _head = record_with_chain_bytes(finance_chain_bytes(broken_rows))
    assert locate_finance_chain(broken, example_span(broken), LAYOUTS.chains) is None

    truncated_end = len(record) - 1
    assert (
        locate_finance_chain(record, example_span(record, record_end=truncated_end), LAYOUTS.chains)
        is None
    )

    short_record = record[: LAYOUTS.chains.minimum_record_bytes - 1]
    assert locate_finance_chain(short_record, example_span(short_record), LAYOUTS.chains) is None


@pytest.mark.parametrize("row_count", [1, 2])
def test_a_short_series_is_found_when_every_row_balances(row_count: int) -> None:
    """A career on its first days keeps one month per club, which is too short for the count
    range alone to tell from a stray tag byte, so each of its rows must also balance."""
    rows = career_finance_rows()[:row_count]
    record, head = record_with_chain_bytes(finance_chain_bytes(rows))
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) == (
        head,
        row_count,
        1,
    )


@pytest.mark.parametrize(
    "broken_values",
    [
        pytest.param({"net": 20_001}, id="net-is-not-income-less-expenditure"),
        pytest.param({"expenditure_excluding_transfers": 100_001}, id="split-above-the-total"),
        pytest.param({"expenditure_excluding_transfers": -1}, id="split-below-zero"),
        pytest.param({"income_excluding_transfers": 120_001}, id="income-split-above-the-total"),
        pytest.param(
            {
                "income_excluding_transfers": 0,
                "wage_bill": 0,
                "net": 0,
                "expenditure_excluding_transfers": 0,
                "total_income": 0,
                "total_expenditure": 0,
            },
            id="no-money-moves",
        ),
    ],
)
def test_a_short_series_whose_row_does_not_balance_is_not_found(
    broken_values: dict[str, int],
) -> None:
    row = finance_row_bytes(**{**FINANCE_MONTH_VALUES[0], **broken_values})  # pyright: ignore[reportArgumentType]
    record, _head = record_with_chain_bytes(finance_chain_bytes((row,)))
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) is None


def test_a_short_series_needs_money_to_move_in_only_one_of_its_rows() -> None:
    quiet_month = finance_row_bytes(
        **{  # pyright: ignore[reportArgumentType]
            **FINANCE_MONTH_VALUES[0],
            "income_excluding_transfers": 0,
            "wage_bill": 0,
            "net": 0,
            "expenditure_excluding_transfers": 0,
            "total_income": 0,
            "total_expenditure": 0,
        }
    )
    busy_month = finance_row_bytes(**FINANCE_MONTH_VALUES[0])  # pyright: ignore[reportArgumentType]
    record, head = record_with_chain_bytes(finance_chain_bytes((quiet_month, busy_month)))
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) == (head, 2, 1)


def test_a_full_series_wins_over_a_short_one_in_front_of_it() -> None:
    rows = career_finance_rows()
    short_chain = finance_chain_bytes(rows[:1])
    record, _short_head = record_with_chain_bytes(
        short_chain, trailer=bytes(64) + finance_chain_bytes(rows) + bytes(64)
    )
    full_head = CHAIN_PADDING_BYTES + len(short_chain) + 64 + struct.calcsize("<I")
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) == (full_head, 3, 1)


def test_a_second_chain_is_counted_and_the_first_one_is_used() -> None:
    rows = career_finance_rows()
    chain = finance_chain_bytes(rows)
    record, head = record_with_chain_bytes(chain, trailer=bytes(64) + chain + bytes(64))
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) == (head, 3, 2)


def test_a_row_inside_a_chain_never_opens_a_chain_of_its_own() -> None:
    # The four bytes in front of a row are the row before it, so a total expenditure inside the
    # count range makes the rest of the chain look like a chain of its own: five rows each
    # spending four, and the second row is a head whose stored count is the four rows after it.
    # A search resuming one byte past an accepted head would report two chains here.
    rows = tuple(
        finance_row_bytes(**{**FINANCE_MONTH_VALUES[0], "total_expenditure": 4})  # pyright: ignore[reportArgumentType]
        for _row_number in range(5)
    )
    record, head = record_with_chain_bytes(finance_chain_bytes(rows))
    assert locate_finance_chain(record, example_span(record), LAYOUTS.chains) == (head, 5, 1)


def sponsor_run_record(rows: Sequence[bytes]) -> bytes:
    return chain_gap_bytes() + sponsor_chain_bytes(rows) + bytes(8)


def test_a_sponsor_run_is_rejected_by_any_row_that_does_not_check_out() -> None:
    sound_row = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    record = sponsor_run_record((sound_row,))
    assert locate_sponsor_chain(record, 0, len(record), LAYOUTS.sponsors) == (140, 1)
    for broken_values in (
        {"flag10": 2},
        {"end": SPONSOR_A["start"]},
        {"annual": 4_000_000},
        {"start": struct.pack("<HH", 1, 1900)},
    ):
        broken = sponsor_run_record(
            (sponsor_row_bytes(**{**SPONSOR_A, **broken_values}),)  # pyright: ignore[reportArgumentType]
        )
        assert locate_sponsor_chain(broken, 0, len(broken), LAYOUTS.sponsors) is None


def one_club_game_db(trailing_bytes: bytes) -> bytes:
    record = club_record_bytes(
        club_index=1,
        uid=EXAMPLE_CLUB_UID,
        nation_id=3,
        fa_nation_id=3,
        city_id=77,
        name="Northbridge FC",
        short_name="Northbridge",
        team_ids=(70001,),
        trailing_bytes=trailing_bytes,
    )
    return game_db_body([record], [], gap_bytes=256)


def test_a_series_stored_by_a_record_the_club_scan_does_not_accept_is_nobodys() -> None:
    finance_bytes = club_finance_bytes(rows=career_finance_rows(), sponsors=(), facility_byte=17)
    northbridge = club_record_bytes(
        club_index=1,
        uid=EXAMPLE_CLUB_UID,
        nation_id=3,
        fa_nation_id=3,
        city_id=77,
        name="Northbridge FC",
        short_name="Northbridge",
        team_ids=(70001,),
        trailing_bytes=bytes(len(finance_bytes)),
    )
    # No FA nation, so the scan does not accept this club, and its series must not become
    # Northbridge's just because Northbridge is the accepted record in front of it.
    unaccepted = club_record_bytes(
        club_index=2,
        uid=EXAMPLE_CLUB_UID + 1,
        nation_id=3,
        fa_nation_id=0xFFFFFFFF,
        city_id=78,
        name="Example Rovers",
        short_name="Rovers",
        team_ids=(70002,),
        trailing_bytes=finance_bytes,
    )
    game_db = game_db_body([northbridge, unaccepted], [], gap_bytes=256)
    club_index = read_club_index(
        game_db, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME
    )
    months, sponsors, stats = read_club_finances(
        game_db, club_index, own_spans(game_db, club_index), CLOCK, LAYOUTS, True
    )
    assert [club.uid for club in club_index.clubs] == [EXAMPLE_CLUB_UID]
    assert months == ()
    assert sponsors == ()
    assert stats.clubs_with_series == 0


def test_a_club_with_no_sponsor_run_still_yields_its_months() -> None:
    game_db = one_club_game_db(
        club_finance_bytes(rows=career_finance_rows(), sponsors=(), facility_byte=17)
    )
    club_index = read_club_index(
        game_db, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME
    )
    months, sponsors, stats = read_club_finances(
        game_db, club_index, own_spans(game_db, club_index), CLOCK, LAYOUTS, True
    )
    assert len(months) == 3
    assert sponsors == ()
    assert stats.clubs_with_series == 1
    assert stats.clubs_with_sponsors == 0
    assert stats.clubs_with_empty_sponsor_lists == 1


def _series_stats(balances: Sequence[int]) -> FinanceStats:
    """The stats of one club whose career rows carry `balances` in place of their own."""
    rows = [
        finance_row_bytes(**{**values, "balance": balance})  # pyright: ignore[reportArgumentType]
        for values, balance in zip(FINANCE_MONTH_VALUES, balances, strict=True)
    ]
    game_db = one_club_game_db(club_finance_bytes(rows=rows, sponsors=(), facility_byte=17))
    club_index = read_club_index(
        game_db, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME
    )
    _months, _sponsors, stats = read_club_finances(
        game_db, club_index, own_spans(game_db, club_index), CLOCK, LAYOUTS, True
    )
    return stats


def test_an_oldest_row_holding_an_opening_balance_keeps_the_series_continuous() -> None:
    """A series begun with the career stores, in its oldest row, the balance before that
    month's net, so the second balance is the first plus both months' nets."""
    first, second, third = (values["balance"] for values in FINANCE_MONTH_VALUES)
    opening = first - FINANCE_MONTH_VALUES[0]["net"]
    stats = _series_stats((opening, second, third))
    assert stats.balance_steps == 2
    assert stats.balance_continuous_steps == 2
    assert stats.opening_balance_steps == 1


def test_only_the_first_step_may_start_from_an_opening_balance() -> None:
    first, second, _third = (values["balance"] for values in FINANCE_MONTH_VALUES)
    both_nets_later = second + FINANCE_MONTH_VALUES[1]["net"] + FINANCE_MONTH_VALUES[2]["net"]
    stats = _series_stats((first, second, both_nets_later))
    assert stats.balance_steps == 2
    assert stats.balance_continuous_steps == 1
    assert stats.opening_balance_steps == 0


def test_both_tables_survive_pickle_and_deepcopy(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        months = career_save.finances()
        sponsors = career_save.sponsorships()
    for table in (months, sponsors):
        assert pickle.loads(pickle.dumps(table)) == table
        assert copy.deepcopy(table) == table
    for record in (months[0], sponsors[0]):
        assert pickle.loads(pickle.dumps(record)) == record
        assert copy.deepcopy(record) == record


def test_one_decode_builds_both_tables_and_a_closed_save_raises(
    career_save_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decodes: list[int] = []
    decode_finances = save_module.read_club_finances

    def counting_read_club_finances(*arguments: object, **keyword_arguments: object) -> object:
        decodes.append(1)
        return decode_finances(*arguments, **keyword_arguments)  # pyright: ignore[reportCallIssue, reportArgumentType]

    monkeypatch.setattr(save_module, "read_club_finances", counting_read_club_finances)
    career_save = fmsave.open(career_save_path)
    try:
        assert len(career_save.finances()) == 6
        assert len(career_save.sponsorships()) == 3
        assert len(decodes) == 1
    finally:
        career_save.close()
    for read_table in (career_save.finances, career_save.sponsorships):
        with pytest.raises(fmsave.SaveClosedError):
            read_table()


# A club, row and step population invented here, so that no count in this file comes from a
# real save. The three numbers are each other's arithmetic -- a thousand clubs of ten months
# give ten thousand rows, and one step fewer per club gives nine thousand steps -- and each is
# round, so every share below is an exact count.
CLUBS_WITH_A_SERIES = 1_000
FINANCE_ROWS = 10_000
FINANCE_BALANCE_STEPS = FINANCE_ROWS - CLUBS_WITH_A_SERIES
# The floors these counts are judged against, named here so each case straddles one of them by
# a single row, step or club rather than by a figure written out by hand.
ROW_SHARE_FLOOR = 0.99
BALANCE_CONTINUITY_FLOOR = 0.80
SPONSOR_SHARE_FLOOR = 0.95
# What a sound decode scores: every row holds together, and the balance steps that do not are
# the transfer-window months, which is well clear of their floor.
HEALTHY_BALANCE_CONTINUOUS_SHARE = 0.94


def rows_at_share(share: float) -> int:
    return round(share * FINANCE_ROWS)


def steps_at_share(share: float) -> int:
    return round(share * FINANCE_BALANCE_STEPS)


def clubs_at_share(share: float) -> int:
    return round(share * CLUBS_WITH_A_SERIES)


def passing_finance_stats() -> FinanceStats:
    """An invented save the shape a sound decode gives, inside every bound."""
    return FinanceStats(
        records_searched=FINANCE_ROWS,
        clubs_with_series=CLUBS_WITH_A_SERIES,
        clubs_with_two_chains=0,
        rows=FINANCE_ROWS,
        net_identity_rows=FINANCE_ROWS,
        balance_steps=FINANCE_BALANCE_STEPS,
        balance_continuous_steps=steps_at_share(HEALTHY_BALANCE_CONTINUOUS_SHARE),
        expenditure_split_rows=FINANCE_ROWS,
        clubs_with_sponsors=CLUBS_WITH_A_SERIES,
        sponsor_rows=2 * CLUBS_WITH_A_SERIES,
        managed_club_exists=True,
    )


def failed_gate_names(stats: FinanceStats) -> list[str]:
    gates = evaluate_finances(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES) + evaluate_sponsorships(
        stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES
    )
    return [gate.name for gate in gates if gate.applied and not gate.passed]


def test_a_sound_finance_shape_passes_every_finance_gate() -> None:
    assert failed_gate_names(passing_finance_stats()) == []


# Each share floor, with the population that meets it exactly and the one a single row, step or
# club short of it. A bound that moved would leave one of these two cases on the wrong side.
SHARE_FLOORS = (
    ("finance_net_identity", "net_identity_rows", rows_at_share(ROW_SHARE_FLOOR)),
    ("finance_expenditure_split", "expenditure_split_rows", rows_at_share(ROW_SHARE_FLOOR)),
    (
        "finance_balance_continuity",
        "balance_continuous_steps",
        steps_at_share(BALANCE_CONTINUITY_FLOOR),
    ),
    ("finance_clubs_with_sponsors", "clubs_with_sponsors", clubs_at_share(SPONSOR_SHARE_FLOOR)),
)


@pytest.mark.parametrize(
    ("gate_name", "field_name", "on_the_floor"),
    SHARE_FLOORS,
    ids=[gate_name for gate_name, _field, _count in SHARE_FLOORS],
)
def test_each_finance_share_passes_on_its_floor_and_fails_one_unit_below_it(
    gate_name: str, field_name: str, on_the_floor: int
) -> None:
    passes = dataclasses.replace(passing_finance_stats(), **{field_name: on_the_floor})
    fails = dataclasses.replace(passing_finance_stats(), **{field_name: on_the_floor - 1})

    assert gate_name not in failed_gate_names(passes)
    assert failed_gate_names(fails) == [gate_name]


@pytest.mark.parametrize(
    ("replacements", "expected_failure"),
    [
        ({"clubs_with_two_chains": 1}, "finance_clubs_with_two_chains"),
        ({"clubs_with_series": 0, "clubs_with_sponsors": 0}, "finance_series_minimum"),
    ],
)
def test_each_finance_count_fails_on_its_own_misalignment(
    replacements: dict[str, int], expected_failure: str
) -> None:
    stats = dataclasses.replace(passing_finance_stats(), **replacements)
    assert expected_failure in failed_gate_names(stats)


# The three shares each shift of the money fields scores in the layout's own record of them:
# read one byte late, four bytes late and one byte early. A share is a property of the format
# rather than a count from any one save, so these are what the floors have to fail whatever
# save they run on. Reading one byte early is the case the balance-continuity floor does
# **not** catch, because a shift of one field leaves the balance steps almost intact; the net
# identity is what catches it, which is why that case expects two failures rather than three.
SHIFTED_SHARES = (
    ("one byte late", 0.003, 0.009, 0.003),
    ("four bytes late", 0.0, 0.55, 0.0),
    ("one byte early", 0.89, 0.51, 0.83),
)
SHIFTED_SHARE_CASES = tuple(
    (
        shift,
        {
            "net_identity_rows": rows_at_share(net_identity_share),
            "expenditure_split_rows": rows_at_share(split_share),
            "balance_continuous_steps": steps_at_share(continuity_share),
        },
        [
            "finance_net_identity",
            *(
                ["finance_balance_continuity"]
                if continuity_share < BALANCE_CONTINUITY_FLOOR
                else []
            ),
            "finance_expenditure_split",
        ],
    )
    for shift, net_identity_share, split_share, continuity_share in SHIFTED_SHARES
)


@pytest.mark.parametrize(
    ("shift", "replacements", "expected_failures"),
    SHIFTED_SHARE_CASES,
    ids=[shift for shift, _replacements, _failures in SHIFTED_SHARE_CASES],
)
def test_a_shifted_field_read_fails_the_shares_it_is_measured_to_break(
    shift: str, replacements: dict[str, int], expected_failures: list[str]
) -> None:
    stats = dataclasses.replace(passing_finance_stats(), **replacements)
    assert failed_gate_names(stats) == expected_failures


def no_series_stats(*, managed_club_exists: bool) -> FinanceStats:
    """What a save whose clubs keep no finance series at all counts."""
    return FinanceStats(
        records_searched=FINANCE_ROWS,
        clubs_with_series=0,
        clubs_with_two_chains=0,
        rows=0,
        net_identity_rows=0,
        balance_steps=0,
        balance_continuous_steps=0,
        expenditure_split_rows=0,
        clubs_with_sponsors=0,
        sponsor_rows=0,
        managed_club_exists=managed_club_exists,
    )


def test_no_series_on_a_managed_save_fails_a_count_floor_in_each_reader() -> None:
    stats = no_series_stats(managed_club_exists=True)
    # One failure in each of the two readers the pass feeds. Without the sponsor floor the
    # sponsorship reader reported ok while handing back nothing, which is what it looks like
    # when the finance locator finds no chain to search behind.
    assert failed_gate_names(stats) == ["finance_series_minimum", "sponsor_clubs_minimum"]
    applied_gates = [
        gate.name
        for gate in evaluate_finances(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
        + evaluate_sponsorships(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
        if gate.applied
    ]
    # The three shares and the sponsor share have no denominator, so only the counts apply.
    assert applied_gates == [
        "finance_clubs_with_two_chains",
        "finance_series_minimum",
        "sponsor_clubs_minimum",
    ]


# The smallest career the sponsor floor has to pass: one club keeping a series, with the one
# sponsor run that makes the share read 1.0. One club fewer is a decode that found nothing.
SPONSOR_FLOOR = 1


def one_club_stats(clubs_with_sponsors: int) -> FinanceStats:
    """An invented save whose single club with a series holds `clubs_with_sponsors` runs."""
    return dataclasses.replace(
        passing_finance_stats(),
        clubs_with_series=1,
        clubs_with_sponsors=clubs_with_sponsors,
        sponsor_rows=3 * clubs_with_sponsors,
    )


def test_the_sponsor_floor_passes_on_its_smallest_career_and_fails_one_club_below_it() -> None:
    assert failed_gate_names(one_club_stats(SPONSOR_FLOOR)) == []
    # A club short of the floor is a save with a series and no run at all, which the share
    # reads as zero, so the floor never takes a save down on its own: where it is the only
    # voice left is the no-series case above, where the share has nothing to divide by.
    assert failed_gate_names(one_club_stats(SPONSOR_FLOOR - 1)) == [
        "finance_clubs_with_sponsors",
        "sponsor_clubs_minimum",
    ]


def test_the_sponsor_floor_stays_clear_of_a_run_misread_the_share_catches() -> None:
    # A sponsor run read from the wrong stride, count byte or field leaves a minority of the
    # clubs with a run rather than none. Three times a reading of that size is above the count
    # a small career legitimately holds, so the floor deliberately does not reach it and the
    # share is what fails.
    partial = dataclasses.replace(
        passing_finance_stats(), clubs_with_sponsors=clubs_at_share(0.2), sponsor_rows=400
    )
    assert failed_gate_names(partial) == ["finance_clubs_with_sponsors"]


def test_no_series_and_no_managed_club_fails_nothing() -> None:
    stats = no_series_stats(managed_club_exists=False)
    gates = evaluate_finances(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES) + evaluate_sponsorships(
        stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES
    )
    assert failed_gate_names(stats) == []
    assert [gate.name for gate in gates if gate.applied] == ["finance_clubs_with_two_chains"]


def test_no_finance_gate_applies_to_a_fragment() -> None:
    stats = dataclasses.replace(passing_finance_stats(), clubs_with_series=0, rows=0)
    gates = evaluate_finances(stats, BOUNDS, FRAGMENT_GAME_DB_BYTES) + evaluate_sponsorships(
        stats, BOUNDS, FRAGMENT_GAME_DB_BYTES
    )
    assert gates
    assert not any(gate.applied for gate in gates)
    assert BOUNDS.minimum_applies_from_bytes == FULL_SAVE_MINIMUM_GAME_DB_BYTES


def failing_evaluate_finances(*_args: object) -> tuple[fmsave.GateResult, ...]:
    return (fmsave.GateResult("finance_net_identity", 0.0, 0.99, None, False, True),)


def test_a_failed_finance_check_stops_both_tables(
    career_save_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fmsave import _checks

    monkeypatch.setattr(_checks, "evaluate_finances", failing_evaluate_finances)
    with fmsave.open(career_save_path, strict=True) as career_save:
        for read_table in (career_save.finances, career_save.sponsorships):
            with pytest.raises(fmsave.ReaderCheckError, match="^finances failed checks: "):
                read_table()
            for cache_key in (FINANCE_TABLES_CACHE_KEY, SPONSORSHIPS_TABLE_CACHE_KEY):
                # Remembered as failed, and so never handed out as a table.
                assert career_save._context.cached_value(cache_key) is None


def test_the_sponsorship_check_names_its_own_reader(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        career_save.sponsorships()
        finance_check = career_save._reader_check(FINANCES_READER)
        sponsorship_check = career_save._reader_check(SPONSORSHIPS_READER)
    assert finance_check is not None
    assert sponsorship_check is not None
    assert finance_check.record_count == 6
    assert sponsorship_check.record_count == 3
    assert dict(sponsorship_check.anomalies) == {
        "sponsor_lists_rejected": 0,
        "clubs_without_sponsors": 0,
        "clubs_with_empty_sponsor_lists": 0,
        "clubs_without_sponsor_lists": 0,
    }
    assert dict(finance_check.anomalies) == {
        "clubs_with_series": 2,
        "balance_breaks": 0,
        "opening_balance_steps": 0,
    }


def test_athletic_keeps_its_first_sponsor_run_only(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        sponsors = [
            sponsor for sponsor in career_save.sponsorships() if sponsor.club_uid == ATHLETIC_UID
        ]
    assert len(sponsors) == 1
    assert sponsors[0].annual_value == 250_000


def test_a_club_without_finance_bytes_yields_no_rows_and_is_not_an_error() -> None:
    game_db = one_club_game_db(b"")
    club_index = read_club_index(
        game_db, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME
    )
    months, sponsors, stats = read_club_finances(
        game_db, club_index, own_spans(game_db, club_index), CLOCK, LAYOUTS, False
    )
    assert months == ()
    assert sponsors == ()
    assert stats.clubs_with_series == 0
    assert stats.managed_club_exists is False
    # Those counts would not fail a check on a full-size save either: a save whose clubs keep
    # no series is a save with nothing to judge.
    assert failed_gate_names(stats) == []


def test_an_empty_primary_sponsor_list_cannot_be_replaced_by_a_later_run() -> None:
    later_row = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    prefix = chain_gap_bytes()
    record = prefix + sponsor_chain_bytes(()) + bytes(30) + sponsor_chain_bytes((later_row,))
    assert locate_sponsor_chain(record, 0, len(record), LAYOUTS.sponsors) == (140, 0)


def test_an_invalid_positive_primary_list_cannot_fall_back_to_later_rows() -> None:
    sound = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    bad = sponsor_row_bytes(**{**SPONSOR_A, "annual": 4_000_000})  # pyright: ignore[reportArgumentType]
    record = sponsor_run_record((bad,)) + sponsor_chain_bytes((sound,))
    assert locate_sponsor_chain(record, 0, len(record), LAYOUTS.sponsors) is None


def test_counted_prefix_entries_determine_the_primary_sponsor_position() -> None:
    # Fictional unknown entry data: a signed word, three bytes, a byte, seven reserved
    # zeros, and another word. The locator must count entries without guessing meanings.
    entry = struct.pack("<i", 125_000) + bytes((9, 234, 7, 85)) + bytes(7) + struct.pack("<I", 812)
    row = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    for count in (0, 1, 3, 7):
        prefix = chain_gap_bytes(prefix_entries=(entry,) * count)
        record = prefix + sponsor_chain_bytes((row,))
        assert locate_sponsor_chain(record, 0, len(record), LAYOUTS.sponsors) == (
            140 + 19 * count,
            1,
        )


@pytest.mark.parametrize(
    "offset", (0, 2, 25, 28, 29, 32, 83, 87, 92, 93, 102, 105, 106, 109, 110, 113, 115, 118)
)
def test_a_corrupt_sponsor_prefix_is_not_an_empty_list(offset: int) -> None:
    record = bytearray(chain_gap_bytes() + sponsor_chain_bytes(()))
    # Date day/year values become invalid; reserved marker bytes no longer match.
    record[offset] ^= 0xFF
    assert locate_sponsor_chain(bytes(record), 0, len(record), LAYOUTS.sponsors) is None


def test_corrupt_entry_reserved_bytes_and_inflated_prefix_counts_are_rejected() -> None:
    entry = struct.pack("<i", 125_000) + bytes((9, 234, 7, 85)) + bytes(7) + struct.pack("<I", 812)
    sound = bytearray(chain_gap_bytes(prefix_entries=(entry,)) + sponsor_chain_bytes(()))
    for offset in (71, 80, 86):
        broken = bytearray(sound)
        broken[offset] = 255
        assert locate_sponsor_chain(bytes(broken), 0, len(broken), LAYOUTS.sponsors) is None


@pytest.mark.parametrize("record_end", (0, 3, 25, 29, 71, 72, 93, 106, 139))
def test_a_truncated_sponsor_prefix_is_not_an_empty_list(record_end: int) -> None:
    record = chain_gap_bytes() + sponsor_chain_bytes(())
    assert locate_sponsor_chain(record, 0, record_end, LAYOUTS.sponsors) is None
    assert locate_sponsor_chain(record[:record_end], 0, record_end, LAYOUTS.sponsors) is None


def test_a_positive_sponsor_count_cannot_cross_its_club_record_end() -> None:
    row = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    record = sponsor_run_record((row,))
    assert locate_sponsor_chain(record, 0, 164, LAYOUTS.sponsors) is None
    assert locate_sponsor_chain(record, 0, len(record) + 1, LAYOUTS.sponsors) is None


def test_valid_prefix_dates_are_allowed_alongside_null_dates() -> None:
    record = bytearray(chain_gap_bytes() + sponsor_chain_bytes(()))
    for offset in (25, 29, 102, 106, 110):
        record[offset : offset + 4] = struct.pack("<HH", 23, 2026)
    assert locate_sponsor_chain(bytes(record), 0, len(record), LAYOUTS.sponsors) == (140, 0)


def test_a_later_sponsor_run_without_a_prefix_is_not_a_primary_list() -> None:
    row = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    record = bytes(140) + sponsor_chain_bytes((row,))
    assert locate_sponsor_chain(record, 0, len(record), LAYOUTS.sponsors) is None


def test_confirmed_empty_lists_count_as_coverage_but_missing_lists_do_not() -> None:
    sound = dataclasses.replace(
        passing_finance_stats(),
        clubs_with_sponsors=0,
        sponsor_rows=0,
        clubs_with_empty_sponsor_lists=CLUBS_WITH_A_SERIES,
    )
    assert failed_gate_names(sound) == []
    floor = dataclasses.replace(
        sound, clubs_with_empty_sponsor_lists=clubs_at_share(SPONSOR_SHARE_FLOOR)
    )
    assert failed_gate_names(floor) == []
    missing = dataclasses.replace(
        floor, clubs_with_empty_sponsor_lists=floor.clubs_with_empty_sponsor_lists - 1
    )
    assert failed_gate_names(missing) == ["finance_clubs_with_sponsors"]
    undecoded = dataclasses.replace(sound, clubs_with_empty_sponsor_lists=0)
    assert failed_gate_names(undecoded) == ["finance_clubs_with_sponsors", "sponsor_clubs_minimum"]


@pytest.mark.parametrize("empty", (True, False), ids=("explicitly-empty", "invalid-positive"))
def test_empty_and_invalid_primary_lists_have_distinct_coverage_and_anomalies(empty: bool) -> None:
    from fmsave._checks import check_sponsorships

    sound = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    bad = sponsor_row_bytes(**{**SPONSOR_A, "annual": 4_000_000})  # pyright: ignore[reportArgumentType]
    game_db = one_club_game_db(
        club_finance_bytes(
            rows=career_finance_rows(),
            sponsors=() if empty else (bad,),
            dead_sponsors=(sound,),
        )
    )
    index = read_club_index(game_db, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME)
    _months, sponsors, stats = read_club_finances(
        game_db, index, own_spans(game_db, index), CLOCK, LAYOUTS, True
    )
    assert sponsors == ()
    assert stats.clubs_with_sponsors == 0
    assert stats.clubs_with_empty_sponsor_lists == int(empty)
    report = check_sponsorships(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    assert dict(report.anomalies) == {
        "sponsor_lists_rejected": int(not empty),
        "clubs_without_sponsors": 1,
        "clubs_with_empty_sponsor_lists": int(empty),
        "clubs_without_sponsor_lists": int(not empty),
        **({} if empty else {"sponsor_lists_rejected_annual_exceeds_total": 1}),
    }
    assert all(g.passed for g in report.gates) is empty


@pytest.mark.parametrize(
    ("defect", "reason"),
    (
        ("truncated", "truncated_run"),
        ("tag", "row_tag"),
        ("flag", "row_flag"),
        ("date", "row_date"),
        ("duration", "row_duration"),
        ("total", "total_above_maximum"),
    ),
)
def test_sponsor_rejection_reports_the_blocking_check(defect: str, reason: str) -> None:
    from fmsave._checks import check_sponsorships

    sound = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    if defect == "truncated":
        rows = (sound,) + (b"",) * 254
    elif defect == "tag":
        rows = (bytes((255,)) + sound[1:],)
    else:
        changes = {
            "flag": {"flag10": 2},
            "date": {"start": bytes(4)},
            "duration": {"end": SPONSOR_A["start"]},
            "total": {"total": LAYOUTS.sponsors.value_maximum + 1},
        }
        rows = (
            sponsor_row_bytes(**{**SPONSOR_A, **changes[defect]}),  # pyright: ignore[reportArgumentType]
        )
    data = one_club_game_db(club_finance_bytes(rows=career_finance_rows(), sponsors=rows))
    index = read_club_index(data, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME)
    _, sponsors, stats = read_club_finances(
        data, index, own_spans(data, index), CLOCK, LAYOUTS, True
    )
    report = check_sponsorships(stats, BOUNDS, FULL_SIZE_GAME_DB_BYTES)
    assert sponsors == ()
    assert dict(report.anomalies) == {
        "sponsor_lists_rejected": 1,
        "clubs_without_sponsors": 1,
        "clubs_with_empty_sponsor_lists": 0,
        "clubs_without_sponsor_lists": 1,
        f"sponsor_lists_rejected_{reason}": 1,
    }


def test_an_owned_list_decodes_a_historical_ended_sponsorship() -> None:
    old_row = sponsor_row_bytes(
        **{
            **SPONSOR_A,
            "start": struct.pack("<HH", 182, 1985),
            "end": struct.pack("<HH", 181, 2021),
            "total": 0,
            "annual": 0,
        }  # pyright: ignore[reportArgumentType]
    )
    modern_row = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    game_db = one_club_game_db(
        club_finance_bytes(rows=career_finance_rows(), sponsors=(modern_row, old_row, modern_row))
    )
    index = read_club_index(game_db, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME)
    _months, sponsors, stats = read_club_finances(
        game_db, index, own_spans(game_db, index), CLOCK, LAYOUTS, True
    )
    assert len(sponsors) == 3
    assert sponsors[1].start == date(1985, 7, 1)
    assert sponsors[1].end == date(2021, 6, 30)
    assert sponsors[1].total_value == sponsors[1].annual_value == 0
    assert stats.clubs_with_sponsors == 1
    assert stats.clubs_with_empty_sponsor_lists == 0


@pytest.mark.parametrize(
    "packed",
    (
        struct.pack("<HH", 1, 0),
        struct.pack("<HH", 1, 1900),
        struct.pack("<HH", 1, 2201),
        struct.pack("<HH", 0, 1985),
        struct.pack("<HH", 366, 1985),
        struct.pack("<HH", 367, 1984),
    ),
)
def test_historical_sponsor_dates_still_reject_null_and_malformed_values(packed: bytes) -> None:
    row = sponsor_row_bytes(**{**SPONSOR_A, "start": packed})  # pyright: ignore[reportArgumentType]
    record = sponsor_run_record((row,))
    assert locate_sponsor_chain(record, 0, len(record), LAYOUTS.sponsors) is None


@pytest.mark.parametrize(
    "build,start,end,expected_count",
    (
        ("27.0.0+2486695", (183, 2032), (182, 2032), 3),
        ("27.0.0+2486695", (183, 2032), (183, 2032), 3),
        ("27.0.0+2486695", (183, 2032), (184, 2032), 3),
        ("27.0.0+2486695", (183, 2032), (181, 2032), 2),
        ("27.0.0+2486695", (1, 2032), (365, 2031), 3),
        (BUILD_STRING, (183, 2032), (182, 2032), 0),
        (BUILD_STRING, (183, 2032), (183, 2032), 0),
        (BUILD_STRING, (183, 2032), (184, 2032), 3),
    ),
)
def test_sponsor_date_boundary_determines_which_rows_are_returned(
    build: str, start: tuple[int, int], end: tuple[int, int], expected_count: int
) -> None:
    from tests.fixtures.container import packed_date

    sound = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    boundary = sponsor_row_bytes(
        **{**SPONSOR_A, "start": packed_date(*start), "end": packed_date(*end)}
    )  # pyright: ignore[reportArgumentType]
    data = one_club_game_db(
        club_finance_bytes(rows=career_finance_rows(), sponsors=(sound, boundary, sound))
    )
    index = read_club_index(data, find_club_layouts(GAME_DB_SCHEMA, build), FILE_NAME)
    _, sponsors, stats = read_club_finances(
        data, index, own_spans(data, index), CLOCK, find_finance_layouts(4000, build), True
    )
    assert len(sponsors) == expected_count
    assert stats.sponsor_lists_rejected == int(expected_count != 3)
    if expected_count == 3:
        from datetime import timedelta

        assert sponsors[1].start == date(start[1], 1, 1) + timedelta(days=start[0] - 1)
        assert sponsors[1].end == date(end[1], 1, 1) + timedelta(days=end[0] - 1)


@pytest.mark.parametrize(
    ("clock", "start_day", "total", "annual", "rejection"),
    (
        (CLOCK, 2, 3_000_017, 1_000_000, None),
        (CLOCK, 2, 1_099, 366, None),
        (CLOCK, 2, 1_100, 366, "reversed_dates_amount_mismatch"),
        (date(2023, 7, 1), 2, 3_000_017, 1_000_000, "reversed_dates_not_historical"),
        (CLOCK, 2, 2_000_000, 1_000_000, "reversed_dates_amount_mismatch"),
        (CLOCK, 3, 3_000_017, 1_000_000, "reversed_dates_non_anniversary"),
        (CLOCK, 2, 3_000_017, 0, "reversed_dates_no_annual_amount"),
    ),
)
def test_fm27_checks_historical_sponsor_dates_before_reordering(
    clock: date, start_day: int, total: int, annual: int, rejection: str | None
) -> None:
    from tests.fixtures.container import packed_date

    reversed_row = sponsor_row_bytes(
        **{
            **SPONSOR_A,
            "start": packed_date(start_day, 2024),
            "end": packed_date(1, 2021),
            "total": total,
            "annual": annual,
        }
    )  # pyright: ignore[reportArgumentType]
    data = one_club_game_db(
        club_finance_bytes(
            rows=career_finance_rows(),
            sponsors=(reversed_row,),
            finance_extension=b"\x02" + packed_date(1, 1900),
        )
    )
    index = read_club_index(data, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME)
    _, sponsors, stats = read_club_finances(
        data,
        index,
        own_spans(data, index),
        clock,
        find_finance_layouts(4000, "27.1.0+2505117"),
        True,
    )
    inferred = rejection == "reversed_dates_non_anniversary"
    recovered = rejection is None or inferred
    assert stats.sponsor_lists_rejected == int(not recovered)
    assert stats.sponsor_lists_with_inferred_dates == int(inferred)
    assert stats.clubs_with_sponsors == int(recovered)
    assert len(sponsors) == int(recovered)
    if recovered:
        sponsor = sponsors[0]
        assert sponsor.start == date(2021, 1, 1)
        assert sponsor.end == date(2024, 1, start_day)
        assert record_to_dict(sponsor, json_ready=True)["dates_reordered"] is True
    else:
        assert dict(stats.sponsor_rejection_reasons) == {
            "unrecovered_reversed_dates": 1,
            rejection: 1,
        }


@pytest.mark.parametrize("game_db_bytes", (FRAGMENT_GAME_DB_BYTES, FULL_SIZE_GAME_DB_BYTES))
def test_one_rejected_owned_sponsor_list_fails_even_when_coverage_passes(
    game_db_bytes: int,
) -> None:
    bad = sponsor_row_bytes(**{**SPONSOR_A, "annual": 4_000_000})  # pyright: ignore[reportArgumentType]
    data = one_club_game_db(club_finance_bytes(rows=career_finance_rows(), sponsors=(bad,)))
    index = read_club_index(data, find_club_layouts(GAME_DB_SCHEMA, BUILD_STRING), FILE_NAME)
    _, sponsors, rejected = read_club_finances(
        data,
        index,
        own_spans(data, index),
        CLOCK,
        find_finance_layouts(4000, "27.0.0+2486695"),
        True,
    )
    assert sponsors == ()
    assert getattr(rejected, "sponsor_lists_rejected", None) == 1
    healthy = dataclasses.replace(
        passing_finance_stats(),
        sponsor_lists_rejected=rejected.sponsor_lists_rejected,
        sponsor_lists_strict=rejected.sponsor_lists_strict,
    )
    gates = evaluate_sponsorships(healthy, BOUNDS, game_db_bytes)
    assert [g.name for g in gates if g.applied and not g.passed] == ["sponsor_lists_rejected"]


def test_fm27_complete_sponsor_recovery_passes_strict_validation(tmp_path: Path) -> None:
    from tests.fixtures.container import SectionFrame, packed_date, section_body
    from tests.test_fm27_experimental import fm27_fragment

    good = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    recovered = sponsor_row_bytes(
        **{**SPONSOR_A, "start": packed_date(2, 2024), "end": packed_date(1, 2021)}
    )  # pyright: ignore[reportArgumentType]
    data = one_club_game_db(
        club_finance_bytes(
            rows=career_finance_rows(),
            sponsors=(good, recovered),
            finance_extension=b"\x02" + packed_date(1, 1900),
        )
    )
    path = fm27_fragment(
        tmp_path,
        build="27.1.0+2505117",
        game_db=data,
        extra_sections=(SectionFrame("humans", section_body(".dat", 24, bytes(40))),),
    )

    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        sponsors = save.sponsorships()
        assert [sponsor.dates_reordered for sponsor in sponsors] == [False, True]
        assert (sponsors[1].start, sponsors[1].end) == (date(2021, 1, 1), date(2024, 1, 2))
        report = next(r for r in fmsave.validate_save(save).readers if r.reader == "sponsorships")
        assert report.status == "ok"
        assert report.record_count == 2
        assert report.anomalies["sponsor_lists_rejected"] == 0
        assert not any(key.startswith("sponsor_lists_rejected_") for key in report.anomalies)


@pytest.fixture(
    params=[
        ("27.1.0+3000001", "amount"),
        ("27.1.0+2505117", "amount"),
        ("27.1.0+2505117", "dates"),
        ("27.1.0+2505117", "both"),
    ]
)
def fm27_rejected_sponsors_path(
    tmp_path: Path, request: pytest.FixtureRequest
) -> tuple[Path, bool]:
    from tests.fixtures.container import SectionFrame, packed_date, section_body
    from tests.test_fm27_experimental import fm27_fragment

    build, defect = request.param
    extension = b"\x02" + packed_date(1, 1900) if build == "27.1.0+2505117" else b""
    reversed_row = sponsor_row_bytes(
        **{**SPONSOR_A, "start": packed_date(1, 2026), "end": packed_date(1, 2024)}
    )  # pyright: ignore[reportArgumentType]
    invalid_amount = sponsor_row_bytes(**{**SPONSOR_A, "annual": 4_000_000})  # pyright: ignore[reportArgumentType]
    invalid_rows = {
        "amount": (invalid_amount,),
        "dates": (reversed_row,),
        "both": (reversed_row, invalid_amount),
    }[defect]
    good = sponsor_row_bytes(**SPONSOR_A)  # pyright: ignore[reportArgumentType]
    different_good = sponsor_row_bytes(**{**SPONSOR_A, "total": 4_500_000})  # pyright: ignore[reportArgumentType]
    club_rows = (
        ("Northbridge FC", (good, *invalid_rows, different_good)),
        ("Southport FC", (good,)),
    )
    clubs = [
        club_record_bytes(
            club_index=club_index,
            uid=EXAMPLE_CLUB_UID + club_index,
            nation_id=3,
            fa_nation_id=3,
            city_id=77,
            name=name,
            short_name=name,
            team_ids=(70000 + club_index,),
            trailing_bytes=club_finance_bytes(
                rows=career_finance_rows(), sponsors=rows, finance_extension=extension
            ),
        )
        for club_index, (name, rows) in enumerate(club_rows, start=1)
    ]
    data = game_db_body(clubs, [], gap_bytes=256)
    path = fm27_fragment(
        tmp_path,
        build=build,
        game_db=data,
        extra_sections=(SectionFrame("humans", section_body(".dat", 24, bytes(40))),),
    )
    return path, defect == "dates"


@pytest.mark.parametrize("first_reader", ("finances", "sponsorships"))
def test_rejected_owned_sponsors_do_not_stop_fm27_finances(
    fm27_rejected_sponsors_path: tuple[Path, bool], first_reader: str
) -> None:
    path, inferred_dates = fm27_rejected_sponsors_path
    gate = "sponsor_lists_with_inferred_dates" if inferred_dates else "sponsor_lists_rejected"
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with (
        save,
        patch.object(
            save_module, "read_club_finances", wraps=save_module.read_club_finances
        ) as decode,
    ):
        if first_reader == "sponsorships":
            with pytest.raises(fmsave.ReaderCheckError, match=gate):
                save.sponsorships()

        months = save.finances()
        assert [month.balance for month in months] == [
            values["balance"] for values in FINANCE_MONTH_VALUES
        ] * 2
        with pytest.raises(fmsave.ReaderCheckError, match=gate):
            save.sponsorships()
        assert save.finances() is months

        reports = {reader.reader: reader for reader in fmsave.validate_save(save).readers}
        assert reports["finances"].status == "ok"
        assert reports["finances"].record_count == 6
        assert reports["sponsorships"].status == "failed"
        assert reports["sponsorships"].anomalies[gate] == 1

        decode.assert_called_once()


def test_fm27_default_returns_available_sponsorships_with_a_warning(
    fm27_rejected_sponsors_path: tuple[Path, bool],
) -> None:
    path, inferred_dates = fm27_rejected_sponsors_path
    gate = "sponsor_lists_with_inferred_dates" if inferred_dates else "sponsor_lists_rejected"
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        with pytest.warns(fmsave.ReaderCheckWarning, match=gate):
            sponsors = save.sponsorships()
        expected = (
            [
                ("Northbridge FC", SPONSOR_A["total"]),
                ("Northbridge FC", SPONSOR_A["total"]),
                ("Northbridge FC", 4_500_000),
            ]
            if inferred_dates
            else []
        )
        assert [(sponsor.club_name, sponsor.total_value) for sponsor in sponsors] == [
            *expected,
            ("Southport FC", SPONSOR_A["total"]),
        ]
        assert all(
            sponsor.start is not None and sponsor.end is not None and sponsor.start <= sponsor.end
            for sponsor in sponsors
        )
        assert len(save.finances()) == 6
        reports = {reader.reader: reader for reader in fmsave.validate_save(save).readers}
        assert reports["finances"].status == "ok"
        assert reports["sponsorships"].status == "failed"
        assert reports["sponsorships"].anomalies[gate] == 1
        if not inferred_dates:
            assert (
                reports["sponsorships"].anomalies["sponsor_lists_rejected_annual_exceeds_total"]
                == 1
            )


def test_fm27_finance_failure_preserves_sponsorship_diagnostics(
    fm27_rejected_sponsors_path: tuple[Path, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    from fmsave import _checks

    path, inferred_dates = fm27_rejected_sponsors_path
    gate = "sponsor_lists_with_inferred_dates" if inferred_dates else "sponsor_lists_rejected"
    monkeypatch.setattr(_checks, "evaluate_finances", failing_evaluate_finances)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        reports = {reader.reader: reader for reader in fmsave.validate_save(save).readers}
        assert reports["finances"].status == "failed"
        assert reports["sponsorships"].status == "failed"
        assert reports["sponsorships"].record_count == (4 if inferred_dates else 1)
        assert reports["sponsorships"].anomalies[gate] == 1


FM27_BUILD = "27.0.0+2486695"
NAMED_SPONSOR_KINDS = (
    (1, "MAIN_KIT"),
    (3, "STADIUM"),
    (4, "GENERAL"),
    (6, "OTHER_INCOME"),
    (8, "AWAY_KIT"),
    (9, "ADDITIONAL_KIT_SPONSOR"),
    (11, "BACK_OF_SHIRT"),
    (12, "SHORTS"),
    (13, "TRAINING_KIT"),
    (19, "SHIRT_SLEEVE"),
    (22, "KIT_MANUFACTURER"),
    (23, "STADIUM"),
)
UNNAMED_KIND = 16


def sponsors_of_kinds(kinds: Sequence[int], build: str) -> tuple[Sponsorship, ...]:
    rows = tuple(
        sponsor_row_bytes(**{**SPONSOR_A, "sponsor_type": kind})  # pyright: ignore[reportArgumentType]
        for kind in kinds
    )
    extension = b"\x02\x01\x00\x6c\x07" if build == "27.1.1+2511875" else b""
    data = one_club_game_db(
        club_finance_bytes(rows=career_finance_rows(), sponsors=rows, finance_extension=extension)
    )
    index = read_club_index(data, find_club_layouts(GAME_DB_SCHEMA, build), FILE_NAME)
    _, sponsors, _stats = read_club_finances(
        data, index, own_spans(data, index), CLOCK, find_finance_layouts(4000, build), True
    )
    return sponsors


@pytest.mark.parametrize("build", ("26.1.0+2245540", BUILD_STRING, FM27_BUILD, "27.1.1+2511875"))
def test_sponsor_kinds_keep_the_same_labels_across_builds(build: str) -> None:
    kinds = [code for code, _label in NAMED_SPONSOR_KINDS] + [UNNAMED_KIND]
    sponsors = sponsors_of_kinds(kinds, build)
    assert [(sponsor.kind.raw, sponsor.kind.label.name) for sponsor in sponsors] == [
        *NAMED_SPONSOR_KINDS,
        (UNNAMED_KIND, "UNKNOWN"),
    ]
    other_income = next(sponsor for sponsor in sponsors if sponsor.kind.raw == 6)
    exported = record_to_dict(other_income, json_ready=True)
    assert (exported["kind"], exported["kind_code"]) == ("other_income", 6)
    assert (exported["annual_value"], exported["total_value"]) == (1_000_000, 3_000_000)


@pytest.mark.parametrize(
    ("kind_names", "message"),
    (
        (((1, "MAIN_KIT"), (1, "GENERAL")), "named twice"),
        (((1, "NOT_A_KIND"),), "not a SponsorType member"),
    ),
)
def test_sponsor_kind_names_must_be_distinct_members(
    kind_names: tuple[tuple[int, str], ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _sponsor_kind_labels(kind_names)


@pytest.mark.parametrize("build", (BUILD_STRING, FM27_BUILD))
def test_sponsor_row_decoding_is_built_once_per_layout(build: str) -> None:
    sponsors = find_finance_layouts(4000, build).sponsors
    assert _sponsor_row_struct(sponsors) is _sponsor_row_struct(sponsors)
    assert _sponsor_kind_labels(sponsors.kind_names) is _sponsor_kind_labels(sponsors.kind_names)
