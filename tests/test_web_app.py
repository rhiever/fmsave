"""Tests for the web app's save reader, docs/app/reader.py, run against the example career.

The app runs reader.py in Pyodide; here it runs in CPython against the same public API.
"""

from __future__ import annotations

import csv
import dataclasses
import importlib.util
import math
import re
import sys
from array import array
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from struct import pack
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

import fmsave
from fmsave.export import column_names
from fmsave.models.players import Attributes, Personality, Positions
from tests.fixtures.career import (
    NORTHBRIDGE_TEAM_B,
    PLAYER_A_UID,
    PLAYER_B_UID,
    SOUTHPORT_TEAM,
    STAFF_LISTED_ONLY_UID,
)

APP_FOLDER = Path(__file__).resolve().parents[1] / "docs" / "app"


def load_reader() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fmsave_web_reader", APP_FOLDER / "reader.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fmsave_web_reader"] = module
    spec.loader.exec_module(module)
    return module


reader: Any = load_reader()


@pytest.fixture
def opened(career_save_path: Path) -> Iterator[dict[str, Any]]:
    meta = reader.open_save(str(career_save_path))
    players = reader.read_players()
    yield {"meta": meta, "players": players}
    reader.close_save()
    reader._state.clear()


def unpack(buffer: bytes, code: str = "f") -> list[float]:
    values = array(code)
    values.frombytes(buffer)
    return list(values)


def test_the_reader_sends_every_attribute_position_and_personality_field() -> None:
    assert set(reader.ATTRIBUTES) == {field.name for field in dataclasses.fields(Attributes)}
    assert set(reader.POSITIONS) == {field.name for field in dataclasses.fields(Positions)}
    assert set(reader.PERSONALITY) == {field.name for field in dataclasses.fields(Personality)}


def test_the_page_knows_every_attribute_the_reader_sends() -> None:
    catalog = (APP_FOLDER / "catalog.js").read_text(encoding="utf-8")
    for name in (*reader.ATTRIBUTES, *reader.POSITIONS, *reader.PERSONALITY):
        assert f'["{name}",' in catalog, name


def test_the_page_lists_the_per_90_columns_fmsave_has() -> None:
    catalog = (APP_FOLDER / "catalog.js").read_text(encoding="utf-8")
    listed = re.search(r"const PER_90 = \[(.*?)\];", catalog, re.DOTALL)
    assert listed is not None
    page = set(re.findall(r'"([a-z_]+)"', listed.group(1)))
    fmsave_rates = {n.removesuffix("_per_90") for n in reader.stat_names() if n.endswith("_per_90")}
    assert page == fmsave_rates - {"headers_lost"}


def test_stat_names_are_the_numeric_season_stats_columns() -> None:
    names = reader.stat_names()
    assert names == [
        name
        for name in column_names(fmsave.PlayerSeasonStats)
        if name not in reader.STAT_SKIP and name != "team_slot"
    ]
    assert {"minutes", "expected_goals", "expected_goals_per_90"} <= set(names)


def test_players_cross_as_one_packed_column_per_field(opened: dict[str, Any]) -> None:
    players = opened["players"]
    count = players["count"]
    assert count > 0
    numbers = players["numbers"]
    assert len(numbers["uid"]) == 8 * count
    assert len(numbers["ability_current"]) == 4 * count
    for name in reader.ATTRIBUTES:
        assert len(numbers[f"attributes_{name}"]) == 4 * count
    assert len(players["text"]["name"]) == count
    assert all(players["text"]["name"])
    uids = unpack(numbers["uid"], "d")
    assert PLAYER_A_UID in uids
    assert opened["meta"]["fmsave"] == fmsave.__version__


