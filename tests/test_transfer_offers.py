"""Fictional transfer sections exercise offer framing independently of a real save."""

from __future__ import annotations

from csv import DictReader
from datetime import date
from io import StringIO
from json import loads
from pathlib import Path
from pickle import dumps as pickle_dumps
from pickle import loads as pickle_loads
from struct import pack, pack_into

import pytest

import fmsave
from fmsave import ReaderCheckError, cli
from tests.fixtures.career import player_bytes
from tests.fixtures.container import SectionFrame, section_body
from tests.fixtures.game_db import name_pools_bytes
from tests.test_fm27_club_table import club_body
from tests.test_fm27_experimental import BUILD, fm27_fragment
from tests.test_fm27_persons import shifted_block


def _bid(
    ordinal: int,
    *,
    status: int = 0,
    selector: int = 731,
    buyer: int = 41,
    seller: int = 62,
    fee: int = 172_350,
    plain_terms: bool = False,
    league_appearance_fee: tuple[int, int] | None = None,
) -> bytes:
    row = bytearray(166 if plain_terms or league_appearance_fee is not None else 147)
    row[:3] = b"\x02\x14\x00"
    pack_into("<I", row, 3, selector)
    pack_into("<I", row, 8, buyer)
    pack_into("<I", row, 13, buyer)
    pack_into("<I", row, 17, fee)
    pack_into("<I", row, 21, ordinal)
    row[29] = status
    pack_into("<I", row, 69, seller)
    pack_into("<HH", row, 60, 245, 2032)
    pack_into("<HH", row, 75, 190, 2032)
    if plain_terms or league_appearance_fee is not None:
        row[126:128] = b"\x01\x02"
    if league_appearance_fee is not None:
        fee_amount, appearances = league_appearance_fee
        row[129] = 1
        row[130:130] = pack("<BIB", 2, fee_amount, appearances)
    return bytes(row)


def _with_pre_terms_items(row: bytes, *items: bytes) -> bytes:
    return row[:117] + bytes([len(items)]) + b"".join(items) + row[118:]


def _section(
    *primary: bytes,
    linked: tuple[bytes, ...] = (),
    scheduled: tuple[bytes, ...] = (),
    schema: int = 36,
) -> bytes:
    payload = (
        b"\x00"
        + pack("<I", len(primary))
        + b"".join(primary)
        + pack("<I", len(linked))
        + b"".join(linked)
        + pack("<I", len(scheduled))
        + b"".join(scheduled)
    )
    return section_body(".dat", schema, payload)


def test_current_bid_is_scoped_to_primary_records() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    section = _section(
        _bid(0, status=3),
        _bid(1, plain_terms=True, selector=901, buyer=51, seller=42, fee=382_750),
        linked=(b"\x00", _bid(0, fee=110_000), b"\x00"),
        scheduled=(pack("<BHHII", 1, 45, 2042, 1, 901),),
    )
    (bids, _) = read_active_transfer_bids(section, "fiction.fm")
    (bid,) = bids
    assert (bid.id, bid.person_selector, bid.buyer_team_id, bid.seller_team_id, bid.fee) == (
        1,
        901,
        51,
        42,
        382_750,
    )


def test_bad_primary_ordinal_cannot_be_replaced_by_linked_terms() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    section = _section(_bid(0, status=3), _bid(4), linked=(_bid(1),))
    with pytest.raises(ReaderCheckError, match="transfer"):
        read_active_transfer_bids(section, "fiction.fm")


def test_truncated_primary_record_is_a_layout_failure() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    section = _section(_bid(0)[:126])
    with pytest.raises(ReaderCheckError, match="transfer"):
        read_active_transfer_bids(section, "fiction.fm")


def test_truncated_pre_terms_items_are_a_layout_failure() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    row = bytearray(_bid(0))
    row[117] = 7
    with pytest.raises(ReaderCheckError, match="transfer terms list is truncated"):
        read_active_transfer_bids(_section(bytes(row)), "fiction.fm")


