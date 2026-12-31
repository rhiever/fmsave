"""Independent fictional fragments for the FM27 counted club walk."""

from __future__ import annotations

import struct
import warnings
from datetime import date
from pathlib import Path

import pytest

import fmsave
from fmsave._layouts import ClubTableLayout, find_layout
from fmsave.readers.club_table import walk_club_table
from fmsave.readers.finances import (
    _inspect_sponsor_chain,  # pyright: ignore[reportPrivateUsage]
    find_finance_layouts,
)
from tests.fixtures.career import career_finance_rows
from tests.fixtures.container import SectionFrame, length_prefixed, packed_date, section_body
from tests.fixtures.finances import (
    chain_gap_bytes,
    club_finance_bytes,
    finance_chain_bytes,
    sponsor_chain_bytes,
    sponsor_row_bytes,
)
from tests.fixtures.game_db import (
    club_record_bytes,
    contract_bytes,
    game_db_body,
    status_record_bytes,
)
from tests.fixtures.stadiums import hotfix_stadium_row, stadium_row_bytes, stadium_table_bytes
from tests.test_fm27_experimental import fm27_fragment

BUILD = "27.0.0+2486695"
PATCH_BUILD = "27.1.0+2505117"
LATEST_BUILD = "27.1.1+2511875"
HOTFIX_BUILDS = ("27.2.0+2531741", "27.2.1+2536568")
UNKNOWN_BUILD = "27.2.0+3000001"
FINANCE_EXTENSION = b"\x02" + packed_date(1, 1900)
BALANCE = -123_456


def club_body(
    *,
    finance: int,
    extended: bool = False,
    team_id: int = 71001,
    affiliate_team_ids: tuple[int, ...] = (),
    finance_details: bytes = bytes(4 + 72 + 67 + 1),
    youth_ratings: tuple[int, int] | None = None,
    training_ground: int = 0,
    fa_nation: int = 3,
    additional_nation: int = 3,
    short_name: str = "Northbridge",
) -> bytes:
    prefix = bytes((12 if extended else 0,))
    prefix += struct.pack("<5I", 3, 0xFFFFFFFF, fa_nation, additional_nation, 77) + bytes(6)
    prefix += bytes(4 if extended else 0)
    names = length_prefixed(short_name + " FC") + length_prefixed(short_name)
    if finance == 0:
        money = bytes(45) + sponsor_chain_bytes(())
    elif finance == 1:
        first_lists = bytes(2) if youth_ratings is None else b"\x01" + bytes(8) + b"\x00"
        money = bytes(66) + bytes(235) + first_lists + (bytes(235) + bytes(2)) * 3
        ratings = bytes(youth_ratings) if youth_ratings is not None else bytes(2)
        money += bytes(24) + ratings + bytes(41) + bytes(1)
        money += finance_details
    else:
        money = sponsor_chain_bytes(())
    tail = bytes(3) + struct.pack("<I", training_ground) + bytes(3)
    tail += bytes((1,)) + struct.pack("<I", team_id) + bytes((len(affiliate_team_ids),))
    tail += b"".join(struct.pack("<I", team) for team in affiliate_team_ids)
    # Exercise a widened count above the u8 range, not merely zero padding.
    tail += struct.pack("<H", 260) + bytes(260 * 4)
    tail += struct.pack("<H", 1) + bytes(4) + struct.pack("<H", 0)
    tail += bytes(1) + bytes(2)
    return prefix + names + bytes(8) + bytes(1) + bytes((finance,)) + money + tail


@pytest.mark.parametrize("finance", (0, 1, 2))
@pytest.mark.parametrize("extended", (False, True))
def test_fm27_counted_club_records_consume_their_own_footer(finance: int, extended: bool) -> None:
    layout = find_layout(ClubTableLayout, "game_db", 4000, BUILD).layout
    body = club_body(finance=finance, extended=extended)
    data = struct.pack("<IB", 2, 0)
    for ordinal, uid in enumerate((6100, 6200)):
        data += body + struct.pack("<III", ordinal, uid, uid)
    rows = walk_club_table(data, 0, layout)
    assert rows is not None
    assert len(rows) == 2
    assert rows[0].unique_id == 6100
    assert rows[-1].footer_start + 12 == len(data)
    assert walk_club_table(data[:-1], 0, layout) is None
    assert (
        walk_club_table(data.replace(struct.pack("<I", 6200), struct.pack("<I", 6100)), 0, layout)
        is None
    )


def _club_table(
    finance_extension: bytes,
    finance_types: tuple[int, ...] = (0, 1, 2),
    *,
    youth_ratings: tuple[int, int] | None = None,
    sponsors: tuple[bytes, ...] | None = None,
    training_ground: int = 0,
) -> bytes:
    sponsor = sponsor_row_bytes(
        sponsor_type=1,
        start=packed_date(200, 2031),
        end=packed_date(200, 2032),
        flag10=0,
        total=100_000,
        u15=0,
        b17=0,
        enum18=0,
        b19=0,
        annual=100_000,
    )
    finance_details = (
        finance_chain_bytes(career_finance_rows())
        + chain_gap_bytes(balance=BALANCE, finance_extension=finance_extension)
        + sponsor_chain_bytes((sponsor,) if sponsors is None else sponsors)
    )
    data = struct.pack("<IB", len(finance_types), 0)
    for ordinal, finance in enumerate(finance_types):
        uid = 6100 + ordinal * 100
        data += club_body(
            finance=finance,
            team_id=71001 + ordinal,
            finance_details=finance_details,
            youth_ratings=youth_ratings,
            training_ground=training_ground,
        )
        data += struct.pack("<III", ordinal, uid, uid)
    return data