def test_player_numbers_pack_ordered_columns_with_the_existing_encoding() -> None:
    fields = {
        "uid": 16_777_217,
        "club_uid": 16_777_219,
        "age": 25,
        "birth_date": date(1970, 1, 2),
        "height_cm": 182,
        "nation_id": 3,
        "left_foot": 15,
        "right_foot": 10,
        "transfer_value": 20_000_001,
        "raw_condition": 9999,
        "raw_match_sharpness": 9998,
        "on_loan": True,
        "loan_end": date(1970, 1, 3),
        "club_join_date": date(1969, 12, 31),
    }
    player = SimpleNamespace(**fields)
    expected: dict[str, int | float | date] = dict(
        fields, birth_date=1, loan_end=2, club_join_date=-1
    )
    for group, names, first_value in (
        ("ability", ("current", "potential"), 80),
        ("reputation", ("current", "home", "world"), 2200),
        ("attributes", tuple(field.name for field in dataclasses.fields(Attributes)), 1),
        ("positions", tuple(field.name for field in dataclasses.fields(Positions)), 2),
        ("personality", tuple(field.name for field in dataclasses.fields(Personality)), 3),
    ):
        values = dict(zip(names, range(first_value, first_value + len(names)), strict=True))
        setattr(player, group, SimpleNamespace(**values))
        expected.update({f"{group}_{name}": value for name, value in values.items()})
    player.contract = SimpleNamespace(wage=24_000_001, start=date(1970, 1, 4), end=None)
    expected.update(contract_wage=24_000_001, contract_start=3, contract_end=math.nan)
    other = SimpleNamespace(**vars(player))
    for name in ("club_uid", "birth_date", "loan_end", "club_join_date", "personality", "contract"):
        setattr(other, name, None)
    other.on_loan = False
    missing = {"club_uid", "birth_date", "loan_end", "club_join_date"}
    wide = {"uid", "club_uid", "transfer_value", "contract_wage"}

    numbers = reader.player_numbers([player, other])

    assert list(numbers) == list(expected)
    for name, value in expected.items():
        second = value
        if name in missing or name.startswith(("personality_", "contract_")):
            second = math.nan
        elif name == "on_loan":
            second = False
        code = "d" if name in wide else "f"
        assert numbers[name] == pack(f"=2{code}", value, second), name


def test_the_packed_values_match_the_records(
    opened: dict[str, Any], career_save_path: Path
) -> None:
    numbers = opened["players"]["numbers"]
    uids = unpack(numbers["uid"], "d")
    with fmsave.open(career_save_path) as career_save:
        player = career_save.players().by_uid(PLAYER_A_UID)
    index = uids.index(PLAYER_A_UID)
    assert unpack(numbers["ability_current"])[index] == player.ability.current
    assert unpack(numbers["attributes_finishing"])[index] == player.attributes.finishing
    assert unpack(numbers["positions_stc"])[index] == player.positions.stc
    end = unpack(numbers["contract_end"])[index]
    if player.contract is None or player.contract.end is None:
        assert math.isnan(end)
    else:
        assert end == (player.contract.end - reader._EPOCH).days


def test_overall_stats_line_up_with_the_players(opened: dict[str, Any]) -> None:
    del opened
    stats = reader.read_stats()
    uids = unpack(_uids(), "d")
    minutes = unpack(stats["numbers"]["minutes"])
    assert minutes[uids.index(PLAYER_A_UID)] == 1080
    assert math.isnan(minutes[uids.index(PLAYER_B_UID)])


def test_a_player_with_two_teams_gets_their_rows_added_up(opened: dict[str, Any]) -> None:
    del opened
    reader.read_stats()
    uids = unpack(_uids(), "d")
    league = reader.stats_columns("league")
    minutes = unpack(league["minutes"])
    assert minutes[uids.index(PLAYER_A_UID)] == 1080 + 90
    rows = [
        row
        for row in reader._state["stats"]
        if row.player_uid == PLAYER_A_UID and row.kind == "league"
    ]
    assert {row.team_id for row in rows} == {SOUTHPORT_TEAM, NORTHBRIDGE_TEAM_B}


def _uids() -> bytes:
    return array("d", (player.uid for player in reader._state["players"])).tobytes()


def test_player_detail_holds_the_record_and_its_stats(opened: dict[str, Any]) -> None:
    del opened
    reader.read_stats()
    detail = reader.player_detail(PLAYER_A_UID)
    assert detail["player"]["uid"] == PLAYER_A_UID
    assert len(detail["stats"]) == 3
    missing = reader.call("player_detail", 1)
    assert missing == {"error": "That player is not in this save.", "kind": "AppError"}