def test_pre_terms_items_without_optional_terms_preserve_following_lists() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    section = _section(
        _with_pre_terms_items(_bid(0), bytes(20)),
        _bid(1, selector=452),
        linked=(_with_pre_terms_items(_bid(1, selector=452), bytes(range(20)), bytes(20)),),
        scheduled=(pack("<BHHII", 1, 45, 2042, 1, 452),),
    )
    bids, _ = read_active_transfer_bids(section, "fiction.fm")
    assert [(bid.id, bid.person_selector) for bid in bids] == [(0, 731), (1, 452)]
    first = bids[0]
    assert (
        first.installment_fees == first.appearance_fees == first.international_appearance_fees == ()
    )
    assert first.next_sale_profit_percent is None


def test_empty_primary_list_is_valid() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    assert read_active_transfer_bids(_section(), "fiction.fm") == ((), ())


def test_sparse_primary_slots_preserve_offer_ids() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    section = _section(_bid(0, status=3), b"\x00", b"\x00", _bid(3, selector=452))
    (bids, _) = read_active_transfer_bids(section, "fiction.fm")
    (bid,) = bids
    assert (bid.id, bid.person_selector) == (3, 452)


def test_terms_with_two_dates_do_not_swallow_the_next_offer() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    old = bytearray(_bid(0, status=3, plain_terms=True))
    old[133] = 1
    old[134:134] = pack("<BIBHHHH", 2, 125_000, 255, 200, 2042, 200, 2043)
    section = _section(bytes(old), _bid(1, selector=93))
    (bids, _) = read_active_transfer_bids(section, "fiction.fm")
    (bid,) = bids
    assert (bid.id, bid.person_selector) == (1, 93)


def test_bid_reads_installments_and_both_appearance_fee_types() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    row = bytearray(_bid(0, plain_terms=True))
    row[128:131] = (
        pack("<BBIBB", 1, 2, 170_350, 18, 6)
        + pack("<BBIB", 1, 2, 210_000, 13)
        + pack("<BBIB", 1, 2, 85_960, 17)
    )
    row[-22] = 25
    bids, _ = read_active_transfer_bids(_section(bytes(row), _bid(1)), "fiction.fm")
    bid, plain = bids
    assert [(fee.fee, fee.count, fee.interval_months) for fee in bid.installment_fees] == [
        (170_350, 3, 6)
    ]
    assert [(fee.fee, fee.appearances) for fee in bid.appearance_fees] == [(210_000, 13)]
    assert [(fee.fee, fee.appearances) for fee in bid.international_appearance_fees] == [
        (85_960, 17)
    ]
    assert bid.next_sale_profit_percent == 25
    assert (
        plain.installment_fees == plain.appearance_fees == plain.international_appearance_fees == ()
    )
    assert plain.next_sale_profit_percent is None


def test_active_offer_statuses_exclude_rejected_and_unknown_outcomes() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    bids, _ = read_active_transfer_bids(
        _section(_bid(0), _bid(1, status=2), _bid(2, status=5), _bid(3, status=15)),
        "fiction.fm",
    )
    assert [(bid.id, bid.status) for bid in bids] == [
        (0, fmsave.TransferOfferStatus.SUBMITTED),
        (2, fmsave.TransferOfferStatus.CONTRACT),
    ]


def test_counted_term_extensions_preserve_the_following_offer() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    term = pack("<BIHH", 1, 86_515, 190, 2042)
    old = bytearray(_bid(0, status=3, plain_terms=True))
    old[135:139] = pack("<I", 2) + term * 2

    loan = bytearray(196)
    loan[:3] = b"\x03\x14\x00"
    pack_into("<I", loan, 21, 1)
    loan.extend(pack("<I", 1) + term)
    loan.extend(b"\x01\x02" + bytes(7))
    loan.extend(pack("<I", 1) + term + bytes(11))

    (bids, _) = read_active_transfer_bids(_section(bytes(old), bytes(loan), _bid(2)), "fiction.fm")
    (bid,) = bids
    assert (bid.id, bid.fee) == (2, 172_350)

    pack_into("<I", old, 135, 1_000)
    with pytest.raises(ReaderCheckError, match="extended transfer terms list is truncated"):
        read_active_transfer_bids(_section(bytes(old), bytes(loan), _bid(2)), "fiction.fm")