@pytest.mark.parametrize(
    ("fa_nation", "additional_nation", "team_id", "accepted"),
    [
        (0xFFFFFFFF, 0xFFFFFFFF, 71002, True),
        (3, 0xFFFFFFFF, 71002, True),
        (0xFFFFFFFF, 3, 71002, True),
        (1000, 0xFFFFFFFF, 71002, False),
        (0xFFFFFFFF, 1000, 71002, False),
        (0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, False),
    ],
)
def test_fm27_counted_club_can_omit_either_secondary_nation(
    tmp_path: Path, fa_nation: int, additional_nation: int, team_id: int, accepted: bool
) -> None:
    game_db = struct.pack("<IB", 2, 0)
    game_db += club_body(finance=0) + struct.pack("<III", 0, 6100, 6100)
    game_db += club_body(
        finance=2, team_id=team_id, fa_nation=fa_nation, additional_nation=additional_nation
    ) + struct.pack("<III", 1, 6200, 6200)
    path = fm27_fragment(tmp_path, build=LATEST_BUILD, game_db=game_db)
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        clubs = save.clubs()
    assert [club.uid for club in clubs] == ([0, 6101] if accepted else [0])
    if accepted:
        club = clubs[1]
        assert club.nation_id == 3
        assert club.fa_nation_id == (None if fa_nation == 0xFFFFFFFF else fa_nation)
        assert club.unique_id == 6200
        assert [(team.team_id, team.club_uid) for team in club.teams] == [(71002, 6101)]


@pytest.mark.parametrize(
    ("short_name", "summary_id", "has_trailing_profile", "expected_uid"),
    [
        ("Northbridge", 6200, False, 6101),
        ("Elsewhere", 6200, False, None),
        ("Northbridge", 6101, False, 6101),
        ("Northbridge", 6101, True, 6101),
        ("Elsewhere", 6200, True, None),
    ],
)
def test_fm27_managed_club_summary_can_use_its_counted_footer_id(
    tmp_path: Path,
    short_name: str,
    summary_id: int,
    has_trailing_profile: bool,
    expected_uid: int | None,
) -> None:
    humans = SectionFrame("humans", section_body(".dat", 24, struct.pack("<HI", 1, 0) + bytes(32)))
    game_db = struct.pack("<IB", 3, 0)
    game_db += club_body(finance=0) + struct.pack("<III", 0, 6100, 6100)
    game_db += club_body(
        finance=2, team_id=71002, fa_nation=0xFFFFFFFF, additional_nation=0xFFFFFFFF
    ) + struct.pack("<III", 1, 6200, 6200)
    third_id = 6300 if has_trailing_profile else 6101
    game_db += club_body(finance=2, team_id=71003) + struct.pack("<III", 2, third_id, third_id)
    tail = b""
    if has_trailing_profile:
        tail = length_prefixed("Morgan Example") + length_prefixed("Northbridge")
        tail += struct.pack("<I", third_id)
    path = fm27_fragment(
        tmp_path,
        build=LATEST_BUILD,
        game_db=game_db,
        managed_club=(short_name, summary_id),
        summary_tail=tail,
        extra_sections=(humans,),
    )
    with pytest.warns(UserWarning, match="FM27"), fmsave.open(path, strict=True) as save:
        assert [(row.club_uid, row.manager_name) for row in save.managed_clubs()] == (
            [] if expected_uid is None else [(expected_uid, "Alex Example")]
        )


@pytest.mark.parametrize("primary_name", ("Northbridge", "Elsewhere"))
def test_fm27_multiplayer_can_combine_a_local_uid_and_a_database_id(
    tmp_path: Path, primary_name: str
) -> None:
    humans = SectionFrame(
        "humans", section_body(".dat", 24, struct.pack("<HI", 2, 500) + bytes(32))
    )
    clubs = struct.pack("<IB", 3, 0)
    clubs += club_body(finance=0) + struct.pack("<III", 0, 6100, 6100)
    clubs += club_body(finance=2, team_id=71002) + struct.pack("<III", 1, 6200, 6200)
    clubs += club_body(finance=2, team_id=71003, short_name="Southport")
    clubs += struct.pack("<III", 2, 6201, 6201)
    first, _ = contract_bytes(
        selector=500, team_id=71002, wage=5000, start=packed_date(190, 2031), tail=None
    )
    second, _ = contract_bytes(
        selector=600, team_id=71003, wage=5000, start=packed_date(190, 2031), tail=None
    )
    path = fm27_fragment(
        tmp_path,
        build=LATEST_BUILD,
        game_db=clubs + first + second,
        managed_club=(primary_name, 6200),
        additional_profiles=(("Morgan Example", "Southport", 6201),),
        extra_sections=(humans,),
    )
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        if primary_name == "Elsewhere":
            with pytest.raises(fmsave.ReaderCheckError, match="save summary links"):
                save.managed_clubs()
        else:
            (row,) = save.managed_clubs()
            assert (row.club_uid, row.manager_name) == (6101, "Alex Example")


