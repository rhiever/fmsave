"""FM27 player, contract, and suspension reads with and without strict validation."""

from __future__ import annotations

import struct
import warnings
from pathlib import Path

import pytest

import fmsave
from fmsave import _checks
from fmsave._checks import GateResult, ReaderCheck
from fmsave._frozen import FrozenMapping
from fmsave._layouts import GateBounds
from fmsave._layouts.fm27_27_1_1 import BUILD as LATEST_FM27_BUILD
from fmsave._reader_stats import PlayerStats
from fmsave.export import record_to_dict
from fmsave.readers import players as player_reader
from tests.fixtures.career import career_fragment, player_bytes
from tests.fixtures.container import SectionFrame, packed_date
from tests.fixtures.game_db import name_pools_bytes, suspension_entry_bytes
from tests.test_fm27_club_table import club_body
from tests.test_fm27_experimental import BUILD, UNREGISTERED_BUILD, fm27_fragment
from tests.test_fm27_persons import shifted_block


def fm27_player_path(
    tmp_path: Path,
    *,
    birth_year: int = 2004,
    build: str = BUILD,
    with_ban: bool = False,
    game_db_schema: int = 4000,
    extra_sections: tuple[SectionFrame, ...] = (),
    morale_byte: int = 0,
    fatigue_word: int = 0,
    history_selector: int = 0xFFFFFFFF,
    goalkeeper: bool = False,
    player_prefix: bytes = b"",
) -> Path:
    clubs = struct.pack("<IB", 1, 0) + club_body(finance=0) + struct.pack("<III", 0, 6100, 6100)
    person = shifted_block(
        relations=False, birth_year=birth_year, history_selector=history_selector
    )
    ban = (
        suspension_entry_bytes(scope_id=222, issued=packed_date(182, 2032), e7=3, scope_code=1)
        if with_ban
        else b""
    )
    player = player_bytes(
        pindex=100,
        uid=8000,
        team_id=71001,
        current_ability=120,
        potential_ability=150,
        transfer_value_raw=500_000,
        height_cm=180,
        trailing=player_prefix + person + ban,
    )
    morale_index = 26 + 97  # 26-byte fixture header, then the offset in the player record.
    player = player[:morale_index] + bytes([morale_byte]) + player[morale_index + 1 :]
    player = player[:134] + struct.pack("<h", fatigue_word) + player[136:]
    if goalkeeper:
        goalkeeper_rating_index = 26 + 24
        player = (
            player[:goalkeeper_rating_index] + bytes([20]) + player[goalkeeper_rating_index + 1 :]
        )
    data = name_pools_bytes(("Alex",), ("Example",), ()) + clubs + bytes(256) + player
    return fm27_fragment(
        tmp_path,
        game_db=data,
        build=build,
        game_db_schema=game_db_schema,
        extra_sections=extra_sections,
    )


def fm27_player_save(
    tmp_path: Path,
    *,
    birth_year: int = 2004,
    build: str = BUILD,
    strict: bool = False,
    with_ban: bool = False,
) -> fmsave.Save:
    path = fm27_player_path(tmp_path, birth_year=birth_year, build=build, with_ban=with_ban)
    with pytest.warns(fmsave.UnknownBuildWarning, match="FM27"):
        return fmsave.open(path, strict=strict)


def test_fm27_players_carry_the_suspensions_the_search_found(tmp_path: Path) -> None:
    with fm27_player_save(tmp_path) as save:
        rows = save.players()
        assert len(rows) == 1
        assert rows[0].name == "Alex Example"
        assert rows[0].age == 28
        assert rows[0].height_cm == 180
        assert rows[0].ability.current == 120
        assert rows[0].club_uid == 0
        assert rows[0].suspensions == ()
        assert len(save.suspensions()) == 0
        assert len(save.contracts()) == 0


@pytest.mark.parametrize("fatigue", (-413, 0, 725))
def test_fm27_players_export_signed_fatigue(tmp_path: Path, fatigue: int) -> None:
    path = fm27_player_path(tmp_path, fatigue_word=fatigue)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        players = save.players()
        assert players[0].raw_fatigue == fatigue
        assert players.to_columns()["raw_fatigue"] == [fatigue]
        assert players.coverage["raw_fatigue"] == 1.0