def test_additional_transfer_row_kinds_preserve_primary_and_linked_framing() -> None:
    from fmsave.readers.transfer_offers import read_active_transfer_bids

    row7 = bytearray(118)
    row7[:3] = b"\x07\x14\x00"
    row8 = bytearray(120)
    row8[:3] = b"\x08\x14\x00"
    pack_into("<I", row8, 21, 1)
    row9 = bytearray(117)
    row9[:3] = b"\x09\x14\x00"
    pack_into("<I", row9, 21, 2)
    for width in (7, 7, 17, 14, 7):
        row9.extend(b"\x01" + bytes(width))
    marker_at = len(row9)
    row9.append(0)
    for width in (17, 14):
        row9.extend(b"\x02" + bytes(2 * width))
    row9.extend(bytes(12))

    section = _section(bytes(row7), bytes(row8), bytes(row9), _bid(3), linked=(bytes(row9),))
    (bids, _) = read_active_transfer_bids(section, "fiction.fm")
    (bid,) = bids
    assert (bid.id, bid.fee) == (3, 172_350)

    row9[marker_at] = 1
    with pytest.raises(ReaderCheckError, match="transfer row list marker is invalid"):
        read_active_transfer_bids(_section(bytes(row7), bytes(row8), bytes(row9)), "fiction.fm")


def _loan_bid(
    ordinal: int,
    *,
    status: int = 0,
    selector: int = 101,
    borrower: int = 71003,
    lender: int = 71002,
    playing_monthly_fee: int = 24_630,
    unused_monthly_fee: int = 71_900,
    playing_wage_percent: int = 0,
    unused_wage_percent: int = 0,
) -> bytes:
    row = bytearray(205)
    row[:3] = b"\x03\x14\x00"
    pack_into("<I", row, 3, selector)
    pack_into("<I", row, 8, borrower)
    pack_into("<I", row, 13, 71001)
    pack_into("<I", row, 17, playing_monthly_fee)
    pack_into("<I", row, 21, ordinal)
    row[29] = status
    pack_into("<I", row, 69, lender)
    pack_into("<H", row, 162, playing_wage_percent)
    pack_into("<H", row, 168, unused_wage_percent)
    pack_into("<I", row, 174, unused_monthly_fee)
    return bytes(row)