@pytest.mark.parametrize(
    ("build", "finance_extension", "fallback_build", "strict"),
    [
        (BUILD, b"", None, False),
        (PATCH_BUILD, FINANCE_EXTENSION, None, False),
        (LATEST_BUILD, FINANCE_EXTENSION, None, True),
        *((build, FINANCE_EXTENSION, None, True) for build in HOTFIX_BUILDS),
        *((build, b"", BUILD, True) for build in HOTFIX_BUILDS),
        (UNKNOWN_BUILD, b"", None, False),
        (UNKNOWN_BUILD, FINANCE_EXTENSION, PATCH_BUILD, False),
        (UNKNOWN_BUILD, FINANCE_EXTENSION, PATCH_BUILD, True),
    ],
)
def test_fm27_club_table_and_finance_readers_share_the_validated_layout(
    tmp_path: Path, build: str, finance_extension: bytes, fallback_build: str | None, strict: bool
) -> None:
    humans = SectionFrame("humans", section_body(".dat", 24, struct.pack("<HI", 1, 0) + bytes(32)))
    path = fm27_fragment(
        tmp_path,
        build=build,
        game_db=_club_table(finance_extension),
        managed_club=("Northbridge", 6101),
        extra_sections=(humans,),
    )
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path, strict=strict)
    with save, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert save.info.known_build is (build == BUILD)
        (managed_club,) = save.managed_clubs()
        assert (managed_club.club_uid, managed_club.balance) == (6101, BALANCE)
        rows = save.clubs()
        assert [row.uid for row in rows] == [0, 6101, 6201]
        assert [row.unique_id for row in rows] == [6100, 6200, 6300]
        assert [row.teams[0].team_id for row in rows] == [71001, 71002, 71003]
        assert [row.club_uid for row in save.finances()] == [6101] * len(career_finance_rows())
        assert [(row.club_uid, row.annual_value) for row in save.sponsorships()] == [
            (6101, 100_000)
        ]
        assert [(row.club_uid, row.corporate_facilities.raw) for row in save.facilities()] == [
            (6101, 17)
        ]
    fallback_warnings = [
        str(item.message) for item in caught if isinstance(item.message, fmsave.UnknownBuildWarning)
    ]
    assert len(fallback_warnings) == int(fallback_build is not None)
    if fallback_build is not None:
        assert fallback_build in fallback_warnings[0]


@pytest.mark.parametrize(
    ("build", "extension", "ratings", "coaching", "recruitment"),
    [
        (BUILD, b"", (11, 15), "adequate", "good"),
        (LATEST_BUILD, FINANCE_EXTENSION, (12, 14), "adequate", "above_average"),
        (LATEST_BUILD, FINANCE_EXTENSION, (14, 16), "good", "good"),
        (LATEST_BUILD, FINANCE_EXTENSION, (15, 15), "good", "good"),
        (LATEST_BUILD, FINANCE_EXTENSION, (16, 16), "good", "good"),
        ("27.2.1+2536568", FINANCE_EXTENSION, (9, 8), "average", "fairly_basic"),
        ("27.2.1+2536568", FINANCE_EXTENSION, (12, 17), "adequate", "excellent"),
        (LATEST_BUILD, FINANCE_EXTENSION, (1, 1), "basic", "limited"),
        (LATEST_BUILD, FINANCE_EXTENSION, (8, 30), "average", "unknown"),
        (LATEST_BUILD, FINANCE_EXTENSION, (19, 19), "excellent", "excellent"),
        (UNKNOWN_BUILD, FINANCE_EXTENSION, (7, 30), "unknown", "unknown"),
    ],
)
def test_fm27_facilities_exports_youth_ratings_from_the_walked_club(
    tmp_path: Path,
    build: str,
    extension: bytes,
    ratings: tuple[int, int],
    coaching: str,
    recruitment: str,
) -> None:
    humans = SectionFrame("humans", section_body(".dat", 24, struct.pack("<HI", 1, 0) + bytes(32)))
    path = fm27_fragment(
        tmp_path,
        build=build,
        game_db=_club_table(extension, youth_ratings=ratings),
        managed_club=("Northbridge", 6101),
        extra_sections=(humans,),
    )
    with pytest.warns(UserWarning, match="FM27"), fmsave.open(path) as save:
        (row,) = save.facilities().to_dicts(json_ready=True)
    assert row["club_uid"] == 6101
    assert row["academy_coaching"] == coaching
    assert row["academy_coaching_code"] == ratings[0]
    assert row["youth_recruitment"] == recruitment
    assert row["youth_recruitment_code"] == ratings[1]


