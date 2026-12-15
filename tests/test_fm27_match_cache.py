"""Fictional owned FM27 cache declarations, never fabricated match output."""

from __future__ import annotations

import dataclasses
import pickle
import struct
from datetime import date

import pytest

import fmsave.readers.matches as matches_module
from fmsave import Table
from fmsave._checks import PLAYER_MATCH_STATS_READER, _unsuccessful_validation
from fmsave._errors import IncompleteMatchHistoryError, UnsupportedGameError
from fmsave._frozen import FrozenMapping
from fmsave._layouts import MatchRecordLayout
from fmsave._layouts.fm26_26_3_2 import MATCH_RECORDS
from fmsave._layouts.fm27_27_0_0 import MATCH_RECORDS as FM27_MATCH_RECORDS
from fmsave._layouts.fm27_27_1_1 import BUILD as FM27_27_1_1_BUILD
from fmsave.models.matches import PlayerMatchStats
from fmsave.readers.match_cache import MatchCacheWalker
from fmsave.readers.matches import (
    build_player_match_stats,
    find_match_record_layout,
    locate_match_records,
)
from tests.fixtures.game_db import match_list_bytes, match_record_bytes
from tests.helpers.export_asserts import assert_matches_json_normalize
from tests.test_player_match_stats import (
    EXAMPLE_CLUB_INDEX,
    EXAMPLE_STAGE_INDEX,
    NO_PLAYERS,
    synthetic_player_records,
)

ABILITY = 30
NULL_DATE = b"\x01\x00\x6c\x07"
VALID_DATE = struct.pack("<HH", 100, 2032)


def fm27_layout() -> MatchRecordLayout:
    assert MATCH_RECORDS.cache_layout is not None
    cache = dataclasses.replace(
        MATCH_RECORDS.cache_layout,
        header_marker=b"\x0c\x07",
        reference_bytes=15,
        medical_row_bytes=33,
        nullable_suffix_bytes=(43, 60, 70, 14, 18),
        nullable_prefix_second_marker=b"\x01\x03",
        medical_row_lead_byte=3,
        nullable_suffix_first_marker=b"\x01\x04",
        nullable_suffix_first_date_offset=38,
    )
    return dataclasses.replace(MATCH_RECORDS, cache_layout=cache, nonempty_supported=False)


def fm27_prefix(*, typed_second: bool = False) -> bytes:
    # Deliberately independently sized bytes, not generated from the production layout.
    second = b"\x01\x03" + bytes(3) + VALID_DATE + bytes(3) if typed_second else b"\x00"
    return (
        bytes(159)
        + struct.pack("<I", 3)
        + b"\x0b\x07\x04"
        + b"\x93\x42\x17\x08\x0c\x07"
        + bytes(9)
        + b"\x00\x00"
        + struct.pack("<IHH", 2, 42, 65535)
        + b"\x00"
        + second
        + b"\x00"
        + b"\x02"
        + b"\x7b" * 31
        + NULL_DATE
        + b"\x00"
        + VALID_DATE
        + NULL_DATE
        + b"\x24\x35"
        + struct.pack("<I", 0)
        + b"\x19" * 12
        + b"\x00"
    )


def fm27_predecessor(
    *, medical: bool = False, typed_suffix: bool = False, dated_child: bytes | None = None
) -> bytes:
    row = bytearray(b"\x78" * 33)
    row[0] = 3
    row[3] = 0
    row[4:8] = VALID_DATE
    medical_part = b"\x01" + bytes(row) if medical else b"\x00"
    suffix = bytearray(b"\x01\x04" + b"\x67" * 41)
    suffix[38:42] = VALID_DATE
    suffix[42] = 0
    suffix_part = bytes(suffix) + bytes(4) if typed_suffix else bytes(5)
    dated_part = b"\x00" if dated_child is None else b"\x01" + dated_child + b"\xff\x00"
    return b"\x01" + medical_part + dated_part + suffix_part