def training_block(flags: int, name: bytes = b"") -> bytes:
    empty_date = packed_date(1, 1900)
    return (
        struct.pack("<I", flags)
        + bytes(6)
        + empty_date
        + b"\0"
        + empty_date
        + empty_date
        + b"\xff\0"
        + struct.pack("<I", len(name))
        + name
        + bytes(12)
    )


@pytest.mark.parametrize(("padding", "name"), [(0, b""), (7, b"Example")])
@pytest.mark.parametrize(("flags", "expected"), [(0x10, False), (0x30, True), (0x1060, True)])
def test_fm27_player_exports_weaker_foot_training(
    tmp_path: Path, padding: int, name: bytes, flags: int, expected: bool
) -> None:
    path = fm27_player_path(tmp_path, player_prefix=bytes(padding) + training_block(flags, name))
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        players = save.players()
        assert players[0].weaker_foot_training is expected
        assert record_to_dict(players[0], json_ready=True)["weaker_foot_training"] is expected
        assert players.to_columns()["weaker_foot_training"] == [expected]
        assert players.coverage["weaker_foot_training"] == 1.0


@pytest.mark.parametrize(
    "prefix",
    [
        b"",
        training_block(0x20)[:15] + struct.pack("<I", 2**32 - 1) + bytes(12),
        training_block(0x20, b"\xff"),
        training_block(0x10) + training_block(0x20),
    ],
)
def test_fm27_player_leaves_unreadable_weaker_foot_training_unknown(
    tmp_path: Path, prefix: bytes
) -> None:
    path = fm27_player_path(tmp_path, player_prefix=prefix)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        assert save.players()[0].weaker_foot_training is None
        assert save.players().coverage["weaker_foot_training"] == 0.0


@pytest.mark.parametrize(
    ("build", "code", "expected"),
    [
        (LATEST_FM27_BUILD, 0, "half"),
        (LATEST_FM27_BUILD, 1, "normal"),
        (LATEST_FM27_BUILD, 2, "double"),
        (LATEST_FM27_BUILD, 3, None),
        (LATEST_FM27_BUILD, 0xFE, None),
        (LATEST_FM27_BUILD, 0xFF, "automatic"),
        ("27.2.0+2531741", 2, "double"),
        ("27.2.0+2531741", 3, None),
        ("27.2.1+2536568", 2, "double"),
        ("27.2.1+2536568", 0xFF, "automatic"),
        ("27.2.1+2536568", 3, None),
        (BUILD, 2, None),
        (UNREGISTERED_BUILD, 2, None),
    ],
)
def test_fm27_player_exports_observed_individual_training_intensity(
    tmp_path: Path, build: str, code: int, expected: str | None
) -> None:
    prefix = bytes(19) + bytes((code,)) + bytes(4) + training_block(0x20, b"Example")
    path = fm27_player_path(tmp_path, build=build, player_prefix=prefix)
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path)
    with save:
        players = save.players()
        assert players[0].individual_training_intensity == expected
        assert players[0].weaker_foot_training is True
        assert (
            record_to_dict(players[0], json_ready=True)["individual_training_intensity"] == expected
        )
        assert players.to_columns()["individual_training_intensity"] == [expected]
        assert players.coverage["individual_training_intensity"] == float(expected is not None)
        report = fmsave.validate_save(save)
        status = "verified" if expected is not None else "unconfirmed"
        assert report.field_statuses["Player.individual_training_intensity"] == status


@pytest.mark.parametrize(
    "prefix",
    [
        bytes((2,)) + bytes(4),
        bytes((2,)) + bytes(4) + training_block(0x20, b"\xff"),
        bytes((2,)) + bytes(4) + training_block(0x20) + training_block(0x10),
    ],
)
def test_fm27_player_intensity_requires_a_unique_training_trailer(
    tmp_path: Path, prefix: bytes
) -> None:
    path = fm27_player_path(tmp_path, build=LATEST_FM27_BUILD, player_prefix=prefix)
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path)
    with save:
        assert save.players()[0].individual_training_intensity is None


