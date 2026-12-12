from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from struct import pack, pack_into

import pytest

import fmsave
from fmsave import cli
from tests.fixtures.career import (
    MANAGER_SELECTOR,
    NORTHBRIDGE_TEAM_A,
    NORTHBRIDGE_UID,
    PLAYER_A_PINDEX,
    PLAYER_A_UID,
    player_bytes,
)
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.fixtures.game_db import name_pools_bytes
from tests.test_fm27_club_table import club_body
from tests.test_fm27_experimental import fm27_fragment
from tests.test_fm27_persons import shifted_block

BUILD = "27.1.1+2511875"
CURRENT_BUILD = "27.2.0+2531741"
SUBMITTED = packed_date(190 | (9 << 9), 2032)
EXPIRES = packed_date(181, 2035)


def marker(*, club: int = 1, player: int = PLAYER_A_PINDEX + 1) -> bytes:
    row = bytearray(62)
    pack_into("<BII", row, 0, 3, player, club)
    row[9:16] = b"\x01\x01\x01\x00\x00\x00\x05"
    row[39] = 2
    row[57:61] = SUBMITTED
    row[61] = 8
    return bytes(row)


def terms(
    *,
    appearance_fee: int = 3_280,
    manager: int = MANAGER_SELECTOR,
    agent: int = 443,
    team: int = NORTHBRIDGE_TEAM_A,
    timestamp: bytes = SUBMITTED,
    award_count: int = 1,
    competition: tuple[bytes, ...] = (),
    party_tag: int = 13,
) -> bytes:
    head = b"\x08\x01\x00" + pack("<I", team) + bytes(2) + b"\xff" * 4 + b"\x02\x03\x04"
    head += bytes(11) + b"\x01"
    amounts = pack("<4IB", 14_360, 65_820, 21_400, 0, 8)
    clauses = (
        b"\x02"
        + pack("<BIBH", 1, appearance_fee, 32, 0xFFFF)
        + pack("<BIBH", 1, 1_340_950, 0, 0xFFFF)
    )
    competition_rows = bytes([len(competition)]) + b"".join(competition)
    awards = pack("<I", award_count) + pack("<BBHIB", 1, 0, 2, 72_640, 0)
    tail = bytearray(75)
    tail[1] = tail[38] = 2
    parties = pack("<B4I", party_tag, agent, PLAYER_A_PINDEX + 1, manager, agent)
    return (
        head
        + amounts
        + timestamp
        + EXPIRES
        + clauses
        + competition_rows
        + awards
        + bytes(tail)
        + parties
    )


def competition_bonus(value: int) -> bytes:
    return b"\x01\x00\x01\x00\x6c\x07" + pack("<II17x", 337, value)


def preceding_group(count: int) -> bytes:
    item = b"\x01" + bytes(10) + EXPIRES + bytes(7)
    return pack("<BIH", 1, 99, count) + item * count


def career(
    path: Path,
    markers: tuple[bytes, ...],
    term_rows: tuple[bytes, ...] = (),
    *,
    build: str = BUILD,
    people: int = 1,
    manager: int = MANAGER_SELECTOR,
    club: tuple[str, int] = ("Northbridge", NORTHBRIDGE_UID),
    contract_schema: int = 14,
    edit_schema: int = 176,
    player_team: int = NORTHBRIDGE_TEAM_A,
    claimed_count: int | None = None,
    preceding_groups: tuple[bytes, ...] = (preceding_group(1),),
) -> Path:
    count = len(markers) if claimed_count is None else claimed_count
    lists = pack("<I8xI", 1, len(preceding_groups)) + b"".join(preceding_groups)
    lists += pack("<I10xI", 1, count) + b"".join(markers)
    lists += pack("<I23xII", 1, 0, 0)
    clubs = bytearray(pack("<IB", 3, 0))
    for index, name in enumerate((b"Eastborough", b"Northbridge", b"Southbridge")):
        body = club_body(finance=0, team_id=NORTHBRIDGE_TEAM_A - 1 + index)
        clubs.extend(body.replace(b"Northbridge", name))
        uid = NORTHBRIDGE_UID - 1 + index
        clubs.extend(pack("<III", index, uid, uid))
    player = player_bytes(
        pindex=PLAYER_A_PINDEX,
        uid=PLAYER_A_UID,
        team_id=player_team,
        current_ability=115,
        potential_ability=141,
        transfer_value_raw=430_000,
        height_cm=178,
        trailing=shifted_block(relations=False, birth_year=2004),
    )
    staff_header = pack("<IIIB", 90, 91100, 91100, 1) + bytes(32)
    payload = (
        name_pools_bytes(("Alex",), ("Example",), ()) + clubs + bytes(256) + player + staff_header
    )
    return fm27_fragment(
        path,
        build=build,
        game_db=bytes(payload),
        managed_club=club,
        extra_sections=(
            SectionFrame("humans", section_body(".dat", 24, pack("<HI", people, manager))),
            SectionFrame("contract_man", section_body(".dat", contract_schema, lists)),
            SectionFrame(
                "edit_session_man", section_body(".dat", edit_schema, b"".join(term_rows))
            ),
        ),
    )