def _career(
    tmp_path: Path,
    *,
    build: str = BUILD,
    loans: tuple[bytes, ...] = (),
    linked: tuple[bytes, ...] = (),
    transfer_schema: int = 36,
    with_pre_terms_items: bool = False,
) -> Path:
    clubs = bytearray(pack("<IB", 3, 0))
    for slot, uid in enumerate((6100, 6200, 6300)):
        body = club_body(finance=0, team_id=71001 + slot)
        if slot == 2:
            body = body.replace(b"Northbridge", b"Stonebridge")
        clubs.extend(body)
        clubs.extend(pack("<III", slot, uid, uid))
    player = player_bytes(
        pindex=100,
        uid=8000,
        team_id=71003,
        current_ability=120,
        potential_ability=150,
        transfer_value_raw=500_000,
        height_cm=180,
        trailing=shifted_block(relations=False, birth_year=2004),
    )
    staff_header = pack("<IIIB", 105, 8130, 8130, 1) + bytes(32)
    payload = (
        name_pools_bytes(("Alex",), ("Example",), ()) + clubs + bytes(256) + player + staff_header
    )
    contract_bid = bytearray(
        _bid(4, status=5, selector=101, buyer=71003, seller=71002, plain_terms=True)
    )
    contract_bid[128:131] = (
        pack("<BBIBB", 1, 2, 88_700, 30, 10) + b"\x00" + pack("<BBIB", 1, 2, 45_060, 15)
    )
    contract_bid[-22] = 30
    submitted_bid = _bid(
        0,
        selector=101,
        buyer=71002,
        seller=71003,
        fee=382_750,
        league_appearance_fee=(37_040, 11),
    )
    if with_pre_terms_items:
        submitted_bid = _with_pre_terms_items(submitted_bid, bytes(range(20)))
        contract_bid = _with_pre_terms_items(bytes(contract_bid), bytes(20), bytes(20))
    offers = _section(
        submitted_bid,
        _bid(1, selector=101, buyer=71001, seller=71003),
        _bid(2, selector=102, buyer=71002, seller=71003),
        _bid(3, selector=106, buyer=71002, seller=71003),
        bytes(contract_bid),
        *loans,
        linked=linked,
        schema=transfer_schema,
    )
    return fm27_fragment(
        tmp_path,
        build=build,
        game_db=bytes(payload),
        managed_club=("Northbridge", 6101),
        extra_sections=(
            SectionFrame("humans", section_body(".dat", 24, pack("<HI", 1, 0) + bytes(32))),
            SectionFrame("transfer_man", offers),
        ),
    )


@pytest.mark.parametrize(
    ("with_pre_terms_items", "transfer_schema"),
    [(False, 36), (True, 35), (True, 36)],
    ids=["empty-items", "with-items-schema-35", "with-items-schema-36"],
)
def test_save_joins_managed_player_offer_and_exports_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    with_pre_terms_items: bool,
    transfer_schema: int,
) -> None:
    path = _career(
        tmp_path, transfer_schema=transfer_schema, with_pre_terms_items=with_pre_terms_items
    )
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        assert save.info.game_date == date(2032, 7, 8)
        with pytest.warns(fmsave.ReaderCheckWarning, match="transfer_offer_people_unresolved=1"):
            offers = save.transfer_offers()
        offer, contract = offers
        assert (offer.player_uid, offer.player_name) == (8000, "Alex Example")
        assert (offer.buyer_club_uid, offer.seller_club_uid) == (6101, 6201)
        assert offer.fee == 382_750
        assert [(payment.fee, payment.appearances) for payment in offer.appearance_fees] == [
            (37_040, 11)
        ]
        assert offer.submitted_on == date(2032, 7, 8)
        assert offer.transfer_date == date(2032, 9, 1)
        assert (contract.buyer_club_uid, contract.seller_club_uid) == (6201, 6101)
        assert contract.status.label == fmsave.TransferOfferStatus.CONTRACT
        assert contract.status.raw == 5
        report = next(
            row for row in fmsave.validate_save(save).readers if row.reader == "transfer_offers"
        )
        assert report.status == "ok"
        (gate,) = report.gates
        assert gate.advisory and not gate.passed
        assert report.anomalies == {"unresolved_person_selectors": 1, "staff_bids_excluded": 1}
    assert (
        cli.main(["export", str(path), "transfer-offers", "--managed-club", "--format", "json"])
        == 0
    )
    rows = loads(capsys.readouterr().out)
    assert [
        (row["player_name"], row["fee"], row["status"], row["status_code"]) for row in rows
    ] == [("Alex Example", 382_750, "submitted", 0), ("Alex Example", 172_350, "contract", 5)]
    assert rows[1]["installment_fees"] == [{"fee": 88_700, "count": 3, "interval_months": 10}]
    assert rows[1]["international_appearance_fees"] == [{"fee": 45_060, "appearances": 15}]
    assert rows[1]["next_sale_profit_percent"] == 30


