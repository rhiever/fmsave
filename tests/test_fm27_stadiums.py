"""Fictional stadium tables distinguish unavailable and empty fixture calendars."""

from __future__ import annotations

import dataclasses
import json
import struct
from pathlib import Path

import pytest

import fmsave
from fmsave._checks import evaluate_stadiums
from fmsave._errors import ReaderCheckError
from fmsave._layouts import FALLBACK_BUILD, GateBounds, StadiumTableLayout, find_layout
from fmsave.models.fixtures import Fixture
from fmsave.models.stadiums import Stadium
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.stadiums import StadiumIndex, build_stadiums, read_stadium_index
from fmsave.table import Table
from tests.fixtures.career import NORTHBRIDGE_UID, career_fragment, career_stage_rows
from tests.fixtures.container import SectionFrame, section_body, zstd
from tests.fixtures.game_db import name_pools_bytes, stage_table_bytes
from tests.fixtures.stadiums import hotfix_stadium_row, stadium_row_bytes, stadium_table_bytes

LAYOUT = find_layout(StadiumTableLayout, "game_db", 4000, FALLBACK_BUILD).layout
BOUNDS = find_layout(GateBounds, "game_db", 4000, FALLBACK_BUILD).layout


def fictional_indexes(tmp_path: Path) -> tuple[StadiumIndex, ClubIndex]:
    # All rows are independently built by test fixtures, never production layouts.
    rows = [
        stadium_row_bytes(
            ordinal=ordinal,
            uid=70_000 + ordinal,
            all_seater=10_000 + ordinal,
            expansion=12_000 + ordinal,
            owner_club_index=1,
            capacity=8_000,
            name="Example Park" if ordinal == 13 else None,
        )
        for ordinal in range(1, 14)
    ]
    index = read_stadium_index(stadium_table_bytes(rows), LAYOUT, "example")
    with fmsave.open(career_fragment().write(tmp_path / "example.bin")) as save:
        clubs = save._context.club_index()
    return index, clubs


def test_unavailable_calendar_preserves_intrinsic_fields_and_owner_join(tmp_path: Path) -> None:
    index, clubs = fictional_indexes(tmp_path)
    rows, stats = build_stadiums(index, clubs, None, LAYOUT)
    assert len(rows) == 13
    ground = rows[-1]
    assert ground.name == "Example Park"
    assert ground.total_capacity == 10_013
    assert ground.expansion_capacity == 12_013
    assert ground.capacity == 8_000
    assert ground.pitch_length_dm == 1050 and ground.pitch_width_dm == 680
    assert ground.owner_club_uid == NORTHBRIDGE_UID
    assert ground.owner_club_name == "Northbridge FC"
    assert all(row.home_club_uids is None and row.home_club_names is None for row in rows)
    assert stats.table_end_reached == 1
    assert stats.owners_set == stats.owners_resolved == 13
    assert stats.clubs_with_home_ground == 0
    assert stats.owning_clubs_with_home_ground == 0
    assert stats.owning_clubs_home_ground_owned == 0
    gates = evaluate_stadiums(stats, BOUNDS, 100_000_000)
    assert any(gate.name == "stadium_rows_minimum" and gate.applied for gate in gates)
    home_gate = next(gate for gate in gates if gate.name == "stadium_home_grounds_owned")
    assert not home_gate.applied


def test_empty_available_calendar_is_present_empty_not_unknown(tmp_path: Path) -> None:
    index, clubs = fictional_indexes(tmp_path)
    unknown, _ = build_stadiums(index, clubs, None, LAYOUT)
    empty, _ = build_stadiums(index, clubs, (), LAYOUT)
    assert unknown[0].home_club_uids is None
    assert empty[0].home_club_uids == ()
    assert empty[0].home_club_names == ()
    assert Table(unknown, Stadium).coverage["home_club_uids"] == 0.0
    assert Table(unknown, Stadium).coverage["home_club_names"] == 0.0
    assert Table(empty, Stadium).coverage["home_club_uids"] == 1.0
    assert Table(empty, Stadium).coverage["home_club_names"] == 1.0
    assert Table(unknown, Stadium).coverage["total_capacity"] == 1.0


def test_unknown_calendar_exports_json_null_not_empty_lists(tmp_path: Path) -> None:
    index, clubs = fictional_indexes(tmp_path)
    rows, _ = build_stadiums(index, clubs, None, LAYOUT)
    decoded = json.loads(json.dumps(Table(rows, Stadium).to_dicts(json_ready=True)))
    assert decoded[0]["home_club_uids"] is None
    assert decoded[0]["home_club_names"] is None
    assert decoded[0]["owner_club_uid"] == NORTHBRIDGE_UID


def test_missing_calendar_does_not_disable_intrinsic_table_end_check(tmp_path: Path) -> None:
    index, clubs = fictional_indexes(tmp_path)
    damaged = dataclasses.replace(index, reached_table_end=False)
    with pytest.raises(ReaderCheckError, match="table end"):
        build_stadiums(damaged, clubs, None, LAYOUT)