def test_submitted_renewal_exports_only_complete_terms_for_the_managed_player(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = career(
        tmp_path,
        (marker(), marker(club=2)),
        (terms(appearance_fee=9570, manager=MANAGER_SELECTOR + 1),) + (terms(),) * 3,
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        table = save.pending_contract_renewals()
        assert save.pending_contract_renewals() is table
        (row,) = table
        assert (row.club_uid, row.player_uid) == (NORTHBRIDGE_UID, PLAYER_A_UID)
        assert (row.submitted_on, row.proposed_end) == (date(2032, 7, 8), date(2035, 6, 30))
        assert (row.weekly_wage, row.loyalty_bonus, row.agent_fee) == (14_360, 65_820, 21_400)
        assert row.playing_time.label is fmsave.SquadStatus.IMPORTANT_PLAYER
        assert [(c.kind.label, c.value, c.parameter) for c in row.clauses] == [
            (fmsave.ClauseKind.APPEARANCE_FEE, 3_280, None),
            (fmsave.ClauseKind.MINIMUM_FEE_RELEASE, 1_340_950, None),
        ]
        assert [(bonus.target_code, bonus.value) for bonus in row.award_bonuses] == [(2, 72_640)]
    assert (
        cli.main(
            ["export", str(path), "pending-contract-renewals", "--managed-club", "--format", "json"]
        )
        == 0
    )
    (exported,) = json.loads(capsys.readouterr().out)
    assert exported["playing_time"] == "important_player"
    assert exported["clauses"][0]["value"] == 3_280


def test_current_renewal_can_include_competition_terms(tmp_path: Path) -> None:
    row = terms(competition=(competition_bonus(21_670), competition_bonus(12_340)), party_tag=14)
    path = career(tmp_path, (marker(),), (row,) * 3, build=CURRENT_BUILD)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        (renewal,) = save.pending_contract_renewals()
        assert (renewal.player_uid, renewal.weekly_wage) == (PLAYER_A_UID, 14_360)
        assert [(bonus.target_code, bonus.value) for bonus in renewal.award_bonuses] == [
            (2, 72_640)
        ]


def test_current_renewal_rejects_conflicting_competition_terms(tmp_path: Path) -> None:
    row = terms(competition=(competition_bonus(21_670),), party_tag=14)
    conflict = terms(competition=(competition_bonus(12_340),), party_tag=14)
    path = career(tmp_path, (marker(),), (row, row, conflict), build=CURRENT_BUILD)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="lack agreeing copies"):
        save.pending_contract_renewals()


@pytest.mark.parametrize(
    ("build", "item"),
    [
        (BUILD, competition_bonus(21_670)),
        (CURRENT_BUILD, competition_bonus(21_670)[:12]),
    ],
    ids=["older-build", "truncated-item"],
)
def test_pending_renewal_rejects_unconfirmed_competition_terms(
    tmp_path: Path, build: str, item: bytes
) -> None:
    row = terms(competition=(item,), party_tag=14)
    path = career(tmp_path, (marker(),), (row,) * 3, build=build)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="lack agreeing copies"):
        save.pending_contract_renewals()


