from __future__ import annotations

import copy
import dataclasses
import pickle
import re
import struct
import subprocess
import sys
import tracemalloc
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import fmsave
import fmsave._context as context_module
from fmsave import Table
from fmsave._container import ContainerIndex
from fmsave._context import CLUB_INDEX_CACHE_KEY
from fmsave._errors import CorruptSaveError, ReaderCheckError
from fmsave._layouts import (
    ContractLayout,
    NamePoolLayout,
    PersonBlockLayout,
    PlayerRecordLayout,
    find_layout,
)
from fmsave._save import PLAYERS_TABLE_CACHE_KEY
from fmsave.models.common import ContractEndSource, TransferValueState
from fmsave.models.players import Attributes, Personality, Player
from fmsave.readers.clubs import find_club_layouts, read_club_index
from fmsave.readers.names import NAME_POOLS_CACHE_KEY, locate_name_pools
from fmsave.readers.player_scan import (
    PLAYER_RECORDS_CACHE_KEY,
    _completeness_pattern,
    _flagged_runs,
    build_header_layout,
    closing_person_header,
    closing_unique_id,
    locate_player_records,
    unordered_person_boundary,
    window_end,
)
from fmsave.readers.players import _tail_layout, build_player_decoder
from tests.fixtures.container import (
    SectionFrame,
    build_container_fragment,
    default_sections,
    packed_date,
    section_body,
)
from tests.fixtures.game_db import (
    NORMAL_STATUS_KIND,
    STUB_STATUS_KIND,
    club_record_bytes,
    game_db_body,
    match_list_bytes,
    name_pools_bytes,
    person_block_bytes,
    player_record_bytes,
    status_record_bytes,
)

FILE_NAME = "career example.fm"
GAME_DB_SCHEMA = 4000

A_RATINGS = (1, 1, 18, 20, 15, 18, 2, 16, 3, 4, 5, 6, 7, 8, 9)
_A_RAW_ATTRIBUTES = [48] * 54
_A_RAW_ATTRIBUTES[0] = 1
_A_RAW_ATTRIBUTES[1] = 2
_A_RAW_ATTRIBUTES[2] = 3
_A_RAW_ATTRIBUTES[3] = 98
_A_RAW_ATTRIBUTES[4] = 100
_A_RAW_ATTRIBUTES[24] = 88
_A_RAW_ATTRIBUTES[25] = 33
A_RAW_ATTRIBUTES = tuple(_A_RAW_ATTRIBUTES)

NORTHBRIDGE_CLUB_UID = 5001
NORTHBRIDGE_TEAM_A = 70001
NORTHBRIDGE_TEAM_B = 70002  # an own slot no player is registered with
ACADEMY_CLUB_UID = 5005
ACADEMY_TEAM_ID = 70011
SOUTHPORT_CLUB_UID = 5002
SOUTHPORT_TEAM_ID = 70003
SOUTHPORT_CLUB = club_record_bytes(
    club_index=1,
    uid=SOUTHPORT_CLUB_UID,
    nation_id=3,
    fa_nation_id=4,
    city_id=78,
    name="Example Southport",
    short_name="Southport",
    team_ids=(SOUTHPORT_TEAM_ID,),
    float_anchor_only=True,
)
SOUTHPORT_STATUS = status_record_bytes(
    ordinal=51,
    club_index=1,
    uid=SOUTHPORT_CLUB_UID,
    kind=STUB_STATUS_KIND,
    last_league_position=5,
    reputation=3000,
)

NORTHBRIDGE_CLUB = club_record_bytes(
    club_index=2,
    uid=NORTHBRIDGE_CLUB_UID,
    nation_id=3,
    fa_nation_id=9,
    city_id=71,
    name="Northbridge FC",
    short_name="Northbridge",
    team_ids=(NORTHBRIDGE_TEAM_A, NORTHBRIDGE_TEAM_B),
    affiliate_team_ids=(ACADEMY_TEAM_ID,),
)
NORTHBRIDGE_STATUS = status_record_bytes(
    ordinal=52,
    club_index=2,
    uid=NORTHBRIDGE_CLUB_UID,
    kind=NORMAL_STATUS_KIND,
    last_league_position=2,
    reputation=6500,
)
ACADEMY_CLUB = club_record_bytes(
    club_index=3,
    uid=ACADEMY_CLUB_UID,
    nation_id=3,
    fa_nation_id=3,
    city_id=72,
    name="Example Academy",
    short_name="Academy",
    team_ids=(ACADEMY_TEAM_ID,),
)
ACADEMY_STATUS = status_record_bytes(
    ordinal=53,
    club_index=3,
    uid=ACADEMY_CLUB_UID,
    kind=NORMAL_STATUS_KIND,
    last_league_position=14,
    reputation=1200,
)

PLAYER_A = {
    "pindex": 11,
    "uid": 900001,
    "current_ability": 140,
    "potential_ability": 165,
    "bucket": 120,
    "home_reputation": 8000,
    "current_reputation": 8200,
    "world_reputation": 7900,
    "team_id": SOUTHPORT_TEAM_ID,
    "ratings": A_RATINGS,
    "raw_attributes": A_RAW_ATTRIBUTES,
    "transfer_value_raw": 4_500_000,
    "join_date": packed_date(60, 2029),
    "sharpness": 7000,
    "condition": 9500,
    "height_cm": 181,
}
PLAYER_B = {
    "pindex": 12,
    "uid": 900002,
    "current_ability": 100,
    "potential_ability": -8,
    "bucket": 90,
    "home_reputation": 5000,
    "current_reputation": 5100,
    "world_reputation": 4900,
    "team_id": 0xFFFFFFFF,
    "ratings": A_RATINGS,
    "raw_attributes": A_RAW_ATTRIBUTES,
    "transfer_value_raw": 0xFFFFFFFF,
    "join_date": packed_date(10, 2028),
    "sharpness": 6000,
    "condition": 8000,
    "height_cm": 175,
}
PLAYER_C = {
    "pindex": 13,
    "uid": 900003,
    "current_ability": 110,
    "potential_ability": 130,
    "bucket": 80,
    "home_reputation": 4000,
    "current_reputation": 4200,
    "world_reputation": 4100,
    "team_id": 99999,
    "ratings": A_RATINGS,
    "raw_attributes": A_RAW_ATTRIBUTES,
    "transfer_value_raw": 300_000_000,
    "join_date": packed_date(20, 2027),
    "sharpness": 5000,
    "condition": 7000,
    "height_cm": 178,
    "marker": packed_date(45, 2010),
}
PLAYER_D = {
    "pindex": 14,
    "uid": 900004,
    "current_ability": 95,
    "potential_ability": 105,
    "bucket": 70,
    "home_reputation": 3000,
    "current_reputation": 3200,
    "world_reputation": 3100,
    "team_id": 0xFFFFFFFF,
    "ratings": A_RATINGS,
    "raw_attributes": A_RAW_ATTRIBUTES,
    "transfer_value_raw": 0,
    "join_date": packed_date(30, 2026),
    "sharpness": 4000,
    "condition": 6000,
    "height_cm": 170,
}
PLAYER_ZERO_CA = {
    "pindex": 15,
    "uid": 900005,
    "current_ability": 0,
    "potential_ability": 100,
    "bucket": 50,
    "home_reputation": 1000,
    "current_reputation": 1100,
    "world_reputation": 1200,
    "team_id": 0xFFFFFFFF,
    "ratings": A_RATINGS,
    "raw_attributes": A_RAW_ATTRIBUTES,
    "transfer_value_raw": 0,
    "join_date": packed_date(1, 2020),
    "sharpness": 1000,
    "condition": 1000,
    "height_cm": 180,
}
REJECT_UID_MISMATCH = {
    "pindex": 16,
    "uid": 900006,
    "current_ability": 100,
    "potential_ability": 100,
    "bucket": 50,
    "home_reputation": 1000,
    "current_reputation": 1100,
    "world_reputation": 1200,
    "team_id": 0xFFFFFFFF,
    "ratings": A_RATINGS,
    "raw_attributes": A_RAW_ATTRIBUTES,
    "transfer_value_raw": 0,
    "join_date": packed_date(1, 2020),
    "sharpness": 1000,
    "condition": 1000,
    "height_cm": 180,
    "doubled_uid": False,
}
STRAY_BLOCK = bytes([5]) * 69