def _secondary_facilities(
    club_index: int,
    training: int,
    youth: int,
    *,
    list_length: int = 0,
    extended: bool = False,
    corrupt_calendar: bool = False,
    modern_variant: bool = False,
    extension_selector: int | None = None,
) -> bytes:
    null_date = packed_date(1, 1900)
    calendar = b"".join(packed_date(day, 2032) for day in (21, 59, 79, 116, 172)) + null_date
    prefix = struct.pack(
        "<IBBBH", club_index, training, 13, 0xFD if modern_variant else 0, list_length
    )
    prefix += b"".join(struct.pack("<I", 40 + i) for i in range(list_length))
    prefix += b"\x01" + bytes(5) + struct.pack("<I", 40_000)
    second_calendar = packed_date(25, 2032) + calendar[4:] if modern_variant else calendar
    prefix += calendar + b"\x01" + (bytes(24) if corrupt_calendar else second_calendar)
    prefix += struct.pack("<H", 5000) + null_date + b"\x00" + null_date * 2
    prefix += bytes((extended,))
    if extended:
        repeated = club_index if extension_selector is None else extension_selector
        prefix += struct.pack("<I", repeated) + packed_date(45, 2032) + bytes(11)
    prefix += bytes(47)
    footer = b"\x02" + b"\x01" * 7 + b"\x03" + b"\x01" * 10 + b"\x00" + b"\x01" * 4
    if modern_variant:
        footer = b"\x02" + bytes(7) + b"\x03" + bytes(15)
    footer += (null_date if modern_variant else packed_date(186, 2032)) + struct.pack(
        "<II", 40_000, 750
    )
    grade_suffix = (255, 255, 255) if modern_variant else (12, 9, 0 if extended else 254)
    footer += bytes((youth, *grade_suffix)) + b"\xff" * 5
    return prefix + footer