@pytest.mark.parametrize("name", ["players", "squad", "season-stats"])
def test_a_download_is_fmsave_s_own_csv_when_no_cell_could_run(
    opened: dict[str, Any], tmp_path: Path, name: str
) -> None:
    """The example career has no cell a spreadsheet would run, so the rewrite changes no byte."""
    del opened
    reader.read_stats()
    download_path = tmp_path / "download.csv"
    rows = reader.write_csv(name, str(download_path))
    table = {
        "players": reader._state["players"],
        "squad": reader._state["players"].where(club_uid=reader._state["club_uid"]),
        "season-stats": reader._state["stats"],
    }[name]
    fmsave_path = tmp_path / "fmsave.csv"
    table.write_csv(fmsave_path)
    assert rows == len(table)
    assert download_path.read_bytes() == fmsave_path.read_bytes()


@pytest.mark.parametrize(
    ("cell", "shown"),
    [
        pytest.param("=1+1", "'=1+1", id="equals"),
        pytest.param("+1", "'+1", id="plus"),
        pytest.param("@SUM(A1)", "'@SUM(A1)", id="at"),
        pytest.param("\tname", "'\tname", id="tab"),
        pytest.param("\rname", "'\rname", id="carriage-return"),
        pytest.param("-1+1", "'-1+1", id="minus-text"),
        pytest.param("-5", "-5", id="negative-int"),
        pytest.param("-0.25", "-0.25", id="negative-float"),
        pytest.param("-1e-05", "-1e-05", id="negative-exponent"),
        pytest.param("Example Name", "Example Name", id="plain-text"),
        pytest.param("", "", id="empty"),
    ],
)
def test_a_cell_a_spreadsheet_would_run_is_defused(cell: str, shown: str) -> None:
    assert reader.defused_cell(cell) == shown


def test_defusing_rewrites_only_the_cells_that_would_run(tmp_path: Path) -> None:
    path = tmp_path / "download.csv"
    rows = [["name", "value"], ["=SUM(1,2)", "-3"], ["Example, Name", "+2"]]
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows(rows)
    reader.defuse_formulas(str(path))
    with path.open(encoding="utf-8", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["name", "value"],
            ["'=SUM(1,2)", "-3"],
            ["Example, Name", "'+2"],
        ]
    assert [entry.name for entry in tmp_path.iterdir()] == ["download.csv"]


def test_an_unknown_request_is_refused_with_a_safe_message(opened: dict[str, Any]) -> None:
    del opened
    reader.read_stats()
    unknown_competition = {"error": "Unknown competition.", "kind": "AppError"}
    unknown_download = {"error": "Unknown download.", "kind": "AppError"}
    assert reader.call("stats_columns", "friendlies") == unknown_competition
    assert reader.call("write_csv", "everything", "/tmp/x.csv") == unknown_download


def test_a_file_that_is_not_a_save_gives_a_message_without_its_content(tmp_path: Path) -> None:
    path = tmp_path / "Alex Example notes.fm"
    path.write_bytes(b"Northbridge FC secret plans " * 100)
    result = reader.call("open_save", str(path))
    assert set(result) == {"error", "kind"}
    assert result["kind"] == "NotAFmSaveError"
    assert "not a Football Manager save" in result["error"]
    assert "Northbridge" not in result["error"] and "Alex" not in result["error"]


@pytest.mark.parametrize(
    ("error", "words"),
    [
        (fmsave.UnsupportedGameError("Alex Example"), "cannot read yet"),
        (fmsave.CorruptSaveError("Alex Example"), "please report it"),
        (fmsave.SaveChangedError("Alex Example"), "changed while"),
        (fmsave.ReaderCheckError("Alex Example"), "ReaderCheckError"),
        (MemoryError(), "out of memory"),
        (ValueError("Alex Example"), "ValueError"),
    ],
)
def test_errors_map_to_messages_that_never_echo_their_text(error: Exception, words: str) -> None:
    message = reader.friendly_error(error)
    assert words in message
    assert "Alex" not in message


def test_the_page_allows_only_the_hosts_it_needs() -> None:
    page = (APP_FOLDER / "index.html").read_text(encoding="utf-8")
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', page)
    assert policy is not None
    hosts = set(re.findall(r"https://([a-z.]+)", policy.group(1)))
    assert hosts == {
        "cdn.jsdelivr.net",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "pypi.org",
        "files.pythonhosted.org",
    }
    scripts = "".join(path.read_text(encoding="utf-8") for path in APP_FOLDER.glob("*.js"))
    assert set(re.findall(r"https://([a-z.]+)", scripts)) == {"cdn.jsdelivr.net"}