# Distinct raw value per index (1..54): a wrong foot-index splice or attribute reorder
# changes at least one of the assertions in test_attribute_splice_keeps_each_value_in_place.
FOOT_SPLICE_RAW_ATTRIBUTES = tuple(range(1, 55))


def _scaled(raw_value: int) -> int:
    return max(1, (raw_value + 2) // 5)


def player_region_bytes() -> bytes:
    return (
        player_record_bytes(**PLAYER_A)
        + player_record_bytes(**PLAYER_B)
        + player_record_bytes(**PLAYER_C)
        + player_record_bytes(**PLAYER_D)
        + player_record_bytes(**PLAYER_ZERO_CA)
        + player_record_bytes(**REJECT_UID_MISMATCH)
        + STRAY_BLOCK
    )


def example_game_db(*, leading_payload: bytes = b"") -> bytes:
    payload = (
        leading_payload
        + name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_region_bytes()
    )
    return section_body(".dat", GAME_DB_SCHEMA, payload)


CLOCK = date(2031, 3, 1)


def registered_player_layout() -> PlayerRecordLayout:
    return find_layout(PlayerRecordLayout, "game_db", GAME_DB_SCHEMA, "").layout


def registered_name_pool_layout() -> NamePoolLayout:
    return find_layout(NamePoolLayout, "game_db", GAME_DB_SCHEMA, "").layout


def registered_person_layout() -> PersonBlockLayout:
    return find_layout(PersonBlockLayout, "game_db", GAME_DB_SCHEMA, "").layout


def registered_contract_layout() -> ContractLayout:
    return find_layout(ContractLayout, "game_db", GAME_DB_SCHEMA, "").layout


def build_index(game_db: bytes):
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    player_records = locate_player_records(
        game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME
    )
    club_index = read_club_index(game_db, find_club_layouts(GAME_DB_SCHEMA, ""), FILE_NAME)
    return name_pools, player_records, club_index


def decode_all(game_db: bytes, *, require_unique_person: bool = False) -> list[Player]:
    name_pools, player_records, club_index = build_index(game_db)
    decoder = build_player_decoder(
        player_records.layout,
        club_index,
        name_pools,
        CLOCK,
        dataclasses.replace(
            registered_person_layout(), require_unique_candidate=require_unique_person
        ),
        registered_contract_layout(),
        FILE_NAME,
    )
    record_offsets = player_records.record_offsets
    game_db_length = len(game_db)
    last_position = len(record_offsets) - 1
    return [
        decoder.decode(
            game_db,
            record_offset,
            window_end(player_records, position, game_db_length),
            is_last_record=position == last_position,
            suspension_entries=(),
        )[0]
        for position, record_offset in enumerate(record_offsets)
    ]


def by_uid(players: list[Player], uid: int) -> Player:
    for player in players:
        if player.uid == uid:
            return player
    raise AssertionError(f"no decoded player with uid {uid}")


def test_records_are_found_in_offset_order_with_the_right_markerless_count() -> None:
    game_db = example_game_db()
    _, player_records, _ = build_index(game_db)
    assert list(player_records.uids) == [900001, 900002, 900003, 900004, 900005]
    assert player_records.markerless_count == 1
    assert player_records.position_by_pindex[13] == 2
    assert player_records.position_by_uid[900003] == 2


def test_zero_current_ability_with_valid_record_structure_is_decoded() -> None:
    game_db = example_game_db()
    _, player_records, _ = build_index(game_db)
    assert 900005 in player_records.uids
    assert by_uid(decode_all(game_db), 900005).ability.current == 0


def test_doubled_uid_mismatch_is_rejected() -> None:
    game_db = example_game_db()
    _, player_records, _ = build_index(game_db)
    assert 900006 not in player_records.uids


# Ordinary player records carry kind 2 or 3, so an allocated one can carry either (Refs #20).
@pytest.mark.parametrize("object_kind", [2, 3])
@pytest.mark.parametrize("marker", [bytes.fromhex("01006c07"), bytes(4)])
def test_allocated_player_header_with_distinct_identity_word_is_decoded(
    marker: bytes, object_kind: int
) -> None:
    record = player_record_bytes(
        **{
            **PLAYER_A,
            "pindex": 30,
            "uid": 2_000_000_123,
            "identity_word": 810_123,
            "object_kind": object_kind,
            "marker": marker,
        }
    )
    db = example_game_db() + record
    _, records, _ = build_index(db)
    assert 2_000_000_123 in records.uids
    player = by_uid(decode_all(db), 2_000_000_123)
    assert player.ability.current == PLAYER_A["current_ability"]
    assert player.height_cm == PLAYER_A["height_cm"]


@pytest.mark.parametrize(
    "override",
    [
        {"object_kind": 1},
        {"object_kind": 4},
        {"identity_word": 0},
        {"identity_word": 0xFFFFFFFF},
        {"current_ability": 201},
        {"potential_ability": 201},
        {"ratings": (0,) * 15},
        {"raw_attributes": (0,) * 54},
    ],
)
def test_allocated_identity_word_does_not_bypass_player_structure(
    override: dict[str, object],
) -> None:
    record = player_record_bytes(
        **{
            **PLAYER_A,
            "pindex": 30,
            "uid": 2_000_000_123,
            "identity_word": 810_123,
            "object_kind": 2,
            **override,
        }
    )
    _, records, _ = build_index(example_game_db() + record)
    assert 2_000_000_123 not in records.uids


def test_stray_block_with_no_valid_uid_is_rejected() -> None:
    game_db = example_game_db()
    _, player_records, _ = build_index(game_db)
    # Distinct from the offset-order test: the stray block must not shift a later record's
    # position or get inserted anywhere in the index.
    assert player_records.position_by_uid[900004] == 3
    assert len(player_records.record_offsets) == 5


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"current_ability": 201}, id="CA above range"),
        pytest.param({"potential_ability": -11}, id="PA below range"),
        pytest.param({"potential_ability": 201}, id="PA above range"),
        pytest.param({"bucket": 201}, id="bucket above range"),
        pytest.param({"uid": 0, "doubled_uid": True}, id="uid zero"),
        pytest.param({"uid": 0xFFFFFFFF, "doubled_uid": True}, id="uid missing-reference"),
    ],
)
def test_out_of_range_scalar_candidates_are_rejected(override: dict[str, object]) -> None:
    candidate = dict(PLAYER_D)
    candidate.update(override)
    candidate["pindex"] = 50
    candidate["uid"] = override.get("uid", 900050)
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**candidate)
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(ReaderCheckError):
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)


@pytest.mark.parametrize(
    ("rating_index", "bad_rating"),
    [pytest.param(0, 0, id="rating below range"), pytest.param(0, 21, id="rating above range")],
)
def test_out_of_range_rating_is_rejected(rating_index: int, bad_rating: int) -> None:
    ratings: list[int] = list(A_RATINGS)
    ratings[rating_index] = bad_rating
    candidate = dict(PLAYER_D)
    candidate["ratings"] = tuple(ratings)
    candidate["pindex"] = 51
    candidate["uid"] = 900051
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**candidate)
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(ReaderCheckError):
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)


@pytest.mark.parametrize(
    ("attribute_index", "bad_value"),
    [
        pytest.param(5, 0, id="attribute below range"),
        pytest.param(5, 101, id="attribute above range"),
    ],
)
def test_out_of_range_attribute_is_rejected(attribute_index: int, bad_value: int) -> None:
    raw_attributes = list(A_RAW_ATTRIBUTES)
    raw_attributes[attribute_index] = bad_value
    candidate = dict(PLAYER_D)
    candidate["raw_attributes"] = tuple(raw_attributes)
    candidate["pindex"] = 52
    candidate["uid"] = 900052
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**candidate)
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(ReaderCheckError):
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)