@pytest.mark.parametrize(
    "declaration,state",
    [
        (b"\x00", "containing_null"),
        (fm27_predecessor() + b"\x00", "null"),
        (fm27_predecessor(medical=True, typed_suffix=True) + b"\x01\x00", "empty"),
    ],
    ids=("containing-null", "null", "explicit-empty"),
)
def test_absence_only_mode_requires_owned_declarations(declaration: bytes, state: str) -> None:
    data = fm27_prefix(typed_second=True) + declaration
    located = locate_match_records(
        data, synthetic_player_records((ABILITY,)), fm27_layout(), date(2032, 5, 1)
    )
    assert not located
    assert located.lists_found == located.lists_decoded == 0
    assert located.history_declarations is not None
    assert getattr(located.history_declarations, state) == 1
    assert located.history_declarations.unknown == 0


@pytest.mark.parametrize("declaration", [b"\x02", b"\x01", fm27_predecessor() + b"\x01\x01"])
def test_unknown_or_nonempty_does_not_reach_match_row_parser(
    declaration: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*_args: object) -> None:
        raise AssertionError("unproven FM27 match row parser must not run")

    monkeypatch.setattr(matches_module, "_read_match_record", forbidden)
    data = fm27_prefix() + declaration
    with pytest.raises(UnsupportedGameError):
        locate_match_records(
            data, synthetic_player_records((ABILITY,)), fm27_layout(), date(2032, 5, 1)
        )


@pytest.mark.parametrize("damage", ["header", "medical", "truncated", "shifted", "all-zero"])
def test_invalid_owned_grammar_never_establishes_absence(damage: str) -> None:
    prefix = fm27_prefix()
    data = bytearray(prefix + fm27_predecessor(medical=True) + b"\x00")
    ability = ABILITY
    if damage == "header":
        data[159 + 4 + 3 + 4] ^= 0xFF
    elif damage == "medical":
        data[len(prefix) + 2] = 2
    elif damage == "truncated":
        del data[len(prefix) :]
    elif damage == "shifted":
        ability += 1
    else:
        data[:] = bytes(len(data))
    with pytest.raises(UnsupportedGameError):
        locate_match_records(
            bytes(data), synthetic_player_records((ability,)), fm27_layout(), date(2032, 5, 1)
        )


def test_empty_declaration_with_complete_undeclared_child_fails_closed() -> None:
    record = match_record_bytes(
        day_of_year=100, year=2032, opponent_team_id=100, competition_id=12, played=False
    )
    child = match_list_bytes(record, team_id=100)[2:]
    data = fm27_prefix() + fm27_predecessor() + b"\x01\x00" + child
    with pytest.raises(UnsupportedGameError):
        locate_match_records(
            data, synthetic_player_records((ABILITY,)), fm27_layout(), date(2032, 5, 1)
        )


def test_absence_only_mode_rejects_missing_layout_or_population() -> None:
    for layout, offsets in (
        (dataclasses.replace(fm27_layout(), cache_layout=None), (ABILITY,)),
        (fm27_layout(), ()),
    ):
        with pytest.raises(UnsupportedGameError):
            locate_match_records(
                fm27_prefix() + b"\x00", synthetic_player_records(offsets), layout, date(2032, 5, 1)
            )


def test_new_typed_markers_do_not_silently_fit_the_fm26_cache_walk() -> None:
    assert MATCH_RECORDS.cache_layout is not None
    data = (
        fm27_prefix(typed_second=True) + fm27_predecessor(medical=True, typed_suffix=True) + b"\x00"
    )
    assert (
        MatchCacheWalker(MATCH_RECORDS.cache_layout).locate(data, ABILITY, len(data)).state
        == "unknown"
    )


def declared_layout() -> MatchRecordLayout:
    return dataclasses.replace(
        fm27_layout(), nonempty_supported=True, declared_histories_required=True
    )


def played_record(**fields: int) -> bytes:
    return match_record_bytes(
        day_of_year=100,
        year=2032,
        opponent_team_id=100,
        competition_id=12,
        played=True,
        **fields,
    )


def test_declared_mode_reads_a_populated_history_its_declaration_names() -> None:
    records = played_record(goals=2, minutes=90) + match_record_bytes(
        day_of_year=104, year=2032, opponent_team_id=101, competition_id=12, played=False
    )
    data = fm27_prefix() + fm27_predecessor() + match_list_bytes(records, team_id=100)
    located = locate_match_records(
        data, synthetic_player_records((ABILITY,)), declared_layout(), date(2032, 5, 1)
    )
    assert [(row.goals, row.has_stats) for row in located[0]] == [(2, True), (None, False)]
    assert located.lists_found == located.lists_decoded == 1
    assert located.history_declarations is not None
    assert located.history_declarations.nonempty == 1
    assert located.history_declarations.unknown == 0