def test_loan_offer_table_pickled_by_v0_16_exports_the_missing_fee_as_none() -> None:
    # Pickle protocol 4 output from fmsave v0.16.0 for a fictional one-row table.
    data = (
        b"\x80\x04\x95\xd7\x00\x00\x00\x00\x00\x00\x00\x8c\x0cfmsave.table\x94\x8c\x05Table"
        b"\x94\x93\x94\x8c\x1dfmsave.models.transfer_offers\x94\x8c\tLoanOffer\x94\x93\x94)"
        b"\x81\x94]\x94(K\x04K[\x8c\x0cAlex Example\x94KGKQ\x8c\x0eNorthbridge FC\x94KHNN"
        b"\x8c\x14fmsave.models.common\x94\x8c\nCodedValue\x94\x93\x94)\x81\x94]\x94(h\x03"
        b"\x8c\x13TransferOfferStatus\x94\x93\x94K\x00\x85\x94R\x94K\x00ebM`\teb\x85\x94h"
        b"\x05\x86\x94R\x94."
    )
    table = pickle_loads(data)
    assert isinstance(table, fmsave.Table)
    assert table.record_type is fmsave.LoanOffer
    assert table.to_columns() == {
        "id": [4],
        "player_uid": [91],
        "player_name": ["Alex Example"],
        "borrower_team_id": [71],
        "borrower_club_uid": [81],
        "borrower_club_name": ["Northbridge FC"],
        "lender_team_id": [72],
        "lender_club_uid": [None],
        "lender_club_name": [None],
        "status": ["submitted"],
        "status_code": [0],
        "playing_monthly_fee": [2400],
        "unused_monthly_fee": [None],
        "playing_wage_percent": [None],
        "unused_wage_percent": [None],
    }


def test_loan_offer_table_pickled_by_v0_17_keeps_both_fees_and_lacks_wage_percentages() -> None:
    # Pickle protocol 4 output from fmsave v0.17 for a fictional one-row table.
    data = bytes.fromhex(
        "800495da000000000000008c0c666d736176652e7461626c65948c055461626c659493948c1d666d736176652e"
        "6d6f64656c732e7472616e736665725f6f6666657273948c094c6f616e4f666665729493942981945d94284b04"
        "4b5b8c0c416c6578204578616d706c65944b474b518c0e4e6f727468627269646765204643944b484e4e8c1466"
        "6d736176652e6d6f64656c732e636f6d6d6f6e948c0a436f64656456616c75659493942981945d942868038c13"
        "5472616e736665724f666665725374617475739493944b00859452944b0065624d60094d681065628594680586"
        "9452942e"
    )
    (offer,) = pickle_loads(data)
    assert (offer.playing_monthly_fee, offer.unused_monthly_fee) == (2400, 4200)
    assert offer.playing_wage_percent is offer.unused_wage_percent is None