@pytest.mark.parametrize("marker", [bytes.fromhex("01006c07"), packed_date(180, 2035)])
def test_edited_player_ranges_require_a_player_kind_and_preserve_raw_values(marker: bytes) -> None:
    candidate = dict(PLAYER_D)
    raw = list(A_RAW_ATTRIBUTES)
    raw[44] = 120
    candidate.update(
        pindex=52,
        uid=900052,
        object_kind=2,
        current_ability=225,
        potential_ability=245,
        raw_attributes=tuple(raw),
        marker=marker,
    )
    pools_bytes = name_pools_bytes([], [], [])
    payload = pools_bytes + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
    db = section_body(".dat", GAME_DB_SCHEMA, payload + player_record_bytes(**candidate))
    pools = locate_name_pools(db, registered_name_pool_layout(), FILE_NAME)
    records = locate_player_records(db, pools.end_offset, registered_player_layout(), FILE_NAME)
    assert list(records.uids) == [900052]
    decoder = build_player_decoder(
        layout=registered_player_layout(),
        club_index=read_club_index(db, find_club_layouts(GAME_DB_SCHEMA, ""), FILE_NAME),
        name_pools=pools,
        clock=date(2035, 6, 29),
        person_layout=registered_person_layout(),
        contract_layout=registered_contract_layout(),
        file_name=FILE_NAME,
    )
    # The scan and decoder must keep edited values rather than clamping them to standard maxima.
    player, _ = decoder.decode(
        db, records.record_offsets[0], len(db), is_last_record=True, suspension_entries=()
    )
    assert player.ability.current == 225 and player.ability.potential == 245
    assert player.raw_attributes.consistency == 120
    assert player.attributes.consistency == 24
    # The players check reports edited records rather than leaving the values above 20 unflagged.
    assert decoder.edited_attribute_records == 1


@pytest.mark.parametrize(
    "override",
    [
        {"current_ability": 256},
        {"potential_ability": 256},
        {"raw_attributes": (126,) * 54},
        {"object_kind": 1},
    ],
)
def test_edited_records_still_require_bounded_values_and_the_player_kind(
    override: dict[str, object],
) -> None:
    candidate = {
        **PLAYER_D,
        "pindex": 52,
        "uid": 900052,
        "object_kind": 2,
        "current_ability": 225,
        "potential_ability": 245,
        **override,
    }
    db = section_body(
        ".dat", GAME_DB_SCHEMA, name_pools_bytes([], [], []) + player_record_bytes(**candidate)
    )
    pools = locate_name_pools(db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(ReaderCheckError, match="no player records"):
        locate_player_records(db, pools.end_offset, registered_player_layout(), FILE_NAME)


def test_marker_within_102_bytes_of_offset_zero_is_handled_cleanly() -> None:
    # A marker this close to the start of game_db makes marker_hit - 102 negative; the scan
    # must reject it without raising, and keep scanning the rest of the buffer normally.
    leading_payload = bytes(50) + bytes.fromhex("01006c07") + bytes(20)
    game_db = example_game_db(leading_payload=leading_payload)
    _, player_records, _ = build_index(game_db)
    assert list(player_records.uids) == [900001, 900002, 900003, 900004, 900005]


def test_valid_marker_less_block_before_name_pools_end_is_not_found() -> None:
    early_candidate = dict(PLAYER_D)
    early_candidate["pindex"] = 99
    early_candidate["uid"] = 900099
    early_candidate["marker"] = packed_date(1, 2000)  # not the scan marker: no false accept
    game_db = example_game_db(leading_payload=player_record_bytes(**early_candidate))
    _, player_records, _ = build_index(game_db)
    assert 900099 not in player_records.uids
    assert list(player_records.uids) == [900001, 900002, 900003, 900004, 900005]


def test_truncated_final_record_raises_corrupt_save_error() -> None:
    truncated_candidate = dict(PLAYER_D)
    truncated_candidate["pindex"] = 77
    truncated_candidate["uid"] = 900077
    full_record_bytes = player_record_bytes(**truncated_candidate)
    # The record starts 26 bytes in; keep bytes up to +100 (past attributes_end at +93, short
    # of decode_extent at +122).
    truncated_record_bytes = full_record_bytes[: 26 + 100]
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + truncated_record_bytes
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(CorruptSaveError) as error_info:
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)
    message = str(error_info.value)
    assert FILE_NAME in message
    assert "game_db" in message


def test_truncated_record_with_marker_intact_raises_corrupt_save_error() -> None:
    truncated_candidate = dict(PLAYER_D)
    truncated_candidate["pindex"] = 78
    truncated_candidate["uid"] = 900078
    full_record_bytes = player_record_bytes(**truncated_candidate)
    # The marker sits at +102..+106; keep it intact (truncate at +110) but stop short of
    # decode_extent (+122), so this record is found by the marker scan, not completeness.
    truncated_record_bytes = full_record_bytes[: 26 + 110]
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + truncated_record_bytes
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(CorruptSaveError) as error_info:
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)
    message = str(error_info.value)
    assert FILE_NAME in message
    assert "game_db" in message


def test_attribute_field_order_matches_the_attributes_dataclass() -> None:
    layout = registered_player_layout()
    assert layout.attribute_field_order == tuple(
        attribute_field.name for attribute_field in dataclasses.fields(Attributes)
    )


def test_decode_extent_matches_the_decoder_structs_real_highest_read() -> None:
    layout = registered_player_layout()
    header_layout = build_header_layout(layout)
    tail_layout = _tail_layout(layout)
    header_extent = header_layout.start_offset + header_layout.struct_object.size
    tail_extent = tail_layout.start_offset + tail_layout.struct_object.size
    ratings_extent = layout.ratings_offset + layout.ratings_count
    attributes_extent = layout.attributes_offset + layout.attribute_count
    assert layout.decode_extent == max(
        header_extent, tail_extent, ratings_extent, attributes_extent
    )


def test_attribute_splice_keeps_each_value_in_place() -> None:
    candidate = dict(PLAYER_A)
    candidate["raw_attributes"] = FOOT_SPLICE_RAW_ATTRIBUTES
    candidate["pindex"] = 60
    candidate["uid"] = 900060
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**candidate)
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    players = decode_all(game_db)
    player = by_uid(players, 900060)

    expected_raw = tuple(
        value for index, value in enumerate(FOOT_SPLICE_RAW_ATTRIBUTES) if index not in (24, 25)
    )
    expected_scaled = tuple(_scaled(value) for value in expected_raw)
    assert dataclasses.astuple(player.raw_attributes) == expected_raw
    assert dataclasses.astuple(player.attributes) == expected_scaled
    assert player.attributes.flair == _scaled(FOOT_SPLICE_RAW_ATTRIBUTES[26])
    assert player.attributes.concentration == _scaled(FOOT_SPLICE_RAW_ATTRIBUTES[53])
    assert player.raw_left_foot == FOOT_SPLICE_RAW_ATTRIBUTES[24]
    assert player.raw_right_foot == FOOT_SPLICE_RAW_ATTRIBUTES[25]
    assert player.left_foot == _scaled(FOOT_SPLICE_RAW_ATTRIBUTES[24])
    assert player.right_foot == _scaled(FOOT_SPLICE_RAW_ATTRIBUTES[25])


def test_goalkeeper_handling_and_one_on_ones_read_their_own_record_bytes() -> None:
    record_start_in_fragment = 26
    handling_record_offset = 50
    one_on_ones_record_offset = 58
    handling_raw = 73
    one_on_ones_raw = 37
    candidate = dict(PLAYER_A)
    candidate["pindex"] = 61
    candidate["uid"] = 900061
    record_fragment = bytearray(player_record_bytes(**candidate))
    record_fragment[record_start_in_fragment + handling_record_offset] = handling_raw
    record_fragment[record_start_in_fragment + one_on_ones_record_offset] = one_on_ones_raw
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + bytes(record_fragment)
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    player = by_uid(decode_all(game_db), 900061)

    assert player.raw_attributes.handling == handling_raw
    assert player.raw_attributes.one_on_ones == one_on_ones_raw
    assert player.attributes.handling == _scaled(handling_raw)
    assert player.attributes.one_on_ones == _scaled(one_on_ones_raw)