@pytest.mark.parametrize(
    ("build", "variant", "expected"),
    [
        (LATEST_BUILD, "compact", (3, 14)),
        (LATEST_BUILD, "extended", (3, 14)),
        (LATEST_BUILD, "missing", (None, None)),
        (LATEST_BUILD, "other_club", (None, None)),
        (LATEST_BUILD, "ambiguous", (None, None)),
        (LATEST_BUILD, "bad_calendar", (None, None)),
        (LATEST_BUILD, "different_extension_owner", (None, None)),
        (LATEST_BUILD, "truncated_extension_owner", (None, None)),
        (LATEST_BUILD, "truncated", (3, None)),
        (LATEST_BUILD, "neighbor_after_truncation", (3, None)),
        (LATEST_BUILD, "unmapped_neighbor_after_truncation", (3, None)),
        (LATEST_BUILD, "out_of_range_youth", (3, None)),
        (LATEST_BUILD, "other_schema", (None, None)),
        ("27.2.0+2531741", "compact", (3, 14)),
        ("27.2.0+2531741", "other_schema", (None, None)),
        (PATCH_BUILD, "compact", (None, None)),
        ("27.2.1+2536568", "compact", (3, 14)),
        ("27.2.1+2536568", "modern", (3, 14)),
        ("27.2.1+2536568", "bad_calendar", (None, None)),
        ("27.2.1+2536568", "out_of_range_youth", (3, None)),
        ("27.2.1+2536568", "other_schema", (None, None)),
        ("27.2.0+2531741", "modern", (3, 14)),
        ("27.2.0+2531741", "bad_calendar", (None, None)),
        ("27.2.0+2531741", "ambiguous", (None, None)),
        ("27.2.0+2531741", "multi_header", (None, None)),
        ("27.2.0+2531741", "multi_header_before", (3, 14)),
        ("27.2.0+2531741", "multi_header_after", (3, 14)),
        ("27.2.0+2531741", "header_outside_club_table", (6, 11)),
        ("27.2.0+2531741", "header_without_matching_youth", (None, None)),
        ("27.2.1+2536568", "header_with_unset_youth", (None, None)),
        ("27.2.1+2536568", "header_inside_selector_list", (6, 11)),
        ("27.2.1+2536568", "header_duplicate_existing_club", (3, 14)),
        ("27.2.1+2536568", "previous_header", (6, 11)),
        ("27.2.1+2536568", "previous_header_mismatch", (None, None)),
        ("27.2.1+2536568", "unanchored_header", (None, None)),
        ("27.2.1+2536568", "overlap_with_neighbors", (6, 11)),
        ("27.2.1+2536568", "overlap_without_successor", (None, None)),
        ("27.2.1+2536568", "overlap_bad_extension", (None, None)),
        ("27.2.1+2536568", "overlap_wrong_successor", (None, None)),
        ("27.2.1+2536568", "preserve_existing_match", (6, 11)),
        ("27.2.1+2536568", "wrong_predecessor", (None, None)),
        ("27.2.1+2536568", "duplicate_predecessor", (None, None)),
        (LATEST_BUILD, "modern", (None, None)),
        (UNKNOWN_BUILD, "compact", (None, None)),
    ],
)
def test_fm27_facilities_reads_only_structurally_matched_grades(
    tmp_path: Path, build: str, variant: str, expected: tuple[int | None, int | None]
) -> None:
    row = _secondary_facilities(1, 3, 14, list_length=4, extended=variant == "extended")
    unmapped_neighbor = bytearray(_secondary_facilities(7, 5, 7))
    # Let the neighbor's prefix complete a plausible Youth group across the row boundary.
    unmapped_neighbor[13:18] = b"\xff" * 5
    # An alternate list count makes a second club header end at the same calendar.
    multi_header = struct.pack("<IBBBH3x", 1, 0, 0, 7, 3) + _secondary_facilities(2, 5, 7)
    outside_header = struct.pack("<IBBBH3x", 70_000, 5, 5, 0, 3)
    compact_collision = outside_header + _secondary_facilities(1, 6, 11)
    extended_collision = bytearray(_secondary_facilities(1, 6, 11, list_length=4, extended=True))
    struct.pack_into("<IBBBH", extended_collision, 12, 70_000, 5, 5, 0, 1)
    collision = struct.pack("<IBBBH3x", 0, 5, 5, 0, 3) + _secondary_facilities(1, 6, 11)
    # A second apparent list stretches back across the preceding calendar.
    previous = _secondary_facilities(0, 5, 7)
    padded = previous + bytes(-len(previous) % 4)
    overlap = struct.pack("<IBBBH3x", 0, 5, 5, 0, 3 + len(padded) // 4) + padded
    successor = _secondary_facilities(2, 7, 8)
    middle = _secondary_facilities(1, 6, 11)
    secondary = {
        "preserve_existing_match": previous
        + struct.pack("<IBBBH3x", 0, 5, 5, 0, 3)
        + _secondary_facilities(1, 11, 16, extended=True, extension_selector=2)
        + compact_collision,
        "overlap_with_neighbors": overlap + middle + successor,
        "overlap_without_successor": overlap + middle,
        "overlap_wrong_successor": overlap
        + middle
        + _secondary_facilities(2, 7, 8, extended=True, extension_selector=0),
        "overlap_bad_extension": overlap
        + _secondary_facilities(1, 6, 11, extended=True, extension_selector=2)
        + successor,
        "wrong_predecessor": _secondary_facilities(0, 5, 7, extended=True, extension_selector=2)
        + collision,
        "duplicate_predecessor": previous + previous + collision,
        "previous_header": previous + collision,
        "previous_header_mismatch": _secondary_facilities(0, 5, 7) + collision,
        "unanchored_header": collision,
        "compact": row,
        "modern": _secondary_facilities(1, 3, 14, modern_variant=True),
        "extended": row,
        "missing": b"",
        "other_club": _secondary_facilities(2, 5, 7),
        "ambiguous": row + _secondary_facilities(1, 16, 7),
        "multi_header": multi_header,
        "multi_header_before": multi_header + row,
        "multi_header_after": row + multi_header,
        "header_outside_club_table": compact_collision,
        "header_without_matching_youth": compact_collision,
        "header_with_unset_youth": outside_header
        + _secondary_facilities(1, 6, 11, modern_variant=True),
        "header_inside_selector_list": bytes(extended_collision),
        "header_duplicate_existing_club": row + compact_collision,
        "bad_calendar": _secondary_facilities(1, 3, 14, corrupt_calendar=True),
        "different_extension_owner": _secondary_facilities(
            1, 3, 14, extended=True, extension_selector=2
        ),
        "truncated_extension_owner": _secondary_facilities(1, 3, 14, extended=True)[:85],
        "truncated": row[:-7],
        "neighbor_after_truncation": row[:-30] + _secondary_facilities(2, 5, 7),
        "unmapped_neighbor_after_truncation": _secondary_facilities(1, 3, 14)[:158]
        + unmapped_neighbor,
        "out_of_range_youth": _secondary_facilities(1, 3, 255),
        "other_schema": row,
    }[variant]
    primary_youth = {
        "overlap_with_neighbors": (9, 8),
        "overlap_without_successor": (9, 8),
        "overlap_wrong_successor": (9, 8),
        "overlap_bad_extension": (9, 8),
        "previous_header_mismatch": (9, 8),
        "header_without_matching_youth": (9, 8),
        "header_with_unset_youth": (255, 255),
    }
    primary_youth = primary_youth.get(variant, (12, 9))
    game_db = _club_table(FINANCE_EXTENSION, youth_ratings=primary_youth) + bytes(250) + secondary
    humans = SectionFrame("humans", section_body(".dat", 24, struct.pack("<HI", 1, 0) + bytes(32)))
    path = fm27_fragment(
        tmp_path,
        build=build,
        game_db=game_db,
        game_db_schema=4001 if variant == "other_schema" else 4000,
        extra_sections=(humans,),
    )
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        (club,) = save.facilities().to_dicts(json_ready=True)
        report = fmsave.validate_save(save)
    assert club["club_uid"] == 6101
    assert club["corporate_facilities_code"] == 17
    assert (club["training_facilities"], club["youth_facilities"]) == expected
    facilities = next(reader for reader in report.readers if reader.reader == "facilities")
    assert facilities.status == "ok"
    for field, grade in zip(("training_facilities", "youth_facilities"), expected, strict=True):
        assert report.field_statuses[f"ClubFacilities.{field}"] == (
            "unconfirmed" if grade is None else "verified"
        )


@pytest.mark.parametrize(
    ("selector", "stadiums_kind", "expected_uid"),
    (
        (14, "registered", 70039),
        (0xFFFFFFFF, "registered", None),
        (99, "registered", None),
        (14, "missing", None),
        (14, "hotfix", 70039),
        (14, "incomplete_hotfix", None),
    ),
)
def test_fm27_facilities_resolves_training_stadium_only_when_available(
    tmp_path: Path, selector: int, stadiums_kind: str, expected_uid: int | None
) -> None:
    game_db = _club_table(FINANCE_EXTENSION, training_ground=selector)
    hotfix = stadiums_kind in ("hotfix", "incomplete_hotfix")
    if stadiums_kind != "missing":
        stadiums = [
            stadium_row_bytes(
                ordinal=ordinal,
                uid=70000 + 3 * ordinal,
                all_seater=12000,
                expansion=14000,
                owner_club_index=2,
                capacity=12000,
            )
            for ordinal in range(1, 14)
        ]
        if hotfix:
            stadiums = [hotfix_stadium_row(row) for row in stadiums]
        table = stadium_table_bytes(stadiums, trailing_bytes=0)
        if stadiums_kind == "incomplete_hotfix":
            table = table[:-9]
        game_db += table + bytes(64)
    humans = SectionFrame("humans", section_body(".dat", 24, struct.pack("<HI", 1, 0) + bytes(32)))
    build = "27.2.2+9000000" if hotfix else LATEST_BUILD
    path = fm27_fragment(tmp_path, build=build, game_db=game_db, extra_sections=(humans,))
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save:
        (row,) = save.facilities().to_dicts(json_ready=True)
        report = fmsave.validate_save(save)
        if expected_uid is not None and not hotfix:
            assert save.stadiums()[-1].uid == expected_uid
    assert row["training_stadium_uid"] == expected_uid
    assert row["corporate_facilities_code"] == 17
    expected_status = "verified" if expected_uid is not None else "unconfirmed"
    assert report.field_statuses["ClubFacilities.training_stadium_uid"] == expected_status


@pytest.mark.parametrize(
    ("build", "schema", "extension", "finance_types", "expected", "corporate_status"),
    [
        (UNKNOWN_BUILD, 4000, b"", (0, 1, 2), "verified", "unconfirmed"),
        (LATEST_BUILD, 4000, FINANCE_EXTENSION, (0, 1, 2), "verified", "verified"),
        (LATEST_BUILD, 4001, FINANCE_EXTENSION, (0, 1, 2), "unconfirmed", "unconfirmed"),
        (LATEST_BUILD, 4000, b"", (0, 2), "unconfirmed", "unconfirmed"),
    ],
)
def test_fm27_validation_requires_a_matching_schema_and_a_facilities_decode(
    tmp_path: Path,
    build: str,
    schema: int,
    extension: bytes,
    finance_types: tuple[int, ...],
    expected: str,
    corporate_status: str,
) -> None:
    humans = SectionFrame("humans", section_body(".dat", 24, struct.pack("<HI", 1, 0) + bytes(32)))
    path = fm27_fragment(
        tmp_path,
        build=build,
        game_db_schema=schema,
        game_db=_club_table(extension, finance_types, youth_ratings=(11, 15)),
        extra_sections=(humans,),
    )
    with pytest.warns(fmsave.UnknownBuildWarning), fmsave.open(path) as save:
        report = fmsave.validate_save(save)
    facilities = next(reader for reader in report.readers if reader.reader == "facilities")
    assert facilities.status == "ok"
    assert facilities.record_count == int(1 in finance_types)
    assert facilities.coverage.get("academy_coaching_code", 0) == int(1 in finance_types)
    assert report.field_statuses["ClubFacilities.academy_coaching"] == expected
    assert report.field_statuses["ClubFacilities.youth_recruitment"] == expected
    assert report.field_statuses["ClubFacilities.corporate_facilities"] == corporate_status


def _sponsor_with_amounts(total: int, annual: int) -> bytes:
    return sponsor_row_bytes(
        sponsor_type=1,
        start=packed_date(182, 2031),
        end=packed_date(181, 2034),
        flag10=1,
        total=total,
        u15=0,
        b17=0,
        enum18=0,
        b19=0,
        annual=annual,
    )


@pytest.mark.parametrize(
    ("build", "extension", "case", "saved_totals"),
    [
        (BUILD, b"", "counted", [90_000, 120_000]),
        (PATCH_BUILD, FINANCE_EXTENSION, "counted", [90_000, 120_000]),
        (BUILD, b"", "unframed", []),
        (BUILD, b"", "one_high_bit", []),
        (BUILD, b"", "annual_only_high_bit", []),
        (BUILD, b"", "bad_tag", []),
        (BUILD, b"", "combined", [90_000, 120_000]),
        (PATCH_BUILD, FINANCE_EXTENSION, "annual_above_total", [90_000, 120_000]),
        (BUILD, b"", "unframed_annual_above_total", []),
        (BUILD, b"", "bad_tag_after_annual_above_total", []),
    ],
)
def test_only_a_counted_fm27_list_retains_rows_around_unsupported_amounts(
    tmp_path: Path, build: str, extension: bytes, case: str, saved_totals: list[int]
) -> None:
    high_total, high_annual = 2**32 - 3_000_000, 2**32 - 1_000_000
    bad = _sponsor_with_amounts(high_total, 1_000_000 if case == "one_high_bit" else high_annual)
    if case == "annual_only_high_bit":
        bad = _sponsor_with_amounts(1_000_000, high_annual)
    annual_above_total = _sponsor_with_amounts(70_000, 100_000)
    if case.endswith("annual_above_total"):
        bad = annual_above_total
    after = _sponsor_with_amounts(120_000, 40_000)
    if case.startswith("bad_tag"):
        after = b"\x03" + after[1:]
    before = _sponsor_with_amounts(90_000, 30_000)
    sponsor_rows = (before, bad, after)
    if case == "combined":
        bad_dates = before[:2] + packed_date(1, 2034) + packed_date(1, 2031) + before[10:]
        sponsor_rows = (before, bad, bad_dates, bad, annual_above_total, after)
    if case.startswith("unframed"):
        game_db = game_db_body(
            [
                club_record_bytes(
                    club_index=1,
                    uid=6101,
                    nation_id=3,
                    fa_nation_id=3,
                    city_id=77,
                    name="Northbridge FC",
                    short_name="Northbridge",
                    team_ids=(71002,),
                    trailing_bytes=club_finance_bytes(
                        rows=career_finance_rows(), sponsors=sponsor_rows
                    ),
                )
            ],
            [],
            gap_bytes=256,
        )
    else:
        game_db = _club_table(extension, sponsors=sponsor_rows)
    humans = SectionFrame("humans", section_body(".dat", 24, bytes(40)))
    path = fm27_fragment(tmp_path, build=build, game_db=game_db, extra_sections=(humans,))
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path)
    with save:
        with pytest.warns(fmsave.ReaderCheckWarning, match="sponsor_lists_rejected"):
            sponsors = save.sponsorships()
        assert [sponsor.total_value for sponsor in sponsors] == saved_totals
        assert len(save.finances()) == len(career_finance_rows())
        report = next(r for r in fmsave.validate_save(save).readers if r.reader == "sponsorships")
        assert report.status == "failed"
        assert report.record_count == len(saved_totals)
        assert report.anomalies["sponsor_lists_rejected"] == 1
        reasons = {
            "counted": ("unsupported_amount",),
            "unframed": ("total_above_maximum",),
            "one_high_bit": ("total_above_maximum",),
            "annual_only_high_bit": ("annual_exceeds_total",),
            "bad_tag": ("row_tag",),
            "combined": (
                "unsupported_amount",
                "annual_exceeds_total",
                "unrecovered_reversed_dates",
                "reversed_dates_not_historical",
            ),
            "annual_above_total": ("annual_exceeds_total",),
            "unframed_annual_above_total": ("annual_exceeds_total",),
            "bad_tag_after_annual_above_total": ("row_tag",),
        }[case]
        assert {
            key: count
            for key, count in report.anomalies.items()
            if key.startswith("sponsor_lists_rejected_")
        } == {f"sponsor_lists_rejected_{reason}": 1 for reason in reasons}
    with pytest.warns(UserWarning, match="FM27"):
        save = fmsave.open(path, strict=True)
    with save, pytest.raises(fmsave.ReaderCheckError, match="sponsor_lists_rejected"):
        save.sponsorships()