def test_save_joins_and_exports_managed_submitted_loan_offers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import fmsave._save as save_module

    path = _career(
        tmp_path,
        build="27.1.1+2511875",
        loans=(
            _loan_bid(
                5, borrower=71002, lender=71003, playing_wage_percent=130, unused_wage_percent=70
            ),
            _loan_bid(6, status=2),
            _loan_bid(7, status=5),
            _loan_bid(8, borrower=71001, lender=71003),
            _loan_bid(
                9,
                borrower=94521,
                playing_monthly_fee=0,
                unused_monthly_fee=0,
                unused_wage_percent=0xFFFF,
            ),
            _loan_bid(10, selector=102),
            _loan_bid(11, borrower=0xFFFFFFFF),
            _loan_bid(12, borrower=71002, lender=0xFFFFFFFF),
        ),
        linked=(_loan_bid(6),),
    )
    actual_read = save_module.read_active_transfer_bids
    reads = 0

    def counted_read(data: bytes, file_name: str, *, read_loan_wage_percentages: bool):
        nonlocal reads
        reads += 1
        return actual_read(data, file_name, read_loan_wage_percentages=read_loan_wage_percentages)

    monkeypatch.setattr(save_module, "read_active_transfer_bids", counted_read)
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="transfer_offer_people_unresolved=1"):
            assert [row.id for row in save.transfer_offers()] == [0, 4]
        with pytest.warns(fmsave.ReaderCheckWarning, match="loan_offer_people_unresolved=1"):
            loans = save.loan_offers()
        incoming, outgoing = loans
        assert loans.record_type is fmsave.LoanOffer
        assert (incoming.id, incoming.player_uid, incoming.player_name) == (5, 8000, "Alex Example")
        assert (incoming.borrower_team_id, incoming.lender_team_id) == (71002, 71003)
        assert (incoming.borrower_club_uid, incoming.lender_club_uid) == (6101, 6201)
        assert incoming.status.label == fmsave.TransferOfferStatus.SUBMITTED
        assert incoming.status.raw == 0
        assert incoming.playing_monthly_fee == 24_630
        assert incoming.unused_monthly_fee == 71_900
        assert (incoming.playing_wage_percent, incoming.unused_wage_percent) == (130, 70)
        assert (outgoing.id, outgoing.borrower_team_id, outgoing.lender_club_uid) == (
            9,
            94521,
            6101,
        )
        assert outgoing.borrower_club_uid is outgoing.borrower_club_name is None
        assert outgoing.playing_monthly_fee == 0
        assert outgoing.unused_monthly_fee == 0
        assert (outgoing.playing_wage_percent, outgoing.unused_wage_percent) == (0, None)
        assert pickle_loads(pickle_dumps(loans)) == loans
        assert save.loan_offers() is loans
        validation = fmsave.validate_save(save)
        assert fmsave.field_status(fmsave.LoanOffer, "status") == "unconfirmed"
        report = next(row for row in validation.readers if row.reader == "loan_offers")
        assert (report.status, report.record_count) == ("ok", 2)
        assert report.anomalies == {"staff_bids_excluded": 0, "unresolved_person_selectors": 1}
        assert reads == 1

    assert cli.main(["export", str(path), "loan-offers", "--managed-club", "--format", "json"]) == 0
    prime, partial = loads(capsys.readouterr().out)
    assert prime == {
        "id": 5,
        "player_uid": 8000,
        "player_name": "Alex Example",
        "borrower_team_id": 71002,
        "borrower_club_uid": 6101,
        "borrower_club_name": "Northbridge FC",
        "lender_team_id": 71003,
        "lender_club_uid": 6201,
        "lender_club_name": "Stonebridge FC",
        "status": "submitted",
        "status_code": 0,
        "playing_monthly_fee": 24_630,
        "unused_monthly_fee": 71_900,
        "playing_wage_percent": 130,
        "unused_wage_percent": 70,
    }
    assert partial["borrower_club_name"] is None
    assert partial["playing_monthly_fee"] == 0
    assert partial["unused_monthly_fee"] == 0
    assert partial["playing_wage_percent"] == 0
    assert partial["unused_wage_percent"] is None
    assert cli.main(["export", str(path), "loan-offers", "--managed-club", "--format", "csv"]) == 0
    csv_rows = DictReader(StringIO(capsys.readouterr().out))
    assert csv_rows.fieldnames == list(prime)
    assert [
        (
            row["status"],
            row["playing_monthly_fee"],
            row["unused_monthly_fee"],
            row["playing_wage_percent"],
            row["unused_wage_percent"],
        )
        for row in csv_rows
    ] == [("submitted", "24630", "71900", "130", "70"), ("submitted", "0", "0", "0", "")]