def test_player_a_ability_positions_and_attributes() -> None:
    players = decode_all(example_game_db())
    player_a = by_uid(players, 900001)
    assert player_a.natural_positions == ("DC", "DL", "DM")
    assert player_a.accomplished_positions == ("MC", "DR")
    assert player_a.attributes.crossing == 1
    assert player_a.attributes.dribbling == 1
    assert player_a.attributes.finishing == 1
    assert player_a.attributes.heading == 20
    assert player_a.attributes.long_shots == 20
    assert player_a.attributes.marking == 10
    assert player_a.raw_attributes.heading == 98
    assert player_a.left_foot == 18
    assert player_a.raw_left_foot == 88
    assert player_a.right_foot == 7
    assert player_a.transfer_value == 4_500_000
    assert player_a.transfer_value_state == TransferValueState.OK
    assert player_a.club_reputation is None
    assert player_a.club_fa_nation_id == 4
    assert player_a.team_slot == 0
    assert player_a.club_uid == SOUTHPORT_CLUB_UID
    assert player_a.club_name == "Example Southport"
    assert player_a.club_short_name == "Southport"
    assert player_a.club_nation_id == 3
    assert player_a.club_last_league_position is None
    assert player_a.club_join_date == date(2029, 3, 1)
    assert player_a.height_cm == 181


AFFILIATE_PLAYER_UID = 900070


def affiliate_game_db() -> bytes:
    """Southport, Northbridge (which controls the Academy's team) and the Academy, with one
    player registered with the Academy's team.
    """
    affiliate_player = dict(PLAYER_A)
    affiliate_player["pindex"] = 70
    affiliate_player["uid"] = AFFILIATE_PLAYER_UID
    affiliate_player["team_id"] = ACADEMY_TEAM_ID
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body(
            [SOUTHPORT_CLUB, NORTHBRIDGE_CLUB, ACADEMY_CLUB],
            [SOUTHPORT_STATUS, NORTHBRIDGE_STATUS, ACADEMY_STATUS],
            gap_bytes=2000,
        )
        + player_record_bytes(**affiliate_player)
    )
    return section_body(".dat", GAME_DB_SCHEMA, payload)


def test_a_player_at_an_affiliate_team_takes_the_parent_clubs_fields() -> None:
    player = by_uid(decode_all(affiliate_game_db()), AFFILIATE_PLAYER_UID)
    assert player.club_uid == NORTHBRIDGE_CLUB_UID
    assert player.club_name == "Northbridge FC"
    assert player.club_short_name == "Northbridge"
    assert player.club_nation_id == 3
    assert player.club_fa_nation_id == 9
    assert player.club_reputation == 6500
    assert player.club_last_league_position == 2
    # The team id is the stored one, and its slot follows the parent's own slots.
    assert player.team_id == ACADEMY_TEAM_ID
    assert player.team_slot == 2
    assert player.team_club_uid == ACADEMY_CLUB_UID
    assert player.team_club_name == "Example Academy"


def test_a_player_at_his_clubs_own_team_has_no_registration_club() -> None:
    player = by_uid(decode_all(example_game_db()), 900001)
    assert player.club_uid == SOUTHPORT_CLUB_UID
    assert player.team_slot == 0
    assert player.team_club_uid is None
    assert player.team_club_name is None


def test_player_b_negative_potential_and_free_agent() -> None:
    players = decode_all(example_game_db())
    player_b = by_uid(players, 900002)
    assert player_b.ability.potential is None
    assert player_b.ability.potential_range_code == -8
    assert player_b.team_id is None
    assert player_b.club_uid is None
    assert player_b.club_name is None
    assert player_b.club_short_name is None
    assert player_b.club_nation_id is None
    assert player_b.club_fa_nation_id is None
    assert player_b.club_reputation is None
    assert player_b.club_last_league_position is None
    assert player_b.team_slot is None
    assert player_b.transfer_value is None
    assert player_b.transfer_value_state == TransferValueState.UNSET


def test_player_c_is_markerless_with_an_unresolved_team() -> None:
    players = decode_all(example_game_db())
    player_c = by_uid(players, 900003)
    assert player_c.team_id == 99999
    assert player_c.club_uid is None
    assert player_c.club_name is None
    assert player_c.transfer_value is None
    assert player_c.transfer_value_state == TransferValueState.PLACEHOLDER


def test_player_d_has_a_zero_transfer_value() -> None:
    players = decode_all(example_game_db())
    player_d = by_uid(players, 900004)
    assert player_d.transfer_value is None
    assert player_d.transfer_value_state == TransferValueState.ZERO


def test_person_fields_stay_empty_when_no_block_validates() -> None:
    players = decode_all(example_game_db())
    player_a = by_uid(players, 900001)
    assert player_a.name is None
    assert player_a.first_name is None
    assert player_a.last_name is None
    assert player_a.common_name is None
    assert player_a.full_name is None
    assert player_a.legal_name is None
    assert player_a.birth_date is None
    assert player_a.age is None
    assert player_a.nation_id is None
    assert player_a.second_nation_ids == ()
    assert player_a.home_grown_nation_ids == ()
    assert player_a.home_grown_club_uids == ()
    assert player_a.home_grown_club_names == ()
    assert player_a.personality is None
    assert player_a.traits == ()
    assert player_a.trait_bits is None


def test_window_end_is_the_next_record_start_or_the_buffer_length() -> None:
    game_db = example_game_db()
    _, player_records, _ = build_index(game_db)
    assert window_end(player_records, 0, len(game_db)) == player_records.record_offsets[1]
    assert window_end(player_records, 4, len(game_db)) == len(game_db)


def closing_header_bytes(person_id: int, uid: int, kind: int = 1) -> bytes:
    """A person header that is not a player's: the id, the uid twice and the object kind."""
    return struct.pack("<III", person_id, uid, uid) + bytes((kind,)) + bytes(40)


def decode_region(region: bytes, *, require_unique_person: bool = False) -> list[Player]:
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + region
    )
    return decode_all(
        section_body(".dat", GAME_DB_SCHEMA, payload), require_unique_person=require_unique_person
    )


def test_unique_id_is_the_uid_of_the_next_record_carrying_the_next_person_id() -> None:
    players = decode_all(example_game_db())
    assert by_uid(players, 900001).unique_id == 900002
    assert by_uid(players, 900002).unique_id == 900003
    assert by_uid(players, 900003).unique_id == 900004


def test_unique_id_is_found_behind_an_object_that_is_not_a_player() -> None:
    first: dict[str, Any] = {**PLAYER_A, "trailing": bytes(64) + closing_header_bytes(12, 900002)}
    second: dict[str, Any] = {**PLAYER_B, "pindex": 13, "uid": 900003}
    players = decode_region(player_record_bytes(**first) + player_record_bytes(**second))
    assert by_uid(players, 900001).unique_id == 900002


def test_unique_id_uses_the_next_player_header_when_its_uid_is_lower() -> None:
    first: dict[str, Any] = {**PLAYER_A, "uid": 2_000_000_004}
    second: dict[str, Any] = {**PLAYER_B, "pindex": 12, "uid": 2_000_000_002}
    players = decode_region(player_record_bytes(**first) + player_record_bytes(**second))
    assert by_uid(players, 2_000_000_004).unique_id == 2_000_000_002


def test_unique_id_uses_the_next_player_header_after_an_allocated_opening_id() -> None:
    first = {**PLAYER_A, "uid": _ALLOCATED_UID_MINIMUM + 20}
    second = {**PLAYER_B, "pindex": 12, "uid": 700}
    players = decode_region(player_record_bytes(**first) + player_record_bytes(**second))
    assert by_uid(players, _ALLOCATED_UID_MINIMUM + 20).unique_id == 700


def test_interior_header_after_an_allocated_opening_id_cannot_repeat_an_earlier_uid() -> None:
    region = b"".join(
        player_record_bytes(**record)
        for record in (
            {**PLAYER_A, "uid": 600},
            {**PLAYER_B, "uid": 700},
            {
                **PLAYER_C,
                "uid": _ALLOCATED_UID_MINIMUM + 20,
                "trailing": closing_header_bytes(14, 700),
            },
            {**PLAYER_D, "pindex": 15, "uid": 800},
        )
    )
    players = decode_region(region)
    assert by_uid(players, 600).unique_id == 700
    assert by_uid(players, _ALLOCATED_UID_MINIMUM + 20).unique_id is None