@pytest.mark.parametrize("has_unsupported_amount", (False, True))
def test_fm27_exports_inferred_sponsor_dates_with_a_warning(
    tmp_path: Path, has_unsupported_amount: bool
) -> None:
    inferred = sponsor_row_bytes(
        sponsor_type=1,
        start=packed_date(18, 2030),
        end=packed_date(1, 2027),
        flag10=1,
        total=90_000,
        u15=0,
        b17=0,
        enum18=0,
        b19=0,
        annual=30_000,
    )
    ordinary = _sponsor_with_amounts(120_000, 40_000)
    unsupported = (_sponsor_with_amounts(70_000, 100_000),) if has_unsupported_amount else ()
    game_db = _club_table(FINANCE_EXTENSION, sponsors=(inferred, ordinary, inferred, *unsupported))
    humans = SectionFrame("humans", section_body(".dat", 24, bytes(40)))
    path = fm27_fragment(tmp_path, build=LATEST_BUILD, game_db=game_db, extra_sections=(humans,))

    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", fmsave.ReaderCheckWarning)
        sponsors = save.sponsorships()
        assert [row.total_value for row in sponsors] == [90_000, 120_000, 90_000]
        assert [row.dates_reordered for row in sponsors] == [True, False, True]
        assert (sponsors[0].start, sponsors[0].end) == (date(2027, 1, 1), date(2030, 1, 18))
        assert save.sponsorships() is sponsors
        assert len(caught) == 1
        assert "sponsor_lists_with_inferred_dates" in str(caught[0].message)

    with pytest.warns(fmsave.UnknownBuildWarning):
        strict = fmsave.open(path, strict=True)
    with strict:
        with pytest.raises(fmsave.ReaderCheckError, match="sponsor_lists_with_inferred_dates"):
            strict.sponsorships()
        report = next(r for r in fmsave.validate_save(strict).readers if r.reader == "sponsorships")
        assert report.status == "failed"
        assert report.anomalies["sponsor_lists_with_inferred_dates"] == 1
        assert report.anomalies["sponsor_lists_rejected"] == int(has_unsupported_amount)