def test_fm27_validation_does_not_carry_a_failed_calendar_into_independent_stadiums(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_fm27_experimental import fm27_fragment

    # This tests orchestration only: the independently tested stadium reader owns its
    # validation and must still be called after the unsupported shared calendar pass.
    monkeypatch.setattr(fmsave.Save, "stadiums", lambda self: Table((), Stadium))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(fm27_fragment(tmp_path))
    with save:
        report = fmsave.validate_save(save)
    readers = {reader.reader: reader for reader in report.readers}
    assert readers["fixtures"].status == "failed"
    assert readers["stadiums"].status == "ok"
    assert readers["stadiums"].record_count == 0


def fm27_stadium_save(
    tmp_path: Path,
    *,
    hotfix: bool = False,
    complete: bool = True,
    strict: bool = False,
    short_row: bool = False,
) -> fmsave.Save:
    from tests.test_fm27_club_table import club_body
    from tests.test_fm27_experimental import BUILD, fm27_fragment
    from tests.test_fm27_span_readers import calendar, rules_block, summary_block

    clubs = struct.pack("<IB", 1, 0) + club_body(finance=0) + struct.pack("<III", 0, 6100, 6100)
    rows = [
        stadium_row_bytes(
            ordinal=ordinal,
            uid=70_000 + ordinal,
            all_seater=10_000,
            expansion=12_000,
            owner_club_index=1,
            capacity=8_000,
            name="Example Arena" if short_row and ordinal == 15 else None,
        )
        for ordinal in range(1, 16 if short_row else 14)
    ]
    if hotfix:
        rows = [hotfix_stadium_row(row) for row in rows]
    if short_row:
        rows[12] = rows[12][:79] + b"\x00" + rows[12][146:]
    stadiums = stadium_table_bytes(rows, trailing_bytes=0)
    if not complete:
        stadiums = stadiums[:-9]
    data = name_pools_bytes(("Alex",), ("Example",), ()) + clubs + bytes(256)
    data += stadiums + bytes(64) + stage_table_bytes(career_stage_rows())
    build = "27.2.2+9000000" if hotfix else BUILD
    span = (
        calendar(stadium_ordinal=15 if short_row else 11)
        + summary_block(flag=0)
        + bytes(64)
        + rules_block()
        + bytes(64)
    )
    anchor = SectionFrame(
        "non_pl_hist_ls",
        section_body(".dat", 1, bytes(4)),
        unlisted_frames_after=(zstd.compress(span),),
    )
    path = fm27_fragment(tmp_path, build=build, game_db=data, extra_sections=(anchor,))
    with pytest.warns(fmsave.UnknownBuildWarning):
        return fmsave.open(path, strict=strict)


def test_fm27_stadiums_read_with_unknown_home_grounds_when_the_calendar_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(_save: fmsave.Save) -> Table[Fixture]:
        raise ReaderCheckError("fictional calendar failure")

    monkeypatch.setattr(fmsave.Save, "fixtures", failing)
    with fm27_stadium_save(tmp_path) as save:
        rows = save.stadiums()

    assert len(rows) == 13
    assert all(row.home_club_uids is None for row in rows)


def test_fm27_stadiums_raise_when_the_calendar_finds_the_save_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def damaged(_save: fmsave.Save) -> Table[Fixture]:
        raise fmsave.CorruptSaveError("fictional damage")

    monkeypatch.setattr(fmsave.Save, "fixtures", damaged)
    with fm27_stadium_save(tmp_path) as save, pytest.raises(fmsave.CorruptSaveError):
        save.stadiums()


@pytest.mark.parametrize("strict", [False, True])
def test_stadium_hotfix_reports_its_layout_and_keeps_the_build_unverified(
    tmp_path: Path, strict: bool
) -> None:
    with fm27_stadium_save(tmp_path, hotfix=True, strict=strict) as save:
        assert save.info.known_build is False
        assert len(save.stadiums()) == 13
        assert [fixture.stadium_uid for fixture in save.fixtures()] == [70_011] * 3
        assert len(save.league_tables()) == len(save.competition_rules()) == 1
        report = fmsave.validate_save(save)
    readers = {reader.reader: reader for reader in report.readers}
    for name in ("stadiums", "fixtures", "league_tables", "competition_rules"):
        assert readers[name].status == "ok"
        layout = readers[name].layout
        assert layout is not None
        assert (layout.build, layout.schema, layout.save_schema) == ("27.2.1+2536568", 4000, 4000)


@pytest.mark.parametrize("strict", [False, True])
def test_borrowed_incomplete_stadium_table_fails_every_dependent_reader(
    tmp_path: Path, strict: bool
) -> None:
    with fm27_stadium_save(tmp_path, hotfix=True, complete=False, strict=strict) as save:
        for read in (save.stadiums, save.fixtures, save.league_tables, save.competition_rules):
            with pytest.raises(ReaderCheckError, match="table end"):
                read()
        report = fmsave.validate_save(save)
    readers = {reader.reader: reader for reader in report.readers}
    for name in ("stadiums", "fixtures", "league_tables", "competition_rules"):
        reader = readers[name]
        assert reader.status == "failed"
        assert reader.reason == "stadium table end was not reached with the borrowed layout"
        assert reader.layout is not None
        assert reader.layout.build == "27.2.1+2536568"


def test_stadium_hotfix_links_fixtures_after_short_row(tmp_path: Path) -> None:
    with fm27_stadium_save(tmp_path, hotfix=True, short_row=True) as save:
        grounds = save.stadiums()
        fixtures = save.fixtures()
        check = save.reader_check("stadiums")
        assert check is not None
        assert check.anomalies["walk_stopped_before_the_table_end"] == 0
    assert len(grounds) == 15
    assert grounds[-1].name == "Example Arena"
    assert grounds[-1].uid == 70_015
    assert [fixture.stadium_uid for fixture in fixtures] == [70_015] * 3
    assert [fixture.stadium_name for fixture in fixtures] == ["Example Arena"] * 3