def test_a_header_with_a_uid_out_of_order_is_passed_over() -> None:
    # Two headers carry the next person id, but only one uid lies between this record's uid
    # and the next record's.
    trailing = closing_header_bytes(12, 17) + closing_header_bytes(12, 900002)
    first: dict[str, Any] = {**PLAYER_A, "trailing": trailing}
    second: dict[str, Any] = {**PLAYER_B, "pindex": 13, "uid": 900003}
    players = decode_region(player_record_bytes(**first) + player_record_bytes(**second))
    assert by_uid(players, 900001).unique_id == 900002


def test_unique_id_is_none_when_two_headers_could_close_the_record() -> None:
    trailing = closing_header_bytes(12, 900002) + closing_header_bytes(12, 900003)
    first: dict[str, Any] = {**PLAYER_A, "trailing": trailing}
    second: dict[str, Any] = {**PLAYER_B, "pindex": 13, "uid": 900004}
    players = decode_region(player_record_bytes(**first) + player_record_bytes(**second))
    assert by_uid(players, 900001).unique_id is None


def test_unique_id_is_none_when_no_header_closes_the_record() -> None:
    first: dict[str, Any] = dict(PLAYER_A)
    second: dict[str, Any] = {**PLAYER_B, "pindex": 13, "uid": 900003}
    players = decode_region(player_record_bytes(**first) + player_record_bytes(**second))
    assert by_uid(players, 900001).unique_id is None
    assert by_uid(players, 900003).unique_id is None


def fallback_pair_bytes(end: bytes, start: bytes) -> bytes:
    """A date pair the contract fallback reader accepts: FF x 4, a gap, the dates, a tail."""
    return b"\xff\xff\xff\xff" + bytes(4) + end + start + bytes(4) + bytes([0x33] * 4)


@pytest.mark.parametrize("pair_before_closing_header", [True, False])
def test_fallback_contract_dates_come_only_from_the_players_own_object(
    pair_before_closing_header: bool,
) -> None:
    """A free agent's fallback dates are read up to the header closing his object, never from
    the object stored after it.
    """
    pair = fallback_pair_bytes(packed_date(1, 2033), packed_date(1, 2030))
    closing = closing_header_bytes(13, 900003)
    trailing = (
        bytes(64) + pair + closing if pair_before_closing_header else bytes(64) + closing + pair
    )
    free_agent: dict[str, Any] = {**PLAYER_B, "trailing": trailing + bytes(200)}
    next_player: dict[str, Any] = {**PLAYER_A, "pindex": 14, "uid": 900004}
    players = decode_region(player_record_bytes(**free_agent) + player_record_bytes(**next_player))
    contract = by_uid(players, 900002).contract
    if pair_before_closing_header:
        assert contract is not None
        assert (contract.start, contract.end) == (date(2030, 1, 1), date(2033, 1, 1))
        assert contract.end_source == ContractEndSource.PLAYER_RECORD
    else:
        assert contract is None


@pytest.mark.parametrize(
    ("boundary_uid", "kind", "duplicate", "own_person", "stub_length", "expected_id", "resolved"),
    [
        (2_000_000_020, 1, False, True, None, 2_000_000_020, True),
        (780_020, 1, False, True, None, None, True),
        (2_000_000_030, 1, False, True, None, None, False),
        (2_000_000_020, 1, False, False, None, 2_000_000_020, False),
        (2_000_000_020, 4, False, True, None, 2_000_000_020, False),
        (2_000_000_020, 1, True, True, None, None, False),
        (2_000_000_020, 0x10, False, True, 30, 2_000_000_020, True),
        (2_000_000_020, 0x10, False, True, 26, 2_000_000_020, True),
        (2_000_000_020, 0x10, False, True, 27, 2_000_000_020, False),
        (2_000_000_020, 0x10, False, False, 30, 2_000_000_020, False),
        (2_000_000_020, 0x10, False, True, 29, 2_000_000_020, False),
        (2_000_000_020, 0x10, False, True, None, 2_000_000_020, False),
        (2_000_000_020, 0x10, True, True, 30, None, False),
    ],
)
def test_allocated_player_identity_stops_before_an_out_of_order_person_object(
    boundary_uid: int,
    kind: int,
    duplicate: bool,
    own_person: bool,
    stub_length: int | None,
    expected_id: int | None,
    resolved: bool,
) -> None:
    def person(name: str) -> bytes:
        return person_block_bytes(
            first_name_id=0xFFFFFFFF,
            surname_id=0xFFFFFFFF,
            common_name_id=0xFFFFFFFF,
            legal_name=name,
            birth=packed_date(20, 2007),
            nation_id=3,
            personality=(10,) * 8,
            trait_bits=0,
            relations=(),
        )

    boundary = closing_header_bytes(13, boundary_uid, kind)
    if stub_length is not None:
        boundary = boundary[:stub_length] + closing_header_bytes(14, 2_000_000_025)
    if duplicate:
        boundary += closing_header_bytes(13, boundary_uid - 1)
    uid = 2_000_000_030
    pair = fallback_pair_bytes(packed_date(1, 2033), packed_date(1, 2030))
    first = {
        **PLAYER_B,
        "uid": uid,
        "trailing": (person("Own Example") if own_person else b"")
        + boundary
        + person("Neighbor Example")
        + pair
        + bytes(200),
    }
    second = {**PLAYER_A, "pindex": 14 if stub_length is None else 15, "uid": 2_000_000_040}
    player = by_uid(
        decode_region(
            player_record_bytes(**first) + player_record_bytes(**second),
            require_unique_person=True,
        ),
        uid,
    )
    assert player.unique_id == expected_id
    assert player.legal_name == ("Own Example" if resolved else None)
    assert player.name == ("Own Example" if resolved else None)
    assert player.full_name is None
    assert player.birth_date == (date(2007, 1, 20) if resolved else None)
    assert player.age == (24 if resolved else None)
    assert player.nation_id == (3 if resolved else None)
    assert player.contract is not None
    assert player.contract.end == date(2033, 1, 1)


@pytest.mark.parametrize("contradictory_next_player", [False, True])
def test_allocated_closing_uid_can_bound_person_after_database_opening_uid(
    contradictory_next_player: bool,
) -> None:
    own_person = person_block_bytes(
        first_name_id=0xFFFFFFFF,
        surname_id=0xFFFFFFFF,
        common_name_id=0xFFFFFFFF,
        legal_name="Own Example",
        birth=packed_date(20, 2007),
        nation_id=3,
        personality=(10,) * 8,
        trait_bits=0,
        relations=(),
    )
    neighbor = own_person.replace(b"Own Example", b"Other Names")
    first = {
        **PLAYER_B,
        "uid": 800,
        "trailing": own_person + closing_header_bytes(13, 2_000_000_020) + neighbor,
    }
    second = (
        {**PLAYER_A, "pindex": 13, "uid": 2_000_000_010, "doubled_uid": False, "object_kind": 2}
        if contradictory_next_player
        else {**PLAYER_A, "pindex": 14, "uid": 900}
    )
    player = by_uid(
        decode_region(
            player_record_bytes(**first) + player_record_bytes(**second),
            require_unique_person=True,
        ),
        800,
    )
    assert player.unique_id == 2_000_000_020
    assert player.name == (None if contradictory_next_player else "Own Example")
    assert player.birth_date == (None if contradictory_next_player else date(2007, 1, 20))


@pytest.mark.parametrize(
    ("following_id", "uid", "uid_copy", "kind", "exact_player_header", "expected"),
    [
        (14, 800, 800, 1, False, 0),
        (14, 800, 800, 2, True, 0),
        (14, 800, 800, 3, True, 0),
        (14, 800, 800, 2, False, None),
        (14, 800, 800, 4, True, None),
        (15, 800, 800, 1, False, None),
        (14, 800, 801, 1, False, None),
        (14, 700, 700, 1, False, None),
        (14, 0, 0, 1, False, None),
    ],
)
def test_compact_person_boundary_requires_a_confirmed_following_header(
    following_id: int,
    uid: int,
    uid_copy: int,
    kind: int,
    exact_player_header: bool,
    expected: int | None,
) -> None:
    layout = registered_player_layout()
    stub = closing_header_bytes(13, 700, 0x10)[:30]
    following = struct.pack("<IIIB", following_id, uid, uid_copy, kind) + bytes(40)
    game_db = stub + following
    search_end = 30 - layout.pindex_offset if exact_player_header else len(game_db)
    assert unordered_person_boundary(game_db, 12, 0, search_end, 900, layout) == expected
    # The following header must fit in the current search window.
    assert unordered_person_boundary(game_db, 12, 0, 42, 900, layout) is None