@pytest.mark.parametrize("build", [FM27_27_1_1_BUILD, "27.2.0+2531741", "27.2.1+2536568"])
def test_fm27_match_positions_export_labels_and_raw_masks(build: str) -> None:
    positions = {
        1: "goalkeeper",
        4: "defender_right",
        8: "defender_left",
        16: "defender_centre",
        32: "wing_back_right",
        64: "wing_back_left",
        128: "defensive_midfielder",
        256: "midfielder_right",
        512: "midfielder_left",
        1024: "midfielder_centre",
        2048: "attacking_midfielder_right",
        4096: "attacking_midfielder_left",
        8192: "attacking_midfielder_centre",
        16384: "striker_centre",
    }
    unnamed_masks = (0, 2, 32768, 5)
    masks = (*positions, *unnamed_masks)
    history = b"".join(played_record(position_mask=mask) for mask in masks) + match_record_bytes(
        day_of_year=104, year=2032, opponent_team_id=101, competition_id=12, played=False
    )
    data = fm27_prefix() + fm27_predecessor() + match_list_bytes(history, team_id=100)
    players = synthetic_player_records((ABILITY,))
    layout = find_match_record_layout(4000, build)
    located = locate_match_records(data, players, layout, date(2032, 5, 1))
    rows, _stats = build_player_match_stats(
        located, players, NO_PLAYERS, EXAMPLE_CLUB_INDEX, EXAMPLE_STAGE_INDEX, layout
    )
    table = Table(rows, PlayerMatchStats)
    columns = table.to_columns()
    assert columns["position"] == [*positions.values(), *(["unknown"] * len(unnamed_masks)), None]
    assert columns["position_code"] == [*masks, None]
    for row, mask in zip(rows[: len(positions)], positions, strict=True):
        assert row.position is not None
        assert row.position.label.value == mask.bit_length() - 1
    assert_matches_json_normalize(list(table), PlayerMatchStats)


@pytest.mark.parametrize("build", [FM27_27_1_1_BUILD, "27.2.0+2531741", "27.2.1+2536568"])
def test_fm27_match_position_labels_require_the_observed_schema(build: str) -> None:
    with pytest.warns(UserWarning, match="schema"):
        layout = find_match_record_layout(4001, build)
    assert layout.position_bits == ((0, "GOALKEEPER"),)
    assert layout.declared_histories_required


@pytest.mark.parametrize(
    "build", ["27.0.0+2486695", "27.1.0+2505117", "27.1.1+3000001", "27.2.1+3000001"]
)
def test_fm27_match_position_labels_require_the_observed_build(build: str) -> None:
    assert find_match_record_layout(4000, build).position_bits == ((0, "GOALKEEPER"),)


def test_ambiguous_match_histories_do_not_count_toward_declared_coverage() -> None:
    history = fm27_prefix() + fm27_predecessor() + match_list_bytes(played_record(), team_id=100)
    first = history + bytes(64)
    second = history + bytes(64)
    data = first + second + history
    records = dataclasses.replace(
        synthetic_player_records((ABILITY, len(first) + ABILITY, len(first + second) + ABILITY)),
        ambiguous_positions=frozenset({1, 2}),
    )
    located = locate_match_records(data, records, declared_layout(), date(2032, 5, 1))
    assert list(located) == [0]
    assert located.lists_found == located.lists_decoded == 1
    assert located.history_declarations is not None
    assert located.history_declarations.slots == located.history_declarations.nonempty == 1


def test_declared_mode_reads_a_proven_empty_save_as_no_rows() -> None:
    data = fm27_prefix() + fm27_predecessor() + b"\x00"
    located = locate_match_records(
        data, synthetic_player_records((ABILITY,)), declared_layout(), date(2032, 5, 1)
    )
    assert not located
    assert located.history_declarations is not None
    assert located.history_declarations.null == 1