def test_draft_without_a_pending_marker_does_not_export(tmp_path: Path) -> None:
    path = career(tmp_path, (), (terms(),) * 3)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert len(save.pending_contract_renewals()) == 0


@pytest.mark.parametrize("submitted", [False, True])
def test_preceding_groups_use_their_declared_item_counts(tmp_path: Path, submitted: bool) -> None:
    path = career(
        tmp_path,
        (marker(),) if submitted else (),
        (terms(),) * 3,
        preceding_groups=(preceding_group(2), preceding_group(0), preceding_group(3)),
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert [row.player_uid for row in save.pending_contract_renewals()] == (
            [PLAYER_A_UID] if submitted else []
        )


@pytest.mark.parametrize(
    "group",
    [
        preceding_group(2)[:-1],
        b"\x02" + preceding_group(1)[1:],
        preceding_group(1)[:7] + b"\x02" + preceding_group(1)[8:],
    ],
    ids=["truncated-item", "wrong-group-tag", "wrong-item-tag"],
)
def test_malformed_preceding_group_raises(tmp_path: Path, group: bytes) -> None:
    path = career(tmp_path, (), preceding_groups=(group,))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="pending renewal list"):
        save.pending_contract_renewals()


def test_pending_bid_for_a_player_registered_at_another_club_is_excluded(tmp_path: Path) -> None:
    path = career(tmp_path, (marker(),), (terms(),) * 3, player_team=NORTHBRIDGE_TEAM_A + 1)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert len(save.pending_contract_renewals()) == 0


@pytest.mark.parametrize(
    "term_rows",
    [
        (terms(), terms(), terms(appearance_fee=9570)),
        (terms(), terms(), terms(agent=511)),
        (terms(),),
        (terms(award_count=10_000),) * 3,
        (terms(timestamp=packed_date(189, 2032)),) * 3,
    ],
    ids=[
        "conflicting-copies",
        "different-agent",
        "missing-copies",
        "truncated-awards",
        "different-submission",
    ],
)
def test_pending_marker_cannot_export_unconfirmed_terms(
    tmp_path: Path, term_rows: tuple[bytes, ...]
) -> None:
    path = career(tmp_path, (marker(),), term_rows)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="renewal terms"):
        save.pending_contract_renewals()


def test_unemployed_manager_returns_empty_before_reading_the_pending_list(tmp_path: Path) -> None:
    path = career(tmp_path, (), manager=38478, club=("", 0), claimed_count=1)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        assert len(save.pending_contract_renewals()) == 0
        assert not save.managed_clubs()


def test_truncated_pending_marker_list_raises(tmp_path: Path) -> None:
    path = career(tmp_path, (marker(),), (terms(),) * 3, claimed_count=2)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="renewal list"):
        save.pending_contract_renewals()


def test_exact_duplicate_pending_markers_cannot_repeat_an_offer(tmp_path: Path) -> None:
    path = career(tmp_path, (marker(), marker()), (terms(),) * 3)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="renewal list"):
        save.pending_contract_renewals()


@pytest.mark.parametrize(
    ("build", "people", "contract_schema", "edit_schema"),
    [("27.0.0+2486695", 1, 14, 176), (BUILD, 2, 14, 176), (BUILD, 1, 13, 176), (BUILD, 1, 14, 177)],
)
def test_pending_renewals_reject_unsupported_scope(
    tmp_path: Path, build: str, people: int, contract_schema: int, edit_schema: int
) -> None:
    path = career(
        tmp_path,
        (),
        build=build,
        people=people,
        contract_schema=contract_schema,
        edit_schema=edit_schema,
    )
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.UnsupportedGameError, match="renewal"):
        save.pending_contract_renewals()


def test_pending_clause_uses_the_contracts_missing_amount_sentinel(tmp_path: Path) -> None:
    path = career(tmp_path, (marker(),), (terms(appearance_fee=0xFFFFFFFF),) * 3)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path, strict=True)
    with save:
        (row,) = save.pending_contract_renewals()
    assert row.clauses[0].value is None