@pytest.mark.parametrize(
    "contradiction",
    ["overlap", "duplicate_staff", "duplicate_player", "aliased_stub_index", "aliased_staff_index"],
)
def test_compact_person_boundary_rejects_contradictory_staff_header(
    contradiction: str,
) -> None:
    layout = registered_player_layout()
    stub = closing_header_bytes(13, 700, 0x10)[:30]
    staff = closing_header_bytes(14, 800, 1)
    if contradiction == "overlap":
        game_db = stub + staff + bytes(40)
        search_end = len(stub) - layout.pindex_offset
    elif contradiction == "duplicate_staff":
        game_db = stub + staff + closing_header_bytes(14, 801, 1)
        search_end = len(game_db)
    else:
        next_player = len(stub) + len(staff)
        if contradiction == "duplicate_player":
            player = closing_header_bytes(14, 801, 2)
        else:
            pindex = 13 if contradiction == "aliased_stub_index" else 14
            player = struct.pack("<IIIB", pindex, 801, 802, 2) + bytes(40)
        game_db = stub + staff + player + bytes(40)
        search_end = next_player - layout.pindex_offset
    assert unordered_person_boundary(game_db, 12, 0, search_end, 900, layout) is None


def test_recovered_unique_id_does_not_shorten_the_contract_window() -> None:
    uid = 2_000_000_001
    pair = fallback_pair_bytes(packed_date(1, 2033), packed_date(1, 2030))
    trailing = bytes(64) + closing_header_bytes(13, uid) + pair + bytes(200)
    free_agent: dict[str, Any] = {**PLAYER_B, "trailing": trailing}
    next_player: dict[str, Any] = {**PLAYER_A, "pindex": 14, "uid": 900004}
    players = decode_region(player_record_bytes(**free_agent) + player_record_bytes(**next_player))
    player = by_uid(players, 900002)
    assert player.unique_id == uid
    assert player.contract is not None
    assert player.contract.end == date(2033, 1, 1)


_ALLOCATED_UID_MINIMUM = 2_000_000_000


def test_closing_unique_id_reads_only_a_sound_header_inside_its_bounds() -> None:
    header = struct.pack("<III", 8, 700, 700)
    unsound = struct.pack("<III", 8, 700, 701)
    buffer = bytes(16) + header + bytes(16)
    options = {"allocated_uid_minimum": _ALLOCATED_UID_MINIMUM}
    assert closing_person_header(buffer, 7, 0, len(buffer), 600, 800, **options) == (16, 700)
    assert closing_unique_id(buffer, 7, 0, len(buffer), 600, 800, **options) == 700
    assert closing_unique_id(buffer, 7, 0, len(buffer), 600, None, **options) == 700
    assert closing_unique_id(buffer, 7, 0, len(buffer), 700, None, **options) is None
    assert closing_unique_id(buffer, 7, 0, len(buffer), 600, 699, **options) is None
    assert closing_unique_id(buffer, 7, 20, len(buffer), 600, 800, **options) is None
    assert closing_unique_id(buffer, 7, 0, 16, 600, 800, **options) is None
    assert closing_unique_id(buffer, 6, 0, len(buffer), 600, 800, **options) is None
    assert closing_unique_id(bytes(16) + unsound, 7, 0, 28, 600, 800, **options) is None
    assert closing_unique_id(buffer[:24], 7, 0, 24, 600, 800, **options) is None
    assert closing_unique_id(buffer, 0xFFFFFFFF, 0, len(buffer), 600, 800, **options) is None


@pytest.mark.parametrize(
    ("floor", "ceiling"),
    [
        (2_000_000_002, 2_000_000_003),
        (2_000_000_000, 2_000_000_000),
        (2_000_000_002, 2_000_000_000),
    ],
)
def test_closing_unique_id_recovers_one_allocated_uid_out_of_order(
    floor: int, ceiling: int
) -> None:
    buffer = closing_header_bytes(8, 2_000_000_001)
    assert (
        closing_unique_id(
            buffer, 7, 0, len(buffer), floor, ceiling, allocated_uid_minimum=_ALLOCATED_UID_MINIMUM
        )
        == 2_000_000_001
    )


def test_closing_unique_id_rejects_the_opening_uid_in_fallback() -> None:
    uid = 2_000_000_001
    buffer = closing_header_bytes(8, uid)
    assert (
        closing_person_header(
            buffer, 7, 0, len(buffer), uid, None, allocated_uid_minimum=_ALLOCATED_UID_MINIMUM
        )
        is None
    )


@pytest.mark.parametrize(
    ("headers", "ceiling", "next_header", "expected"),
    [
        ((700,), 700, 0, (None, 700)),
        ((700,), 700, 20, None),
        ((700,), 700, None, None),
        ((700,), 800, 0, None),
        ((700,), 699, 0, None),
        ((700,), None, 0, None),
        ((700, 750), 700, 0, None),
    ],
)
def test_closing_header_after_an_allocated_opening_id(
    headers: tuple[int, ...],
    ceiling: int | None,
    next_header: int | None,
    expected: tuple[None, int] | None,
) -> None:
    buffer = b"".join(closing_header_bytes(8, uid) for uid in headers)
    assert (
        closing_person_header(
            buffer,
            7,
            0,
            len(buffer),
            _ALLOCATED_UID_MINIMUM + 20,
            ceiling,
            allocated_uid_minimum=_ALLOCATED_UID_MINIMUM,
            next_header_offset=next_header,
        )
        == expected
    )


def test_closing_unique_id_rejects_multiple_out_of_order_headers() -> None:
    buffer = closing_header_bytes(8, 2_000_000_001) + closing_header_bytes(8, 2_000_000_003)
    assert (
        closing_unique_id(
            buffer,
            7,
            0,
            len(buffer),
            2_000_000_002,
            2_000_000_002,
            allocated_uid_minimum=_ALLOCATED_UID_MINIMUM,
        )
        is None
    )


@pytest.mark.parametrize("uid", [0, 0xFFFFFFFF])
def test_closing_unique_id_rejects_reserved_ids_in_fallback(uid: int) -> None:
    buffer = closing_header_bytes(8, uid)
    assert (
        closing_unique_id(
            buffer, 7, 0, len(buffer), 600, 800, allocated_uid_minimum=_ALLOCATED_UID_MINIMUM
        )
        is None
    )


def test_no_player_records_found_raises_reader_check() -> None:
    game_db = section_body(".dat", GAME_DB_SCHEMA, name_pools_bytes([], [], []) + bytes(4096))
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(ReaderCheckError) as error_info:
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)
    message = str(error_info.value)
    assert FILE_NAME in message
    assert "game_db" in message


@pytest.fixture
def repeated_uid_career(tmp_path: Path) -> tuple[Path, Path]:
    from tests.fixtures.career import (
        PLAYER_B_UID,
        PLAYER_C_PINDEX,
        PLAYER_C_UID,
        career_fragment,
        career_game_db,
        player_a_match_records,
        player_c_bytes,
    )

    original = player_c_bytes()
    header = struct.pack("<III", PLAYER_C_PINDEX, PLAYER_C_UID, PLAYER_C_UID)
    collision = original.replace(
        header, struct.pack("<III", PLAYER_C_PINDEX, PLAYER_B_UID, PLAYER_B_UID), 1
    )
    assert collision != original
    game_db = career_game_db()
    assert game_db.count(original) == 1
    history = match_list_bytes(player_a_match_records()) + bytes(32)
    clean_path = career_fragment(
        game_db_section=game_db.replace(original, original + history, 1)
    ).write(tmp_path / "clean.fm")
    collision_path = career_fragment(
        game_db_section=game_db.replace(original, collision + history, 1)
    ).write(tmp_path / "collision.fm")
    return clean_path, collision_path


