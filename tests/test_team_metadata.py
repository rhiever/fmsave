"""Fictional counted team tables and their links through the club reader."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

import fmsave
from fmsave._layouts import TeamTableLayout, find_layout
from fmsave.readers.clubs import find_club_layouts
from fmsave.readers.team_table import read_team_metadata
from tests.test_fm27_club_table import BUILD, club_body
from tests.test_fm27_experimental import fm27_fragment


def _team_row(
    ordinal: int,
    *,
    owner: int = 0,
    kind: int = 10,
    stub_entries: int = 0,
    type_code: int = 0,
    age: int = 100,
    names: tuple[str, str] = ("", ""),
    uid: int | None = None,
) -> bytes:
    count_at = 34 if kind == 10 else 88 + 10 * stub_entries
    prefix = bytearray(bytes((kind,)) + bytes(count_at - 1))
    if kind == 11:
        prefix[54] = stub_entries
    selectors = struct.pack("<HII", 2, 101, 202)
    tail = bytearray(16)
    tail[6] = type_code
    tail[8] = not bool(names[0])
    tail[9] = age
    struct.pack_into("<I", tail, 12, owner)
    strings = b"".join(
        struct.pack("<I", len(encoded)) + encoded + bytes((255 if encoded else 0,))
        for name in names
        for encoded in (name.encode("utf-8"),)
    )
    uid = ordinal + 1000 if uid is None else uid
    # The two identity words can differ on valid rows.
    return (
        bytes(prefix)
        + selectors
        + bytes(12)
        + bytes(tail)
        + strings
        + struct.pack("<III", ordinal, uid, uid + 100)
    )


def _team_table(*rows: bytes) -> bytes:
    return struct.pack("<IB", len(rows), 0) + b"".join(rows)


def _layout() -> TeamTableLayout:
    return find_layout(TeamTableLayout, "game_db", 4000, BUILD).layout


def test_complete_team_walk_accepts_both_stub_variants_and_unicode_names() -> None:
    table = _team_table(
        _team_row(0, kind=11),
        _team_row(1, owner=2, type_code=11, age=19, names=("Example U19", "Éxample U19")),
        _team_row(2, kind=11, stub_entries=1),
        _team_row(3, owner=0, type_code=253, age=255),
    )
    metadata = read_team_metadata(bytes(23) + table, 23, {1: 2, 3: 0}, _layout())
    assert set(metadata) == {1, 3}
    assert metadata[1].team_type == fmsave.CodedValue.from_raw(fmsave.TeamType, 11)
    assert metadata[1].raw_max_age == 19
    assert metadata[1].name == "Example U19"
    assert metadata[1].short_name == "Éxample U19"
    assert metadata[3].team_type.label is fmsave.TeamType.UNKNOWN
    assert metadata[3].team_type.raw == 253
    assert metadata[3].raw_max_age == 255
    assert metadata[3].name is None
    assert metadata[3].short_name is None


def test_stub_variants_with_the_same_closing_boundary_can_be_walked() -> None:
    stub = bytearray(_team_row(0, kind=11, stub_entries=2))
    # A count at an earlier position would give the same closing boundary.
    # The stored entry count must still select the actual squad count.
    struct.pack_into("<H", stub, 88, 7)
    owners = {1: 0}
    table = _team_table(bytes(stub), _team_row(1))
    assert set(read_team_metadata(table, 0, owners, _layout())) == {1}
    stub[54] = 1
    assert read_team_metadata(_team_table(bytes(stub), _team_row(1)), 0, owners, _layout()) == {}


def test_table_can_hold_trailing_teams_that_club_lists_do_not_name() -> None:
    rows = (
        _team_row(0, kind=11),
        _team_row(1, owner=2),
        _team_row(2, owner=0),
        _team_row(3, kind=11, stub_entries=1),
    )
    owners = {1: 2, 2: 0}
    table = _team_table(*rows)
    assert set(read_team_metadata(table, 0, owners, _layout())) == set(owners)
    second = _team_table(*rows, _team_row(4, kind=11))
    assert read_team_metadata(table + second, 0, owners, _layout()) == {}


def test_tables_with_different_declared_counts_are_ambiguous() -> None:
    owners = {1: 2}
    first = _team_table(_team_row(0, kind=11), _team_row(1, owner=2, type_code=11))
    second = _team_table(
        _team_row(0, kind=11), _team_row(1, owner=2, type_code=12), _team_row(2, kind=11)
    )
    assert read_team_metadata(first + second, 0, owners, _layout()) == {}
    assert read_team_metadata(second + first, 0, owners, _layout()) == {}


@pytest.mark.parametrize(
    "fault", ["truncated", "wrong_owner", "wrong_ordinal", "linked_stub", "ambiguous"]
)
def test_metadata_requires_a_complete_unique_walk_and_every_link(fault: str) -> None:
    rows = [_team_row(0, kind=11), _team_row(1, owner=2), _team_row(2, owner=0)]
    if fault == "wrong_owner":
        rows[1] = _team_row(1, owner=3)
    elif fault == "wrong_ordinal":
        rows[1] = _team_row(8, owner=2)
    elif fault == "linked_stub":
        rows[1] = _team_row(1, kind=11, owner=2)
    table = _team_table(*rows)
    if fault == "truncated":
        table = table[:-1]
    elif fault == "ambiguous":
        table += table
    assert read_team_metadata(table, 0, {1: 2, 2: 0}, _layout()) == {}


def test_team_metadata_is_optional_for_unsupported_schema_and_edition() -> None:
    with pytest.warns(fmsave.UnknownBuildWarning):
        assert find_club_layouts(4001, BUILD).team_table is None
    assert find_club_layouts(4000, "26.3.2+2329565").team_table is None


def test_team_metadata_through_clubs_and_export(tmp_path: Path) -> None:
    club_table = struct.pack("<IB", 2, 0)
    for ordinal, uid in enumerate((6100, 6200)):
        club_table += club_body(
            finance=0, team_id=ordinal + 1, affiliate_team_ids=(2,) if ordinal == 0 else ()
        )
        club_table += struct.pack("<III", ordinal, uid, uid)
    teams = _team_table(
        _team_row(0, kind=11, stub_entries=1),
        _team_row(1, owner=0),
        _team_row(2, owner=1, type_code=11, age=19, names=("Example Youth", "Youth")),
    )
    path = fm27_fragment(tmp_path, build=BUILD, game_db=club_table + teams)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        clubs = save.clubs()
        first, youth = (club.teams[0] for club in clubs)
        assert first.team_type is not None
        assert first.team_type.label is fmsave.TeamType.FIRST_TEAM
        assert first.raw_max_age == 100
        assert first.max_age is None
        assert youth.team_type is not None
        assert youth.team_type.label is fmsave.TeamType.U19
        assert youth.max_age == 19
        assert youth.name == "Example Youth"
        assert youth.short_name == "Youth"
        affiliate = clubs[0].teams[1]
        assert affiliate.is_affiliate
        assert affiliate.slot == 1
        assert affiliate.team_id == youth.team_id
        assert affiliate.club_uid == youth.club_uid
        assert affiliate.team_type == youth.team_type
        assert affiliate.raw_max_age == youth.raw_max_age
        assert affiliate.name == youth.name
        assert affiliate.short_name == youth.short_name
        row = clubs.to_dicts(json_ready=True)[1]["teams"]
        assert row == [
            {
                "team_id": 2,
                "slot": 0,
                "club_uid": 6101,
                "is_affiliate": False,
                "team_type": "u19",
                "team_type_code": 11,
                "raw_max_age": 19,
                "name": "Example Youth",
                "short_name": "Youth",
                "max_age": 19,
            }
        ]
        report = fmsave.validate_save(save)
    assert report.field_statuses["Team.team_type"] == "unconfirmed"
    for name in ("raw_max_age", "max_age", "name", "short_name"):
        assert fmsave.field_status(fmsave.Team, name) == "unconfirmed"
        assert report.field_statuses[f"Team.{name}"] == "verified"


def test_team_metadata_status_stays_unconfirmed_when_table_is_incomplete(tmp_path: Path) -> None:
    club = club_body(finance=0, team_id=1) + struct.pack("<III", 0, 6100, 6100)
    teams = _team_table(_team_row(0, kind=11), _team_row(1))[:-1]
    path = fm27_fragment(tmp_path, build=BUILD, game_db=struct.pack("<IB", 1, 0) + club + teams)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        assert save.clubs()[0].teams[0].raw_max_age is None
        report = fmsave.validate_save(save)
    assert next(reader for reader in report.readers if reader.reader == "clubs").status == "ok"
    for name in ("team_type", "raw_max_age", "max_age", "name", "short_name"):
        assert report.field_statuses[f"Team.{name}"] == "unconfirmed"