def test_money_and_uids_cross_as_float64(opened: dict[str, Any]) -> None:
    numbers = opened["players"]["numbers"]
    count = opened["players"]["count"]
    for name in ("uid", "club_uid", "transfer_value", "contract_wage"):
        assert len(numbers[name]) == 8 * count, name


def test_opening_a_save_drops_what_the_last_one_left(career_save_path: Path) -> None:
    reader.open_save(str(career_save_path))
    reader.read_players()
    reader.read_stats()
    reader.open_save(str(career_save_path))
    assert {"players", "stats", "stats_by_player", "order"}.isdisjoint(reader._state)
    reader.close_save()
    reader._state.clear()


def test_reader_check_warnings_reach_the_page_with_decoded_rows(
    career_save_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fmsave import GateResult

    def failing_player_checks(*_args: object) -> tuple[GateResult, ...]:
        return (GateResult("players_minimum", 4, 5_000, None, False, True),)

    def failing_stats_checks(*_args: object) -> tuple[GateResult, ...]:
        return (GateResult("season_stats_minutes_in_range", 0.5, 1, None, False, True),)

    monkeypatch.setattr("fmsave._checks.evaluate_players", failing_player_checks)
    monkeypatch.setattr("fmsave._checks.evaluate_season_stats", failing_stats_checks)
    reader.open_save(str(career_save_path))
    try:
        players = reader.read_players()
        assert players["count"] == 4
        (notice,) = players["warnings"]
        assert "players failed checks: advisory: players_minimum" in notice
        stats = reader.read_stats()
        assert stats["kind"] == "overall"
        (notice,) = stats["warnings"]
        assert "season_stats_minutes_in_range" in notice
    finally:
        reader.close_save()
        reader._state.clear()


def test_a_file_that_fails_to_open_keeps_the_last_save(
    opened: dict[str, Any], tmp_path: Path
) -> None:
    """The page keeps showing the last save when another file fails, so the reader keeps it too."""
    del opened
    reader.read_stats()
    not_a_save = tmp_path / "notes.fm"
    not_a_save.write_bytes(b"not a save " * 100)
    assert set(reader.call("open_save", str(not_a_save))) == {"error", "kind"}
    assert set(reader.call("player_detail", PLAYER_A_UID)) == {"ok"}
    assert set(reader.call("stats_columns", "league")) == {"ok"}
    assert set(reader.call("write_csv", "squad", str(tmp_path / "squad.csv"))) == {"ok"}


def test_a_save_without_a_managed_club_has_no_squad_download(
    opened: dict[str, Any], tmp_path: Path
) -> None:
    del opened
    reader._state["club_uid"] = None
    result = reader.call("write_csv", "squad", str(tmp_path / "squad.csv"))
    assert result["error"] == "This save has no managed club, so there is no squad to download."
    assert not (tmp_path / "squad.csv").exists()


def test_combined_rows_add_counts_and_weight_the_rating(career_save_path: Path) -> None:
    with fmsave.open(career_save_path) as career_save:
        rows = [
            r
            for r in career_save.player_season_stats()
            if r.player_uid == PLAYER_A_UID and r.kind == "league"
        ]
    total = reader.combined(rows)
    assert total.minutes == sum(r.minutes for r in rows)
    assert total.goals == sum(r.goals for r in rows)
    assert total.team_id is None and total.club_uid is None
    rated = [(r.average_rating, r.rated_appearances) for r in rows if r.average_rating]
    if rated:
        expected = sum(a * n for a, n in rated) / sum(n for _, n in rated)
        assert total.average_rating == pytest.approx(expected)
    assert reader.combined(rows[:1]) is rows[0]


def test_a_read_error_from_disk_gets_a_message_about_the_save_changing() -> None:
    assert "saved over it" in reader.friendly_error(OSError(29, "I/O error"))


@pytest.mark.parametrize("known", [True, False])
def test_fm27_reader_opens_normally_and_reports_coverage(tmp_path: Path, known: bool) -> None:
    from tests.test_fm27_experimental import BUILD, UNREGISTERED_BUILD, fm27_fragment

    build = BUILD if known else UNREGISTERED_BUILD

    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        meta = reader.open_save(str(fm27_fragment(tmp_path, build=build)))
    try:
        assert meta["game"] == "FM27"
        assert meta["build"].startswith("27.")
        note = "Money is in stored units. Wages are weekly."
        assert meta["coverage_note"] == (
            note if known else f"FM27 build {build} is unverified. {note}"
        )
    finally:
        reader.close_save()
        reader._state.clear()


def test_optional_failure_does_not_close_save_before_stats(opened: dict[str, Any]) -> None:
    del opened
    assert "error" in reader.call("stats_columns", "invalid")
    assert "ok" in reader.call("read_stats")


def test_staff_columns_and_capability_reach_browser(opened: dict[str, Any]) -> None:
    result = reader.call("read_staff")
    assert "ok" in result
    staff = result["ok"]
    assert staff["capability"] == "candidates"
    assert len(staff["rows"]) == staff["count"]
    assert len(staff["numbers"]["uid"]) == staff["count"] * 8
    assert len(staff["text"]["employment"]) == staff["count"]
    assert "save" in reader._state
    assert "ok" in reader.call("read_stats")


def test_failed_players_restore_previous_details_and_exports(
    opened: dict[str, Any],
    career_save_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del opened
    reader.read_stats()
    previous = reader._state["players"]
    reader.open_save(str(career_save_path))
    real_pack = reader._pack

    def fail_on_narrow_column(values: Iterator[object], code: str) -> bytes:
        if code == "f":
            raise ValueError("private")
        return real_pack(values, code)

    monkeypatch.setattr(reader, "_pack", fail_on_narrow_column)
    result = reader.call("read_players")
    assert result["kind"] == "ValueError"
    assert reader._state["players"] is previous
    assert "ok" in reader.call("player_detail", PLAYER_A_UID)
    assert "ok" in reader.call("write_csv", "players", str(tmp_path / "prior.csv"))


def test_released_reader_fallback_is_distinct_from_no_free_agents(
    opened: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del opened
    monkeypatch.delattr(fmsave.Save, "staff_candidates")
    result = reader.read_staff()
    assert result["capability"] == "employed_only"
    assert result["count"] > 0
    assert "unavailable" in result["coverage_note"]
    assert all(row["employment"] == "employed" for row in result["rows"])
    assert STAFF_LISTED_ONLY_UID not in {row["uid"] for row in result["rows"]}


def test_staff_failure_still_allows_stats(
    opened: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del opened

    def fail(_: object) -> object:
        raise fmsave.UnsupportedGameError("private text")

    monkeypatch.setattr(fmsave.Save, "staff_candidates", fail)
    assert "error" in reader.call("read_staff")
    assert "ok" in reader.call("read_stats")


def test_released_fallback_excludes_future_and_expired_terms(
    opened: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del opened
    original = next(
        row
        for row in reader._state["save"].staff()
        if row.has_contract and not row.is_human_manager
    )
    future = dataclasses.replace(original, contract_start=date(2200, 1, 1))
    expired = dataclasses.replace(original, contract_end=date(1900, 1, 1))
    monkeypatch.delattr(fmsave.Save, "staff_candidates")
    monkeypatch.setattr(fmsave.Save, "staff", lambda _: [future, expired])
    assert reader.read_staff()["count"] == 0


def test_unknown_fm27_build_does_not_get_verified_rating_badges(
    opened: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del opened
    original = reader._state["save"]
    proxy = SimpleNamespace(
        info=dataclasses.replace(original.info, game="FM27", known_build=False),
        staff_candidates=original.staff_candidates,
        close=original.close,
    )
    monkeypatch.setitem(reader._state, "save", proxy)
    assert reader.read_staff()["ratings_status"] == "unconfirmed"


def test_scouting_columns_match_the_scorer_in_player_order(opened: dict[str, Any]) -> None:
    assert opened["players"]["scouting"] is True
    players = reader._state["players"]
    columns = reader.scouting_columns("CB")
    for mode in ("full", "visible"):
        expected = [fmsave.scouting_score(player, "CB", model=mode) for player in players]
        assert len(columns[f"scouting_score_{mode}"]) == 8 * len(players)
        for value, wanted in zip(
            unpack(columns[f"scouting_score_{mode}"], "d"), expected, strict=True
        ):
            if wanted is None:
                assert math.isnan(value)
            else:
                assert value == wanted