def test_repeated_uid_omits_both_records_from_player_tables(
    repeated_uid_career: tuple[Path, Path],
) -> None:
    clean_path, collision_path = repeated_uid_career
    ambiguous_uids = {900002, 900003}
    with fmsave.open(clean_path) as clean, fmsave.open(collision_path) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="player_records_with_duplicate_uids=2"):
            contracts = save.contracts()
        assert list(save.players()) == [
            dataclasses.replace(player, unique_id=None) if player.uid == 900001 else player
            for player in clean.players()
            if player.uid not in ambiguous_uids
        ]
        assert list(contracts) == [
            row for row in clean.contracts() if row.player_uid not in ambiguous_uids
        ]
        assert list(save.suspensions()) == [
            row for row in clean.suspensions() if row.player_uid not in ambiguous_uids
        ]
        assert any(row.player_uid in ambiguous_uids for row in clean.player_match_stats())
        assert list(save.player_match_stats()) == [
            row for row in clean.player_match_stats() if row.player_uid not in ambiguous_uids
        ]
        assert list(save.player_season_stats()) == [
            row for row in clean.player_season_stats() if row.player_uid not in ambiguous_uids
        ]
        assert save.players().get_by_uid(900002) is None


def test_repeated_uid_leaves_references_unresolved(repeated_uid_career: tuple[Path, Path]) -> None:
    clean_path, collision_path = repeated_uid_career
    ambiguous_uids = {900002, 900003}
    with fmsave.open(clean_path) as clean, fmsave.open(collision_path) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="player_records_with_duplicate_uids=2"):
            selections = save.selections()
        assert any(row.player_uid in ambiguous_uids for row in clean.selections())
        assert list(selections) == [
            dataclasses.replace(row, player_uid=None, player_name=None)
            if row.player_uid in ambiguous_uids
            else row
            for row in clean.selections()
        ]
        assert list(save.staff()) == list(clean.staff())
        assert list(save.staff_lists()) == list(clean.staff_lists())


def test_repeated_uid_raises_in_strict_mode(repeated_uid_career: tuple[Path, Path]) -> None:
    with (
        fmsave.open(repeated_uid_career[1], strict=True) as save,
        pytest.raises(ReaderCheckError, match="player_records_with_duplicate_uids=2"),
    ):
        save.players()


def test_validation_reports_omitted_player_records(repeated_uid_career: tuple[Path, Path]) -> None:
    with fmsave.open(repeated_uid_career[1]) as save:
        report = fmsave.validate_save(save)
    players = next(reader for reader in report.readers if reader.reader == "players")
    assert players.record_count == 2
    assert players.anomalies["player_records_with_duplicate_uids"] == 2


def test_ambiguous_next_uid_cannot_hide_an_independent_closing_header(tmp_path: Path) -> None:
    unique_id = 900004
    ignored_contract = fallback_pair_bytes(packed_date(1, 2033), packed_date(1, 2030))
    neighbor: dict[str, Any] = {
        **PLAYER_A,
        "pindex": 13,
        "uid": 900003,
        "trailing": bytes(64) + closing_header_bytes(14, unique_id) + ignored_contract + bytes(200),
    }
    duplicate: dict[str, Any] = {**PLAYER_B, "pindex": 15, "uid": 900002}
    game_db = section_body(
        ".dat",
        GAME_DB_SCHEMA,
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**PLAYER_B)
        + player_record_bytes(**neighbor)
        + player_record_bytes(**duplicate),
    )
    path = build_container_fragment(
        [
            SectionFrame("game_db", game_db) if section.name == "game_db" else section
            for section in default_sections()
        ]
    ).write(tmp_path / FILE_NAME)
    with fmsave.open(path) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="player_records_with_duplicate_uids=2"):
            players = save.players()
        assert [player.unique_id for player in players] == [unique_id]
        assert players[0].contract is None


def test_repeated_uid_can_leave_an_empty_player_table(tmp_path: Path) -> None:
    duplicate: dict[str, Any] = {**PLAYER_A, "pindex": 21}
    game_db = section_body(
        ".dat",
        GAME_DB_SCHEMA,
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**PLAYER_A)
        + player_record_bytes(**duplicate),
    )
    sections = [
        SectionFrame("game_db", game_db) if section.name == "game_db" else section
        for section in default_sections()
    ]
    path = build_container_fragment(sections).write(tmp_path / FILE_NAME)
    with fmsave.open(path) as save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="player_records_with_duplicate_uids=2"):
            assert len(save.players()) == 0
        assert len(save.contracts()) == 0
        assert len(save.suspensions()) == 0


def test_repeated_pindex_raises_reader_check() -> None:
    duplicate = dict(PLAYER_ZERO_CA)
    duplicate["current_ability"] = 120
    duplicate["pindex"] = 11
    duplicate["uid"] = 900022
    payload = (
        name_pools_bytes([], [], [])
        + game_db_body([SOUTHPORT_CLUB], [SOUTHPORT_STATUS], gap_bytes=2000)
        + player_record_bytes(**PLAYER_A)
        + player_record_bytes(**duplicate)
    )
    game_db = section_body(".dat", GAME_DB_SCHEMA, payload)
    name_pools = locate_name_pools(game_db, registered_name_pool_layout(), FILE_NAME)
    with pytest.raises(ReaderCheckError) as error_info:
        locate_player_records(game_db, name_pools.end_offset, registered_player_layout(), FILE_NAME)
    message = str(error_info.value)
    assert "pindex 11" in message
    assert FILE_NAME in message
    assert "game_db" in message


def test_player_and_related_records_survive_pickle_and_deepcopy() -> None:
    players = decode_all(example_game_db())
    player_a = by_uid(players, 900001)
    for example in (
        player_a,
        player_a.ability,
        player_a.reputation,
        player_a.attributes,
        player_a.positions,
    ):
        copied = pickle.loads(pickle.dumps(example))
        assert copied == example
        assert type(copied) is type(example)
        deep_copied = copy.deepcopy(example)
        assert deep_copied == example
        assert type(deep_copied) is type(example)
    personality = Personality(10, 10, 10, 10, 10, 10, 10, 10)
    assert pickle.loads(pickle.dumps(personality)) == personality
    assert copy.deepcopy(personality) == personality
    players_table = Table(players, Player)
    assert pickle.loads(pickle.dumps(players_table)) == players_table
    assert copy.deepcopy(players_table) == players_table


def test_players_are_frozen() -> None:
    players = decode_all(example_game_db())
    player_a = by_uid(players, 900001)
    with pytest.raises(AttributeError):
        player_a.uid = 999999  # type: ignore[misc]
    with pytest.raises(AttributeError):
        player_a.ability.current = 1  # type: ignore[misc]


@pytest.fixture
def players_fragment_path(tmp_path: Path) -> Path:
    sections = [
        SectionFrame("game_db", example_game_db()) if section.name == "game_db" else section
        for section in default_sections()
    ]
    return build_container_fragment(sections).write(tmp_path / "Private Folder" / FILE_NAME)


def test_save_players_returns_a_cached_table(players_fragment_path: Path) -> None:
    with fmsave.open(players_fragment_path) as career_save:
        players_table = career_save.players()
        assert isinstance(players_table, Table)
        assert players_table.record_type is Player
        assert [player.uid for player in players_table] == [900001, 900002, 900003, 900004, 900005]
        assert career_save.players() is players_table
        assert PLAYER_RECORDS_CACHE_KEY == "player_records"
        assert PLAYERS_TABLE_CACHE_KEY == "table:players"
        assert career_save._context._cache[PLAYERS_TABLE_CACHE_KEY] is players_table
        assert PLAYER_RECORDS_CACHE_KEY in career_save._context._cache
        assert NAME_POOLS_CACHE_KEY in career_save._context._cache
        assert CLUB_INDEX_CACHE_KEY in career_save._context._cache
        assert career_save._context.name_pools() is career_save._context.name_pools()
        assert career_save._context.player_records() is career_save._context.player_records()
        assert (
            career_save._context.player_records()
            is career_save._context._cache[PLAYER_RECORDS_CACHE_KEY]
        )
    assert career_save.closed
    with pytest.raises(fmsave.SaveClosedError):
        career_save.players()
    with pytest.raises(fmsave.SaveClosedError):
        career_save._context.name_pools()
    with pytest.raises(fmsave.SaveClosedError):
        career_save._context.player_records()
    assert len(players_table) == 5