@pytest.mark.parametrize(
    ("build", "transfer_schema", "status", "playing_fee", "unused_fee"),
    [
        ("27.1.1+2511875", 36, "verified", 24_630, 71_900),
        ("27.2.0+2531741", 36, "verified", 24_630, 71_900),
        ("27.2.1+2536568", 36, "verified", 24_630, 71_900),
        ("27.2.1+2536568", 35, "unconfirmed", None, None),
        ("27.1.1+2511875", 35, "unconfirmed", None, None),
        ("27.2.0+2531741", 35, "unconfirmed", None, None),
        ("27.0.0+2486695", 36, "unconfirmed", 24_630, 71_900),
    ],
    ids=[
        "verified-27.1.1",
        "verified-27.2.0",
        "verified-wages-27.2.1",
        "schema-35-on-27.2.1",
        "schema-35-on-27.1.1",
        "schema-35-on-27.2.0",
        "build-mismatch",
    ],
)
def test_loan_field_verification_requires_the_observed_build_and_schema(
    tmp_path: Path,
    build: str,
    transfer_schema: int,
    status: str,
    playing_fee: int | None,
    unused_fee: int | None,
) -> None:
    path = _career(
        tmp_path,
        build=build,
        loans=(_loan_bid(5, playing_wage_percent=30, unused_wage_percent=60),),
        transfer_schema=transfer_schema,
    )
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        (offer,) = save.loan_offers()
        assert offer.status.label == fmsave.TransferOfferStatus.SUBMITTED
        assert offer.playing_monthly_fee == playing_fee
        assert offer.unused_monthly_fee == unused_fee
        assert (offer.playing_wage_percent, offer.unused_wage_percent) == (
            (30, 60) if status == "verified" else (None, None)
        )
        validation = fmsave.validate_save(save)
        report = next(row for row in validation.readers if row.reader == "loan_offers")
        assert (report.status, report.record_count) == ("ok", 1)
        assert validation.field_statuses["LoanOffer.status"] == status
        fee_status = "unconfirmed" if build == "27.2.1+2536568" else status
        assert validation.field_statuses["LoanOffer.playing_monthly_fee"] == fee_status
        assert validation.field_statuses["LoanOffer.unused_monthly_fee"] == fee_status
        assert validation.field_statuses["LoanOffer.playing_wage_percent"] == status
        assert validation.field_statuses["LoanOffer.unused_wage_percent"] == status


def test_empty_loan_table_leaves_loan_fields_unconfirmed(tmp_path: Path) -> None:
    path = _career(tmp_path, build="27.1.1+2511875")
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        validation = fmsave.validate_save(save)
        report = next(row for row in validation.readers if row.reader == "loan_offers")
        assert (report.status, report.record_count) == ("ok", 0)
        assert validation.field_statuses["LoanOffer.status"] == "unconfirmed"
        assert validation.field_statuses["LoanOffer.playing_monthly_fee"] == "unconfirmed"
        assert validation.field_statuses["LoanOffer.unused_monthly_fee"] == "unconfirmed"
        assert validation.field_statuses["LoanOffer.playing_wage_percent"] == "unconfirmed"
        assert validation.field_statuses["LoanOffer.unused_wage_percent"] == "unconfirmed"


@pytest.mark.parametrize(
    ("available", "present_reader", "empty_reader"),
    [
        (_loan_bid(0), "loan_offers", "transfer_offers"),
        (_bid(0), "transfer_offers", "loan_offers"),
    ],
    ids=["loan-only", "permanent-only"],
)
def test_empty_offer_kind_does_not_need_the_club_table(
    tmp_path: Path, available: bytes, present_reader: str, empty_reader: str
) -> None:
    path = fm27_fragment(
        tmp_path,
        extra_sections=(
            SectionFrame("humans", section_body(".dat", 24, pack("<HI", 1, 0) + bytes(32))),
            SectionFrame("transfer_man", _section(available)),
        ),
    )
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        with pytest.raises(ReaderCheckError, match="club"):
            getattr(save, present_reader)()
        assert len(getattr(save, empty_reader)()) == 0
        readers = {row.reader: row.status for row in fmsave.validate_save(save).readers}
        assert (readers[present_reader], readers[empty_reader]) == ("failed", "ok")