def test_fm27_player_intensity_does_not_use_a_byte_in_the_fixed_record() -> None:
    fixed_prefix = bytes((2,)) + bytes(4)
    data = fixed_prefix + training_block(0x20)
    assert player_reader._individual_training(
        data, len(fixed_prefix), len(data), has_verified_intensity=True
    ) == (True, None)


@pytest.mark.parametrize(
    ("build", "prefix", "status"),
    [
        (BUILD, training_block(0x20), "unconfirmed"),
        (LATEST_FM27_BUILD, training_block(0x20), "verified"),
        (LATEST_FM27_BUILD, b"", "unconfirmed"),
    ],
)
def test_fm27_training_validation_reports_only_verified_coverage(
    tmp_path: Path, build: str, prefix: bytes, status: str
) -> None:
    path = fm27_player_path(tmp_path, build=build, player_prefix=prefix)
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path)
    with save:
        assert fmsave.validate_save(save).field_statuses["Player.weaker_foot_training"] == status


@pytest.mark.parametrize(
    ("morale_byte", "label"),
    [
        (0, "unknown"),
        (2, "extremely_poor"),
        (3, "very_poor"),
        (4, "poor"),
        (5, "quite_poor"),
        (6, "fairly_poor"),
        (7, "slightly_poor"),
        (8, "fair"),
        (9, "fairly_okay"),
        (10, "okay"),
        (11, "fairly_good"),
        (12, "quite_good"),
        (13, "good"),
        (14, "really_good"),
        (15, "very_good"),
        (16, "extremely_good"),
        (17, "excellent"),
        (18, "superb"),
        (19, "exceptional"),
        (20, "perfect"),
        (42, "unknown"),
        (244, "unknown"),
    ],
)
def test_fm27_player_exports_morale_label_and_original_byte(
    tmp_path: Path, morale_byte: int, label: str
) -> None:
    path = fm27_player_path(tmp_path, build=UNREGISTERED_BUILD, morale_byte=morale_byte)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        players = save.players()
        assert players[0].raw_morale == morale_byte
        assert players[0].morale == label
        assert record_to_dict(players[0], json_ready=True)["morale"] == label
        columns = players.to_columns()
        assert columns["raw_morale"] == [morale_byte]
        assert columns["morale"] == [label]
        scouting_columns = fmsave.scout_players(players, "CB").to_columns()
        assert scouting_columns["raw_morale"] == [morale_byte]
        assert scouting_columns["morale"] == [label]
        report = fmsave.validate_save(save)
        assert report.field_statuses["Player.raw_morale"] == "verified"
        assert report.field_statuses["Player.morale"] == "verified"
    assert fmsave.field_status(fmsave.Player, "raw_morale") == "unconfirmed"
    assert fmsave.field_status(fmsave.Player, "morale") == "unconfirmed"


def test_fm26_player_has_no_morale_value(tmp_path: Path) -> None:
    path = career_fragment().write(tmp_path / "example.bin")
    with fmsave.open(path) as save:
        assert len(save.players()) > 0
        assert all(player.raw_morale is None for player in save.players())
        assert all(player.morale is None for player in save.players())
        assert all(label is None for label in save.players().to_columns()["morale"])


def failing_suspension_check(*_args: object) -> ReaderCheck:
    gate = GateResult("suspension_entries_minimum", 0, 1, None, passed=False, applied=True)
    return ReaderCheck("suspensions", 0, (gate,), FrozenMapping({}))


@pytest.mark.parametrize("first_reader", ["players", "contracts", "suspensions"])
def test_strict_fm27_advisory_suspension_check_preserves_all_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_reader: str
) -> None:
    monkeypatch.setattr(_checks, "check_suspensions", failing_suspension_check)
    with fm27_player_save(tmp_path, strict=True, with_ban=True) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="suspension_entries_minimum"):
            getattr(save, first_reader)()
        rows = save.players()
        assert len(rows) == 1
        assert rows[0].suspensions is not None
        assert len(rows[0].suspensions) == 1
        assert record_to_dict(rows[0], json_ready=True)["suspensions"] is not None
        assert rows.coverage["suspensions"] == 1.0
        assert len(save.contracts()) == 0
        assert len(save.suspensions()) == 1