@pytest.mark.parametrize(
    ("total", "annual", "reason"),
    [
        (2**32 - 3_000_000, 2**32 - 1_000_000, "total_above_maximum"),
        (70_000, 100_000, "annual_exceeds_total"),
    ],
)
def test_sponsor_recovery_requires_the_exact_declared_count_offset(
    total: int, annual: int, reason: str
) -> None:
    bad_row = _sponsor_with_amounts(total, annual)
    data = chain_gap_bytes() + sponsor_chain_bytes((bad_row,))
    layouts = find_finance_layouts(4000, BUILD)
    result = _inspect_sponsor_chain(
        data, 0, len(data), layouts.sponsors, counted_sponsor_count_at=140
    )
    assert result is not None
    assert result.first_row == 140
    assert not result.valid
    assert result.rejection_reason == reason
    assert not result.unsupported_amount_rows


@pytest.mark.parametrize(
    ("build", "corrupt_footer"),
    [(UNKNOWN_BUILD, True), (BUILD, False), *((build, True) for build in HOTFIX_BUILDS)],
)
def test_fm27_fallback_requires_an_unknown_build_and_a_complete_table(
    tmp_path: Path, build: str, corrupt_footer: bool
) -> None:
    data = _club_table(FINANCE_EXTENSION)
    if corrupt_footer:
        data = data[:-1]
    path = fm27_fragment(tmp_path, build=build, game_db=data)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save, pytest.raises(fmsave.ReaderCheckError, match="club table framing"):
        save.clubs()