@pytest.mark.parametrize(
    "kind,truncated",
    [(35, False), (35, True), (36, False)],
    ids=("supported-type", "truncated", "unknown-type"),
)
def test_fm27_history_after_dated_child(kind: int, truncated: bool) -> None:
    child = bytes(9) + VALID_DATE + bytes((5, kind)) + b"\x61" * 6
    if truncated:
        child = child[:-1]
    first = (
        fm27_prefix() + fm27_predecessor(typed_suffix=True, dated_child=child) + b"\x00" + bytes(64)
    )
    second = (
        fm27_prefix() + fm27_predecessor() + match_list_bytes(played_record(goals=2), team_id=100)
    )
    data = first + second
    players = synthetic_player_records((ABILITY, len(first) + ABILITY))
    clock = date(2032, 5, 1)
    if kind != 35 or truncated:
        with pytest.raises(UnsupportedGameError, match="declaration"):
            locate_match_records(data, players, FM27_MATCH_RECORDS, clock)
        return

    located = locate_match_records(data, players, FM27_MATCH_RECORDS, clock)
    assert located.history_declarations is not None
    assert located.history_declarations.null == located.history_declarations.nonempty == 1
    assert located.lists_found == located.lists_decoded == 1
    assert [row.goals for row in located[1]] == [2]


@pytest.mark.parametrize(
    "damage", ["short-list", "undeclared-list", "unknown-declaration", "unknown-without-a-list"]
)
def test_declared_mode_fails_closed_when_declarations_and_lists_disagree(damage: str) -> None:
    child = match_list_bytes(played_record(), team_id=100)
    if damage == "short-list":
        # The declaration names a populated history whose list claims a record it lacks.
        listed = bytearray(child)
        struct.pack_into("<I", listed, 8, 2)
        declaration = bytes(listed)
    elif damage == "undeclared-list":
        # A null declaration, then a complete list no declaration names.
        declaration = b"\x00" + child
    elif damage == "unknown-declaration":
        declaration = b"\x02" + child
    else:
        # Only the unknown declaration itself fails this one: no list follows to disagree.
        declaration = b"\x02"
    data = fm27_prefix() + fm27_predecessor() + declaration
    with pytest.raises(UnsupportedGameError, match="declaration") as failure:
        locate_match_records(
            data, synthetic_player_records((ABILITY,)), declared_layout(), date(2032, 5, 1)
        )
    assert isinstance(failure.value, IncompleteMatchHistoryError)
    assert isinstance(failure.value.counts, FrozenMapping)
    failure.value.add_note("Check the match history declaration")
    restored = pickle.loads(pickle.dumps(failure.value))
    assert isinstance(restored, IncompleteMatchHistoryError)
    assert restored.args == failure.value.args
    assert restored.__notes__ == failure.value.__notes__
    assert isinstance(restored.counts, FrozenMapping)
    assert restored.counts == failure.value.counts
    report = _unsuccessful_validation(PLAYER_MATCH_STATS_READER, restored)
    assert report.status == "error"
    assert report.record_count is None
    assert report.reason is not None
    assert report.anomalies["history_unknown"] == int(damage.startswith("unknown"))
    assert report.anomalies["history_nonempty"] == int(damage == "short-list")
    assert report.anomalies["history_parents_missing"] == int(damage == "short-list")
    assert report.anomalies["history_parents_undeclared"] == int(
        damage in {"undeclared-list", "unknown-declaration"}
    )
    failure.value.args += ("Additional context",)
    assert pickle.loads(pickle.dumps(failure.value)).args == failure.value.args


def test_declared_mode_rejects_a_save_without_players() -> None:
    with pytest.raises(UnsupportedGameError, match="declaration"):
        locate_match_records(
            fm27_prefix() + b"\x00",
            synthetic_player_records(()),
            declared_layout(),
            date(2032, 5, 1),
        )


def test_default_layout_keeps_reading_lists_without_declarations() -> None:
    data = bytes(40) + match_list_bytes(played_record(), team_id=100)
    located = locate_match_records(
        data, synthetic_player_records((ABILITY,)), MATCH_RECORDS, date(2032, 5, 1)
    )
    assert len(located[0]) == 1