def test_fm27_suspension_check_that_passes_is_kept_for_validation(tmp_path: Path) -> None:
    with fm27_player_save(tmp_path) as save:
        save.players()
        report = fmsave.validate_save(save)

    (suspensions,) = [reader for reader in report.readers if reader.reader == "suspensions"]
    assert suspensions.status == "ok"
    assert "suspension_entries_minimum" in [gate.name for gate in suspensions.gates]


def failing_player_check(*_args: object, **_kwargs: object) -> ReaderCheck:
    gate = GateResult("relation_sentinel", 0, 1, None, passed=False, applied=True)
    return ReaderCheck("players", 0, (gate,), FrozenMapping({}))


@pytest.mark.parametrize("reader", ["players", "contracts", "suspensions"])
def test_fm27_failed_player_check_stops_all_three_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    monkeypatch.setattr(_checks, "check_players", failing_player_check)
    with (
        fm27_player_save(tmp_path, strict=True) as save,
        pytest.raises(fmsave.ReaderCheckError, match="relation_sentinel"),
    ):
        getattr(save, reader)()


@pytest.mark.parametrize("build", [BUILD, UNREGISTERED_BUILD])
def test_fm27_default_returns_players_after_a_failed_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build: str
) -> None:
    monkeypatch.setattr(_checks, "check_players", failing_player_check)
    with fm27_player_save(tmp_path, build=build) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="relation_sentinel"):
            players = save.players()
        assert len(players) == 1
        assert save.players() is players


def test_fm27_default_returns_decoded_suspensions_after_a_failed_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_checks, "check_suspensions", failing_suspension_check)
    with fm27_player_save(tmp_path, with_ban=True) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="suspension_entries_minimum"):
            suspensions = save.suspensions()
        assert len(suspensions) == 1
        player = save.players()[0]
        assert player.suspensions is not None
        assert len(player.suspensions) == 1
        assert suspensions[0].player_uid == player.uid


@pytest.fixture
def apply_age_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    evaluate_players = _checks.evaluate_players

    def evaluate_ages(
        stats: PlayerStats, bounds: GateBounds, _game_db_bytes: int
    ) -> tuple[GateResult, ...]:
        # The fixture holds a real person block but is too small for population checks.
        return tuple(
            gate
            for gate in evaluate_players(stats, bounds, bounds.minimum_applies_from_bytes)
            if gate.name in {"age_median", "aged_in_range"}
        )

    monkeypatch.setattr(_checks, "evaluate_players", evaluate_ages)


def test_fm27_young_players_remain_readable(tmp_path: Path, apply_age_checks: None) -> None:
    with fm27_player_save(tmp_path, birth_year=2015, build=UNREGISTERED_BUILD) as save:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", fmsave.ReaderCheckWarning)
            players = save.players()
            contracts = save.contracts()
        assert len(caught) == 1
        assert caught[0].category is fmsave.ReaderCheckWarning
        assert "age_median=17" in str(caught[0].message)
        assert players[0].age == 17
        assert len(contracts) == 0
        (report,) = [
            reader for reader in fmsave.validate_save(save).readers if reader.reader == "players"
        ]
        assert report.status == "ok"
        assert report.coverage["age"] == 1.0
        (median,) = [gate for gate in report.gates if gate.name == "age_median"]
        assert median.observed == 17
        assert not median.passed
        assert median.to_json_dict()["advisory"] is True


def test_fm27_age_range_is_advisory_even_in_strict_mode(
    tmp_path: Path, apply_age_checks: None
) -> None:
    with fm27_player_save(tmp_path, birth_year=1986, strict=True) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="aged_in_range"):
            players = save.players()
        assert players[0].age == 46