def test_fm27_fallback_can_find_a_header_when_the_first_club_has_full_finances(
    tmp_path: Path,
) -> None:
    data = _club_table(FINANCE_EXTENSION, (1, 0, 2))
    path = fm27_fragment(tmp_path, build=UNKNOWN_BUILD, game_db=data)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with (
        save,
        pytest.warns(
            fmsave.UnknownBuildWarning, match="uses the club and finance layouts"
        ) as caught,
    ):
        assert [row.unique_id for row in save.clubs()] == [6100, 6200, 6300]
    warning = caught[0].message
    assert isinstance(warning, fmsave.UnknownBuildWarning)
    assert warning.region == "game_db"
    assert warning.source_build == PATCH_BUILD
    assert warning.source_schema == 4000
    assert warning.save_schema == 4000
    assert warning.fallback_checked is True


@pytest.mark.parametrize("build", [UNKNOWN_BUILD, *HOTFIX_BUILDS])
def test_fm27_keeps_the_default_when_both_layouts_fit(tmp_path: Path, build: str) -> None:
    # Without a full finance block, the counted table has the same shape in both layouts.
    data = _club_table(b"", (0, 2))
    path = fm27_fragment(tmp_path, build=build, game_db=data)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save, warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert [row.unique_id for row in save.clubs()] == [6100, 6200]
    assert not any(isinstance(item.message, fmsave.UnknownBuildWarning) for item in caught)


@pytest.mark.parametrize("build", [PATCH_BUILD, *HOTFIX_BUILDS])
@pytest.mark.parametrize("decoy_position", ["body", "footer"])
def test_club_status_search_starts_after_the_counted_table(
    tmp_path: Path, build: str, decoy_position: str
) -> None:
    decoy = struct.pack("<III", 40, 6100, 6100) + bytes((11,))
    status = status_record_bytes(
        ordinal=51, club_index=1, uid=6101, kind=10, last_league_position=4, reputation=3400
    )
    table = bytearray(_club_table(FINANCE_EXTENSION))
    tail = b""
    if decoy_position == "body":
        # The counted list within the first club has room for nonzero entries.
        at = table.index(struct.pack("<H", 260) + bytes(260 * 4)) + 2
        table[at : at + len(decoy)] = decoy
    else:
        # A shifted UID pair spans the last footer and the following two bytes.
        struct.pack_into("<II", table, len(table) - 8, 6100 << 8, 6100 << 8)
        tail = bytes((0, 11))
    data = bytes(table) + tail + bytes(300_000) + status
    path = fm27_fragment(tmp_path, build=build, game_db=data)
    with pytest.warns(fmsave.UnknownBuildWarning):
        save = fmsave.open(path)
    with save:
        club = next(club for club in save.clubs() if club.uid == 6101)
    assert (club.reputation, club.last_league_position) == (3400, 4)