def test_cold_players_decompresses_game_db_exactly_once(
    players_fragment_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    section_reads: list[str] = []
    original_read_section = context_module.read_section

    def counting_read_section(container_index: ContainerIndex, name: str) -> bytes:
        section_reads.append(name)
        return original_read_section(container_index, name)

    monkeypatch.setattr(context_module, "read_section", counting_read_section)
    with fmsave.open(players_fragment_path) as career_save:
        career_save.players()
        assert section_reads == ["game_db"]


def test_cold_player_records_decompresses_game_db_exactly_once(
    players_fragment_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    section_reads: list[str] = []
    original_read_section = context_module.read_section

    def counting_read_section(container_index: ContainerIndex, name: str) -> bytes:
        section_reads.append(name)
        return original_read_section(container_index, name)

    monkeypatch.setattr(context_module, "read_section", counting_read_section)
    with fmsave.open(players_fragment_path) as career_save:
        career_save._context.player_records()
        assert section_reads == ["game_db"]


# `_flagged_runs` equivalence tests: synthetic bytes only, no game_db fixtures. The filler
# byte (50) lies in the attribute range but not the (narrower) rating range, so it can never
# itself start a match (a match's first 15 bytes must all be in the rating range); this keeps
# every synthetic buffer's true match positions unambiguous.
_SYNTHETIC_RATING_RANGE = (1, 20)
_SYNTHETIC_ATTRIBUTE_RANGE = (1, 100)
_SYNTHETIC_MINIMUM_RUN_LENGTH = 15 + 54
_SYNTHETIC_OUT_OF_RANGE_BYTE = 0
_SYNTHETIC_SAFE_FILLER_BYTE = 50
_SYNTHETIC_VALID_MATCH = bytes([5] * 15 + [_SYNTHETIC_SAFE_FILLER_BYTE] * 54)


def _synthetic_pattern() -> re.Pattern[bytes]:
    return _completeness_pattern(_SYNTHETIC_RATING_RANGE, 15, _SYNTHETIC_ATTRIBUTE_RANGE, 54)


def _reference_match_starts(buffer: bytes, start: int) -> list[int]:
    pattern = _synthetic_pattern()
    return [match.start() for match in pattern.finditer(buffer, start)]


def _prefiltered_match_starts(buffer: bytes, start: int) -> list[int]:
    pattern = _synthetic_pattern()
    starts: list[int] = []
    for run_start, run_end in _flagged_runs(
        buffer,
        start,
        _SYNTHETIC_RATING_RANGE,
        _SYNTHETIC_ATTRIBUTE_RANGE,
        _SYNTHETIC_MINIMUM_RUN_LENGTH,
    ):
        starts.extend(match.start() for match in pattern.finditer(buffer, run_start, run_end))
    return starts


def test_flagged_runs_finds_a_match_in_a_run_of_exactly_the_minimum_length() -> None:
    buffer = (
        bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
        + _SYNTHETIC_VALID_MATCH
        + bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
    )
    assert _prefiltered_match_starts(buffer, 0) == _reference_match_starts(buffer, 0)
    assert _prefiltered_match_starts(buffer, 0) == [1]


def test_flagged_runs_skips_a_run_one_byte_short_of_the_minimum() -> None:
    buffer = (
        bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
        + _SYNTHETIC_VALID_MATCH[:-1]
        + bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
    )
    assert _prefiltered_match_starts(buffer, 0) == _reference_match_starts(buffer, 0)
    assert _prefiltered_match_starts(buffer, 0) == []


def test_flagged_runs_excludes_a_match_before_the_search_start() -> None:
    first_match_at = 10
    second_match_at = first_match_at + len(_SYNTHETIC_VALID_MATCH) + 5
    buffer = (
        bytes([_SYNTHETIC_SAFE_FILLER_BYTE]) * first_match_at
        + _SYNTHETIC_VALID_MATCH
        + bytes([_SYNTHETIC_SAFE_FILLER_BYTE]) * 5
        + _SYNTHETIC_VALID_MATCH
        + bytes([_SYNTHETIC_SAFE_FILLER_BYTE]) * 5
    )
    # This buffer's run crosses the search start: the first match sits entirely before it.
    assert _prefiltered_match_starts(buffer, second_match_at) == _reference_match_starts(
        buffer, second_match_at
    )
    assert _prefiltered_match_starts(buffer, second_match_at) == [second_match_at]
    # Sanity: without the bound, the earlier match is found too, proving it was excluded above.
    assert first_match_at in _reference_match_starts(buffer, 0)


def test_flagged_runs_reaches_a_match_ending_at_the_buffer_end() -> None:
    buffer = bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE]) * 5 + _SYNTHETIC_VALID_MATCH
    assert _prefiltered_match_starts(buffer, 0) == _reference_match_starts(buffer, 0)
    assert _prefiltered_match_starts(buffer, 0) == [5]


def test_flagged_runs_finds_two_matches_inside_one_long_run() -> None:
    buffer = _SYNTHETIC_VALID_MATCH + _SYNTHETIC_VALID_MATCH
    assert _prefiltered_match_starts(buffer, 0) == _reference_match_starts(buffer, 0)
    assert _prefiltered_match_starts(buffer, 0) == [0, len(_SYNTHETIC_VALID_MATCH)]


def test_flagged_runs_finds_a_match_at_a_nonzero_offset_in_its_run() -> None:
    # The run starts with a flagged filler byte, one byte before the match itself, so the
    # match does not begin at run_start; a run_end computed as exactly
    # run_start + minimum_run_length would stop one byte short of this match's own end.
    buffer = (
        bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
        + bytes([_SYNTHETIC_SAFE_FILLER_BYTE])
        + _SYNTHETIC_VALID_MATCH
        + bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
    )
    assert _prefiltered_match_starts(buffer, 0) == _reference_match_starts(buffer, 0)
    assert _prefiltered_match_starts(buffer, 0) == [2]


def test_flagged_runs_search_start_inside_a_run_not_aligned_to_a_match() -> None:
    # start (2) falls inside the run but is neither the run's true start (0) nor the match's
    # start (5); the match's end (74) still needs run_end to reach past
    # run_start + minimum_run_length, since run_start here equals start itself.
    buffer = (
        bytes([_SYNTHETIC_SAFE_FILLER_BYTE]) * 5
        + _SYNTHETIC_VALID_MATCH
        + bytes([_SYNTHETIC_OUT_OF_RANGE_BYTE])
    )
    start = 2
    assert _prefiltered_match_starts(buffer, start) == _reference_match_starts(buffer, start)
    assert _prefiltered_match_starts(buffer, start) == [5]


def test_flagged_runs_bounds_temporary_memory_and_preserves_long_runs() -> None:
    # Isolate the allocation measurement from tracing enabled in the test process.
    subprocess.run(
        [
            sys.executable,
            "-E",
            "-c",
            "from tests.test_players import _check_flagged_runs_memory; _check_flagged_runs_memory()",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )


def _check_flagged_runs_memory() -> None:
    mebibyte = 1 << 20
    prefix_length = 4 * mebibyte
    long_run_length = 3 * mebibyte
    buffer = (
        b"\x01" * prefix_length
        + b"\x00" * (mebibyte - 34)
        + b"\x01" * 68
        + b"\x00" * (mebibyte - 68)
        + b"\x01" * 69
        + b"\x00"
        + b"\x01" * long_run_length
    )
    tracemalloc.start()
    try:
        runs = list(_flagged_runs(buffer, prefix_length, (1, 20), (1, 125), 69))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    exact_run_start = prefix_length + 2 * mebibyte - 34
    assert runs == [
        (exact_run_start, exact_run_start + 69),
        (len(buffer) - long_run_length, len(buffer)),
    ]
    assert peak < 4 * mebibyte
