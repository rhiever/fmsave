from __future__ import annotations

import json
from dataclasses import fields, replace
from datetime import date
from pathlib import Path
from struct import pack

import pytest

import fmsave
from fmsave import cli
from fmsave.export import record_to_dict
from tests.fixtures.container import SectionFrame, packed_date, section_body
from tests.test_fm27_player_partial import fm27_player_path

ANNOUNCED = packed_date(190, 2032)
UPCOMING = packed_date(191, 2032)
SECTION = "retirement_manager"


def row(
    announced: bytes = ANNOUNCED,
    retires: bytes = UPCOMING,
    *,
    selector: int = 101,
    kind: int = 2,
) -> bytes:
    return pack("<BII4x", kind, selector, 0xFFFFFFFF) + retires + announced + bytes(3)


def counted(*rows: bytes) -> bytes:
    return pack("<I", len(rows)) + b"".join(rows)


def career(path: Path, payload: bytes, *, schema: int = 2) -> Path:
    return fm27_player_path(
        path,
        build="27.2.1+2536568",
        extra_sections=(SectionFrame(SECTION, section_body(".dat", schema, payload)),),
    )


def open_fm27(path: Path) -> fmsave.Save:
    with pytest.warns(fmsave.UnknownBuildWarning):
        return fmsave.open(path, strict=True)


@pytest.mark.parametrize("first_reader", ("players", "contracts", "suspensions"))
def test_players_export_only_announced_upcoming_retirement(
    tmp_path: Path, first_reader: str
) -> None:
    prefix = counted(bytes(10)) + counted(bytes(10), bytes(10))
    other_status = counted(row(packed_date(189, 2032), packed_date(192, 2032)))
    announced = counted(
        row(),
        row(UPCOMING, packed_date(192, 2032)),
        row(packed_date(189, 2032), ANNOUNCED),
        row(packed_date(189, 2032), UPCOMING, selector=100),
    )
    path = career(tmp_path, prefix + other_status + announced + other_status + b"trailing section")
    with open_fm27(path) as save:
        getattr(save, first_reader)()
        players = save.players()
        (player,) = players
        assert save.players() is players
        assert player.retirement_announcement_date == date(2032, 7, 8)
        assert player.retirement_date == date(2032, 7, 9)
        assert players.to_columns()["retirement_date"] == [date(2032, 7, 9)]
        scouted = fmsave.scout_players(players, "CB")
        assert scouted.to_columns()["retirement_date"] == [date(2032, 7, 9)]
        assert scouted.to_columns()["retirement_announcement_date"] == [date(2032, 7, 8)]
        assert (
            record_to_dict(player, json_ready=True)["retirement_announcement_date"] == "2032-07-08"
        )


@pytest.mark.parametrize("schema", (2, 3))
def test_empty_or_unsupported_retirement_section_keeps_players(tmp_path: Path, schema: int) -> None:
    announcement = counted(row()) if schema != 2 else counted()
    payload = bytes(12) + announcement + counted()
    with open_fm27(career(tmp_path, payload, schema=schema)) as save:
        (player,) = save.players()
        assert player.retirement_announcement_date is None
        assert player.retirement_date is None

        report = fmsave.validate_save(save)
        assert report.section_schemas[SECTION] == schema
        assert report.field_status(fmsave.Player, "retirement_date") == "unconfirmed"


@pytest.mark.parametrize(
    "broken",
    [
        bytes(12) + pack("<I", 0xFFFFFFFF),
        bytes(12) + counted(row()) + pack("<I", 1),
        bytes(12) + counted(row(kind=1)) + counted(),
    ],
)
def test_malformed_retirement_section_does_not_block_players(tmp_path: Path, broken: bytes) -> None:
    with open_fm27(career(tmp_path, broken)) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="retirement"):
            (player,) = save.players()
        assert player.retirement_announcement_date is None
        assert player.retirement_date is None


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ((row(announced=bytes(4)),), "unreadable date"),
        ((row(), row(retires=packed_date(192, 2032)), row()), "conflicting dates"),
    ],
)
def test_unreliable_dates_are_omitted_with_warning(
    tmp_path: Path, entries: tuple[bytes, ...], reason: str
) -> None:
    path = career(tmp_path, bytes(12) + counted(*entries) + counted())
    with open_fm27(path) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match=reason):
            (player,) = save.players()
        assert player.retirement_announcement_date is None
        assert player.retirement_date is None


def test_old_player_state_gets_empty_retirement_dates(tmp_path: Path) -> None:
    with open_fm27(fm27_player_path(tmp_path)) as save:
        (player,) = save.players()
    state = [getattr(player, entry.name) for entry in fields(player)[:-2]]
    restored = object.__new__(fmsave.Player)
    restored.__setstate__(state)
    assert restored == player


def test_cli_players_export_includes_retirement_dates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = career(tmp_path, bytes(12) + counted(row()) + counted())
    code = cli.main(["export", str(path), "players", "--all", "--format", "json"])
    output = capsys.readouterr()
    assert code == cli.EXIT_OK, output.err
    (player,) = json.loads(output.out)
    assert player["retirement_announcement_date"] == "2032-07-08"
    assert player["retirement_date"] == "2032-07-09"


def test_retirement_enrichment_preserves_existing_fields(tmp_path: Path) -> None:
    with open_fm27(fm27_player_path(tmp_path, with_ban=True)) as save:
        (baseline,) = save.players()
    path = fm27_player_path(
        tmp_path,
        with_ban=True,
        extra_sections=(
            SectionFrame(SECTION, section_body(".dat", 2, bytes(12) + counted(row()) + counted())),
        ),
    )
    with open_fm27(path) as save:
        (player,) = save.players()
    assert player.retirement_date == date(2032, 7, 9)
    assert replace(player, retirement_announcement_date=None, retirement_date=None) == baseline


def test_validate_first_reports_omitted_retirement_dates(tmp_path: Path) -> None:
    entries = counted(row(), row(retires=packed_date(192, 2032)), row(announced=bytes(4)))
    path = career(tmp_path, bytes(12) + entries + counted())
    with open_fm27(path) as save:
        report = fmsave.validate_save(save)
        players = next(reader for reader in report.readers if reader.reader == "players")
        assert players.anomalies["people_with_conflicting_retirement_dates"] == 1
        assert players.anomalies["retirement_rows_with_unreadable_dates"] == 1
        assert save.players()[0].retirement_date is None

    path = career(tmp_path, bytes(12) + pack("<I", 0xFFFFFFFF))
    with open_fm27(path) as save:
        report = fmsave.validate_save(save)
        players = next(reader for reader in report.readers if reader.reader == "players")
        assert players.anomalies["unreadable_retirement_section"] == 1
        assert save.players()[0].retirement_date is None
