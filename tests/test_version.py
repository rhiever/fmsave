from __future__ import annotations

import copy
import pickle
import struct
import warnings
from datetime import date, timedelta
from pathlib import Path

import pytest

import fmsave._version as version_module
from fmsave._container import RETRY_HINT, ContainerIndex, read_index
from fmsave._errors import (
    ISSUES_URL,
    CorruptSaveError,
    ReaderCheckError,
    UnknownBuildWarning,
    UnsupportedGameError,
)
from fmsave._layouts import fm27_27_0_0 as fm27
from fmsave._version import read_save_info
from fmsave.models.meta import SaveInfo
from tests.fixtures.container import (
    SectionFrame,
    build_container_fragment,
    default_sections,
    game_info_body,
    length_prefixed,
    packed_date,
    save_summary_body,
    section_body,
)

OVERLONG_DB_VERSION = "2" * 65


def build_index(
    tmp_path: Path, sections: list[SectionFrame] | None = None, save_name: str = "Example Career"
) -> ContainerIndex:
    fragment = build_container_fragment(sections, save_name=save_name)
    return read_index(fragment.write(tmp_path / "fragment.bin"))


def sections_with(**replacement_bodies: bytes) -> list[SectionFrame]:
    return [
        SectionFrame(
            section.name,
            replacement_bodies.get(section.name, section.body),
            section.extension,
            section.unlisted_frames_after,
        )
        for section in default_sections()
    ]


def unknown_build_warnings(
    caught_warnings: list[warnings.WarningMessage],
) -> list[warnings.WarningMessage]:
    return [
        caught_warning
        for caught_warning in caught_warnings
        if issubclass(caught_warning.category, UnknownBuildWarning)
    ]


def test_default_fragment_info(tmp_path: Path) -> None:
    save_info = read_save_info(build_index(tmp_path))
    assert save_info.game == "FM26"
    assert save_info.build == "26.3.2+2329565"
    assert save_info.build_number == 2329565
    assert save_info.known_build
    assert save_info.db_version == "26.2.0+0"
    assert save_info.game_date == date(2031, 3, 1)
    assert save_info.time_slot == 66
    assert save_info.save_name == "Example Career"
    assert save_info.file_name == "fragment.bin"
    assert [section.name for section in save_info.sections] == [
        "game_info",
        "memory_pools",
        "save_game_summary",
        "game_db",
        "non_pl_hist_ls",
        "humans",
        "tc_history_dt",
    ]
    first_section = save_info.sections[0]
    assert (first_section.extension, first_section.schema, first_section.file_offset) == (
        ".dat",
        46,
        26,
    )
    assert first_section.compressed_size > 0
    assert first_section.decompressed_size == len(game_info_body())
    assert dict(first_section.unknown) == {"tail0": 0, "tail1": 0}
    assert save_info.sections[-1].extension == ".cmt"
    assert dict(save_info.section_schemas) == {
        "game_info": 46,
        "memory_pools": 3,
        "save_game_summary": 29,
        "game_db": 4000,
        "non_pl_hist_ls": 5,
        "humans": 21,
        "tc_history_dt": 7,
    }


def test_longer_database_version_shifts_later_fields(tmp_path: Path) -> None:
    body = game_info_body(
        db_version="26.10.12+345", game_day_of_year=200, game_year=2045, time_slot=3
    )
    save_info = read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert save_info.db_version == "26.10.12+345"
    assert save_info.game_date == date(2045, 1, 1) + timedelta(days=199)
    assert save_info.time_slot == 3


def structured_summary_body(
    *,
    divisions: tuple[str, ...] = ("Example Division",),
    club_name: str = "",
    summary_date: bytes = packed_date(188, 2025),
    version: str = "26.3.2+2329565",
    schema: int = 29,
) -> bytes:
    """Invented fields, with variable strings before its structured clock."""
    payload = length_prefixed("EXAMPLE,SETUP") + length_prefixed(version)
    payload += struct.pack("<I", len(divisions))
    payload += b"".join(length_prefixed(division) for division in divisions)
    payload += bytes(8) + length_prefixed("Alex Example") + length_prefixed(club_name)
    payload += struct.pack("<I", 5001 if club_name else 0xFFFFFFFF) + summary_date
    return section_body(".dat", schema, payload)


@pytest.mark.parametrize("divisions", [(), ("Example Division", "Liga Fictícia")])
@pytest.mark.parametrize("club_name", ["", "Northbridge FC"])
def test_null_clock_uses_the_structured_summary_date(
    tmp_path: Path, divisions: tuple[str, ...], club_name: str
) -> None:
    sections = sections_with(
        game_info=game_info_body(game_day_of_year=1, game_year=1900, time_slot=0),
        save_game_summary=structured_summary_body(divisions=divisions, club_name=club_name),
    )
    save_info = read_save_info(build_index(tmp_path, sections))
    assert save_info.game_date == date(2025, 7, 7)
    assert save_info.time_slot == 0


@pytest.mark.parametrize(("count", "written", "expected"), [(2, 2, date(2031, 3, 2)), (3, 2, None)])
def test_fm26_summary_clock_uses_the_declared_manager_count(
    tmp_path: Path, count: int, written: int, expected: date | None
) -> None:
    sections = sections_with(
        game_info=game_info_body(game_day_of_year=1, game_year=1900, time_slot=0),
        save_game_summary=summary_with_managers(
            count, written=written, build="26.3.2+2329565", schema=29
        ),
    )
    info = read_save_info(build_index(tmp_path, sections))
    assert info.game_date == expected
    if expected is not None:
        assert info.time_slot == 12


def test_structured_summary_clock_takes_precedence_over_an_internal_clock(tmp_path: Path) -> None:
    sections = sections_with(
        game_info=game_info_body(game_day_of_year=187, game_year=2025, time_slot=70),
        save_game_summary=structured_summary_body(summary_date=packed_date(188, 2025, 18)),
    )
    info = read_save_info(build_index(tmp_path, sections))
    assert info.game_date == date(2025, 7, 7)
    assert info.time_slot == 18


def test_unrecognized_summary_keeps_both_internal_clock_fields(tmp_path: Path) -> None:
    sections = sections_with(save_game_summary=save_summary_body() + packed_date(188, 2025, 18))
    info = read_save_info(build_index(tmp_path, sections))
    assert info.game_date == date(2031, 3, 1)
    assert info.time_slot == 66


@pytest.mark.parametrize(
    "summary",
    [
        save_summary_body() + packed_date(188, 2025),
        structured_summary_body()[:-1],
        structured_summary_body(summary_date=packed_date(0, 2025)),
        structured_summary_body(summary_date=packed_date(366, 2025)),
        section_body(
            ".dat",
            29,
            length_prefixed("EXAMPLE")
            + length_prefixed("26.3.2+2329565")
            + struct.pack("<I", 0xFFFFFFFF)
            + packed_date(188, 2025),
        ),
    ],
    ids=["date-outside-structure", "truncated", "null-date", "invalid-date", "absurd-count"],
)
def test_unreadable_structured_summary_leaves_a_null_clock_unset(
    tmp_path: Path, summary: bytes
) -> None:
    sections = sections_with(
        game_info=game_info_body(game_day_of_year=1, game_year=1900, time_slot=0),
        save_game_summary=summary,
    )
    assert read_save_info(build_index(tmp_path, sections)).game_date is None


@pytest.mark.parametrize("trailing_length", [14, 47, 48, 57, 58, 304])
def test_version_is_found_whatever_length_the_next_string_has(
    tmp_path: Path, trailing_length: int
) -> None:
    body = save_summary_body(version="26.3.2+2329565", trailing_strings=("x" * trailing_length,))
    save_info = read_save_info(build_index(tmp_path, sections_with(save_game_summary=body)))
    assert save_info.build == "26.3.2+2329565"
    assert save_info.build_number == 2329565


def test_fm27_unreadable_summary_reports_decode_failure(tmp_path: Path) -> None:
    body = save_summary_body(version="27.0.1+3000001")
    with (
        pytest.warns(UnknownBuildWarning, match="save schema 29"),
        pytest.raises(ReaderCheckError, match="structured clock layout") as error_info,
    ):
        read_save_info(build_index(tmp_path, sections_with(save_game_summary=body)))
    assert ISSUES_URL in str(error_info.value)


def test_unreadable_summary_is_reported_before_other_section_signatures(
    tmp_path: Path,
) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="27.0.1+3000001"), memory_pools=bytes(16)
    )
    with (
        pytest.warns(UnknownBuildWarning, match="save schema 29"),
        pytest.raises(ReaderCheckError, match="structured clock layout"),
    ):
        read_save_info(build_index(tmp_path, sections))


def test_missing_version_is_unsupported(tmp_path: Path) -> None:
    body = save_summary_body(version="not a version")
    with pytest.raises(UnsupportedGameError):
        read_save_info(build_index(tmp_path, sections_with(save_game_summary=body)))


def test_version_without_length_prefix_is_ignored(tmp_path: Path) -> None:
    body = section_body(".dat", 29, b"xxxx26.3.2+2329565")
    with pytest.raises(UnsupportedGameError):
        read_save_info(build_index(tmp_path, sections_with(save_game_summary=body)))


@pytest.mark.parametrize("version", ["26.3.2+4294967296", "026.3.2+2329565"])
def test_a_version_the_game_cannot_write_is_not_a_version(tmp_path: Path, version: str) -> None:
    body = save_summary_body(version=version)
    with pytest.raises(UnsupportedGameError, match="no game version found"):
        read_save_info(build_index(tmp_path, sections_with(save_game_summary=body)))


def test_the_largest_u32_build_number_is_still_a_version(tmp_path: Path) -> None:
    body = save_summary_body(version="26.3.2+4294967295")
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError, match="does not match"):
        read_save_info(build_index(tmp_path, sections_with(save_game_summary=body)))


def test_unknown_fm26_build_warns_once_and_uses_fallback(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.4.0+2400000"),
        game_info=game_info_body(build_numbers=(2400000, 2400000, 2400000)),
    )
    index = build_index(tmp_path, sections)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always")
        save_info = read_save_info(index)
    build_warnings = unknown_build_warnings(caught_warnings)
    assert len(build_warnings) == 1
    assert "26.4.0" in str(build_warnings[0].message)
    assert not save_info.known_build
    assert save_info.build_number == 2400000
    assert save_info.game_date == date(2031, 3, 1)


def test_known_build_does_not_warn(tmp_path: Path) -> None:
    index = build_index(tmp_path)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always")
        save_info = read_save_info(index)
    assert unknown_build_warnings(caught_warnings) == []
    assert save_info.known_build


def test_mismatched_build_numbers_fail_checks(tmp_path: Path) -> None:
    body = game_info_body(build_numbers=(2329565, 2329565, 1))
    with pytest.raises(ReaderCheckError):
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))


def test_a_career_started_on_an_older_build_opens(tmp_path: Path) -> None:
    """The first build word is the build that started the career, which can predate the save's."""
    body = game_info_body(build_numbers=(2239191, 2329565, 2329565))
    save_info = read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert save_info.build_number == 2329565
    assert save_info.known_build
    assert save_info.game_date == date(2031, 3, 1)


def test_a_last_saved_build_word_that_differs_fails_checks(tmp_path: Path) -> None:
    body = game_info_body(build_numbers=(2329565, 2239191, 2329565))
    with pytest.raises(ReaderCheckError) as error_info:
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert "the saved-by build word holds another value" in str(error_info.value)


def test_a_26_3_1_save_is_a_known_build(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.3.1+2314564"),
        game_info=game_info_body(build_numbers=(2314564, 2314564, 2314564)),
    )
    index = build_index(tmp_path, sections)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always")
        save_info = read_save_info(index)
    assert unknown_build_warnings(caught_warnings) == []
    assert save_info.known_build
    assert save_info.game_date == date(2031, 3, 1)


def game_info_26_1_0(late_build_number_offset: int = 195) -> list[SectionFrame]:
    return sections_with(
        save_game_summary=save_summary_body(version="26.1.0+2245540", schema=28),
        game_info=game_info_body(
            build_numbers=(2245540, 2245540, 2245540),
            game_date_offset=168,
            late_build_number_offset=late_build_number_offset,
        ),
    )


def test_a_26_1_0_save_reads_its_clock_four_bytes_earlier(tmp_path: Path) -> None:
    index = build_index(tmp_path, game_info_26_1_0())
    with pytest.warns(UnknownBuildWarning):
        save_info = read_save_info(index)
    assert not save_info.known_build
    assert save_info.game_date == date(2031, 3, 1)
    assert save_info.time_slot == 66


def test_a_26_3_2_save_does_not_read_its_clock_at_the_26_1_0_offset(tmp_path: Path) -> None:
    body = game_info_body(game_date_offset=168, late_build_number_offset=195)
    # The older clock overlaps the current build's filename count, so the layout does not fit.
    with pytest.raises(ReaderCheckError, match="filename list claims"):
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))


def with_filename_count(body: bytes, count: int, db_version: str = "26.2.0+0") -> bytes:
    """`body` with the filename count the 26.3.2 layout reads replaced by `count`."""
    changed = bytearray(body)
    struct.pack_into("<I", changed, 8 + len(length_prefixed(db_version)) + 165, count)
    return bytes(changed)


@pytest.mark.parametrize("count", [257, 65536, 0xFFFFFFFF])
def test_an_implausible_filename_count_reports_a_layout_mismatch_not_damage(
    tmp_path: Path, count: int
) -> None:
    body = with_filename_count(game_info_body(), count)
    with pytest.raises(ReaderCheckError) as error_info:
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    message = str(error_info.value)
    assert message == (
        f"fragment.bin: game_info does not match build 26.3.2+2329565 (its filename list claims "
        f"{count} entries, more than the 256 fmsave allows), so the save layout differs from "
        f"what fmsave expects. Please report it at {ISSUES_URL}"
    )
    assert "damaged" not in message
    assert RETRY_HINT not in message


def test_the_largest_filename_count_allowed_still_reads(tmp_path: Path) -> None:
    body = game_info_body(filenames=("example.dat",) * 256)
    save_info = read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert save_info.game_date == date(2031, 3, 1)


def test_a_26_1_0_late_build_word_past_its_window_fails_checks(tmp_path: Path) -> None:
    index = build_index(tmp_path, game_info_26_1_0(late_build_number_offset=240))
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError):
        read_save_info(index)


@pytest.mark.parametrize("build", ["26.1.3+2266940", "26.9.0+2500000"])
@pytest.mark.parametrize("late_build_offset", [195, 202])
def test_unregistered_build_recognizes_the_older_metadata_shape(
    tmp_path: Path, build: str, late_build_offset: int
) -> None:
    build_number = int(build.split("+")[1])
    sections = sections_with(
        save_game_summary=save_summary_body(version=build),
        game_info=game_info_body(
            db_version="26.10.12+345",
            build_numbers=(2245540, build_number, build_number),
            game_date_offset=168,
            late_build_number_offset=late_build_offset,
        ),
    )
    with pytest.warns(UnknownBuildWarning):
        info = read_save_info(build_index(tmp_path, sections))
    assert info.build == build
    assert not info.known_build
    assert info.db_version == "26.10.12+345"
    assert info.game_date == date(2031, 3, 1)
    assert info.time_slot == 66


@pytest.mark.parametrize("clock_offset", [168, 172])
def test_unregistered_metadata_accepts_an_explicit_unset_clock(
    tmp_path: Path, clock_offset: int
) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"),
        game_info=game_info_body(
            build_numbers=(2500000, 2500000, 2500000),
            game_date_offset=clock_offset,
            game_day_of_year=1,
            game_year=1900,
            time_slot=0,
        ),
    )
    with pytest.warns(UnknownBuildWarning):
        info = read_save_info(build_index(tmp_path, sections))
    assert info.game_date is None
    assert info.time_slot == 0


@pytest.mark.parametrize("clock_offset", [168, 172])
@pytest.mark.parametrize("damage", ["count", "length", "truncated", "encoding", "extra-bytes"])
def test_unregistered_metadata_requires_a_complete_migration_list(
    tmp_path: Path, clock_offset: int, damage: str
) -> None:
    body = bytearray(
        game_info_body(build_numbers=(2500000, 2500000, 2500000), game_date_offset=clock_offset)
    )
    count_at = 12 + len("26.2.0+0") + 206
    if damage == "count":
        struct.pack_into("<I", body, count_at, 0xFFFFFFFF)
    elif damage == "length":
        struct.pack_into("<I", body, count_at + 4, 0xFFFFFFFF)
    elif damage == "truncated":
        del body[-1:]
    elif damage == "encoding":
        body[count_at + 8] = 0xFF
    else:
        body.extend(bytes(4))
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"), game_info=bytes(body)
    )
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError):
        read_save_info(build_index(tmp_path, sections))


def test_unregistered_metadata_rejects_ambiguous_clocks(tmp_path: Path) -> None:
    body = bytearray(game_info_body(build_numbers=(2500000, 2500000, 2500000)))
    base = 12 + len("26.2.0+0")
    # Both observed clock positions contain valid dates; the filename count remains zero.
    body[base + 168 : base + 172] = packed_date(256, 2031)
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"), game_info=bytes(body)
    )
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError, match="ambiguous"):
        read_save_info(build_index(tmp_path, sections))


def test_unregistered_metadata_does_not_scan_for_an_arbitrary_clock(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"),
        game_info=game_info_body(build_numbers=(2500000, 2500000, 2500000), game_date_offset=180),
    )
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError):
        read_save_info(build_index(tmp_path, sections))


def test_unregistered_metadata_walks_variable_filenames(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"),
        game_info=game_info_body(
            build_numbers=(2500000, 2500000, 2500000),
            filenames=("Example Tool.exe", "Пример.tmp", "x" * 300),
            migration_names=("EXAMPLE_PATCH_fm26", "EXAMPLE_OTHER_PATCH"),
        ),
    )
    with pytest.warns(UnknownBuildWarning):
        info = read_save_info(build_index(tmp_path, sections))
    assert info.game_date == date(2031, 3, 1)
    assert info.time_slot == 66
    assert not info.known_build


def test_unregistered_metadata_checks_past_a_false_late_build_marker(tmp_path: Path) -> None:
    body = bytearray(game_info_body(build_numbers=(2500000, 2500000, 2500000)))
    base = 12 + len("26.2.0+0")
    struct.pack_into("<II", body, base + 180, 2500000, 0xFFFFFFFF)
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"), game_info=bytes(body)
    )
    with pytest.warns(UnknownBuildWarning):
        info = read_save_info(build_index(tmp_path, sections))
    assert info.game_date == date(2031, 3, 1)
    assert info.time_slot == 66


def test_unregistered_metadata_does_not_borrow_another_schema(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"),
        game_info=game_info_body(
            build_numbers=(2500000, 2500000, 2500000), game_date_offset=168, schema=47
        ),
    )
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError):
        read_save_info(build_index(tmp_path, sections))


def test_unregistered_metadata_rejects_a_wrong_saved_by_build_word(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.9.0+2500000"),
        game_info=game_info_body(build_numbers=(2245540, 2245540, 2500000), game_date_offset=168),
    )
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError):
        read_save_info(build_index(tmp_path, sections))


def test_late_build_number_three_bytes_earlier_still_matches(tmp_path: Path) -> None:
    body = game_info_body(late_build_number_offset=199)
    save_info = read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert save_info.build_number == 2329565
    assert save_info.known_build
    assert save_info.game_date == date(2031, 3, 1)


def test_late_build_number_past_its_window_fails_checks(tmp_path: Path) -> None:
    body = game_info_body(late_build_number_offset=244)
    with pytest.raises(ReaderCheckError) as error_info:
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert "no late build word sits inside its window" in str(error_info.value)


@pytest.mark.parametrize(
    "filenames", [("Example Tool.exe", "Example Tool.tmp"), ("",), ("Пример.exe",)]
)
def test_filename_list_shifts_the_clock_and_build_window(
    tmp_path: Path, filenames: tuple[str, ...]
) -> None:
    body = game_info_body(filenames=filenames)
    info = read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert info.game_date == date(2031, 3, 1)
    assert info.time_slot == 66
    assert info.build_number == 2329565


def test_filename_contents_are_not_searched_for_a_clock_or_build(tmp_path: Path) -> None:
    # A valid-looking clock and build inside a string must not replace the structured fields.
    build = 0x00232323  # All bytes are valid UTF-8, so this is valid stored text.
    body = bytearray(game_info_body(filenames=("x" * 44,), build_numbers=(build, build, 1)))
    base = 12 + len("26.2.0+0")
    body[base + 173 : base + 177] = packed_date(60, 2055)
    struct.pack_into("<I", body, base + 180, build)
    summary = save_summary_body(version=f"26.9.0+{build}")
    with (
        pytest.warns(UnknownBuildWarning),
        pytest.raises(ReaderCheckError, match="no late build word"),
    ):
        read_save_info(
            build_index(tmp_path, sections_with(game_info=bytes(body), save_game_summary=summary))
        )


# An implausible count is a layout mismatch rather than damage; see
# test_an_implausible_filename_count_reports_a_layout_mismatch_not_damage.
@pytest.mark.parametrize("kind", ["length", "truncated", "encoding"])
def test_malformed_filename_list_is_rejected(tmp_path: Path, kind: str) -> None:
    body = bytearray(game_info_body(filenames=("Example.exe",)))
    count_at = 12 + len("26.2.0+0") + 165
    if kind == "length":
        struct.pack_into("<I", body, count_at + 4, 0xFFFFFFFF)
    elif kind == "truncated":
        del body[count_at + 9 :]
    else:
        body[count_at + 8] = 0xFF
    with pytest.raises(CorruptSaveError, match="game_info is damaged"):
        read_save_info(build_index(tmp_path, sections_with(game_info=bytes(body))))


FM27_BUILD = "27.0.0+2486695"
UNREGISTERED_FM27_BUILD = "27.1.0+3000001"


def fm27_game_info_body(
    build: str, filenames: tuple[str, ...], *, list_after_db_version: int = 167
) -> bytes:
    """Invented schema-47 fields; the filename count sits seven bytes before the clock."""
    number = int(build.split("+")[1])
    return game_info_body(
        db_version="26.2.0+0",
        build_numbers=(2329565, number, number),
        schema=47,
        game_date_offset=list_after_db_version + 7,
        late_build_number_offset=list_after_db_version + 215,
        migration_names=("EXAMPLE_PATCH_fm27",),
        filenames=filenames,
    )


def read_fm27_info(tmp_path: Path, build: str, game_info: bytes) -> SaveInfo:
    summary = structured_summary_body(
        club_name="Northbridge FC", summary_date=packed_date(61, 2031), version=build, schema=31
    )
    sections = sections_with(game_info=game_info, save_game_summary=summary)
    with pytest.warns(UnknownBuildWarning, match="FM27 coverage"):
        return read_save_info(build_index(tmp_path, sections))


@pytest.mark.parametrize("count", (0, 1, 2, 3))
def test_fm27_summary_clock_follows_all_manager_entries(tmp_path: Path, count: int) -> None:
    summary = summary_with_managers(count, written=max(1, count))
    with pytest.warns(UnknownBuildWarning, match="FM27 coverage"):
        info = fm27_info_with_summary(tmp_path, summary)
    assert (info.game_date, info.time_slot) == (date(2031, 3, 2), 12)


@pytest.mark.parametrize(
    ("info_id", "summary_id", "expected"),
    ((76543, 76543, 76543), (76543, 87654, None), (0, 0, None), (0xFFFFFFFF, 0xFFFFFFFF, None)),
)
def test_fm27_career_id_requires_matching_metadata(
    tmp_path: Path, info_id: int, summary_id: int, expected: int | None
) -> None:
    summary = summary_with_managers(2, career_id=summary_id)
    game_info = bytearray(fm27_game_info_body(FM27_BUILD, ("example.fm",)))
    struct.pack_into("<I", game_info, 8 + 4 + len("26.2.0+0") + 16, info_id)
    sections = sections_with(game_info=bytes(game_info), save_game_summary=summary)
    with pytest.warns(UnknownBuildWarning, match="FM27 coverage"):
        info = read_save_info(build_index(tmp_path, sections))
    assert info.career_id == expected
    assert (info.game_date, info.time_slot) == (date(2031, 3, 2), 12)


def test_fm27_summary_clock_rejects_a_manager_list_cut_short(tmp_path: Path) -> None:
    with pytest.raises(ReaderCheckError, match="structured clock layout"):
        fm27_info_with_summary(tmp_path, summary_with_managers(3, written=2))


def summary_with_managers(
    count: int,
    *,
    written: int | None = None,
    build: str = FM27_BUILD,
    schema: int = 31,
    career_id: int = 0,
) -> bytes:
    payload = length_prefixed("EXAMPLE,SETUP") + length_prefixed(build)
    payload += struct.pack("<I", 1) + length_prefixed("Example Division")
    payload += struct.pack("<BIHB", 0, career_id, 0, count)
    for i in range(count if written is None else written):
        payload += length_prefixed(f"Manager Example {i}") + length_prefixed(f"Club Example {i}")
        payload += struct.pack("<I", 5100 + i)
    payload += packed_date(61, 2031, 12)
    return section_body(".dat", schema, payload)


def fm27_info_with_summary(tmp_path: Path, summary: bytes) -> SaveInfo:
    return read_save_info(
        build_index(
            tmp_path,
            sections_with(
                save_game_summary=summary,
                game_info=fm27_game_info_body(FM27_BUILD, ()),
            ),
        )
    )


@pytest.mark.parametrize("build", [FM27_BUILD, UNREGISTERED_FM27_BUILD])
@pytest.mark.parametrize(
    "filenames", [(), ("Example Tool.dll",), ("Example Tool.exe", "Пример.tmp")]
)
def test_an_fm27_filename_list_sits_two_bytes_later_than_on_fm26(
    tmp_path: Path, build: str, filenames: tuple[str, ...]
) -> None:
    # Two more one-byte flags come before the list than on FM26; the database version is FM26's.
    body = fm27_game_info_body(build, filenames)
    info = read_fm27_info(tmp_path, build, body)
    assert info.known_build == (build == FM27_BUILD)
    assert info.db_version == "26.2.0+0"
    assert info.game_date == date(2031, 3, 2)
    layout = fm27.GAME_INFO
    version = version_module.GameVersion(27, build, int(build.split("+")[1]))
    facts = version_module.checked_game_info_candidate(body, layout, version, "fragment.bin")
    assert (facts.game_date, facts.time_slot) == (date(2031, 3, 1), 66)


@pytest.mark.parametrize("build", [FM27_BUILD, UNREGISTERED_FM27_BUILD])
def test_an_fm27_filename_list_at_the_fm26_offset_does_not_fit(tmp_path: Path, build: str) -> None:
    body = fm27_game_info_body(build, ("Example Tool.dll",), list_after_db_version=165)
    sections = sections_with(
        game_info=body,
        save_game_summary=structured_summary_body(version=build, schema=31),
    )
    with pytest.raises(ReaderCheckError, match="game_info"):
        read_save_info(build_index(tmp_path, sections))


def test_game_info_decode_failure_on_unknown_build_fails_checks(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.4.0+2400000"),
        game_info=game_info_body(
            db_version=OVERLONG_DB_VERSION, build_numbers=(2400000, 2400000, 2400000)
        ),
    )
    index = build_index(tmp_path, sections)
    with pytest.warns(UnknownBuildWarning), pytest.raises(ReaderCheckError) as error_info:
        read_save_info(index)
    assert ISSUES_URL in str(error_info.value)


def test_game_info_decode_failure_with_inexact_layout_fails_checks(tmp_path: Path) -> None:
    body = game_info_body(db_version=OVERLONG_DB_VERSION, schema=47)
    with pytest.raises(ReaderCheckError) as error_info:
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    assert ISSUES_URL in str(error_info.value)


def test_game_info_decode_failure_on_known_build_and_exact_layout_is_corrupt(
    tmp_path: Path,
) -> None:
    body = game_info_body(db_version=OVERLONG_DB_VERSION)
    with pytest.raises(CorruptSaveError) as error_info:
        read_save_info(build_index(tmp_path, sections_with(game_info=body)))
    message = str(error_info.value)
    assert message.startswith(
        "fragment.bin: game_info is damaged or was being written "
        "(string at offset 8 claims 65 bytes, more than the 64 allowed)"
    )
    assert message.endswith(RETRY_HINT)
    assert isinstance(error_info.value.__cause__, CorruptSaveError)


def test_bad_section_signature_is_corrupt(tmp_path: Path) -> None:
    sections = default_sections() + [SectionFrame("broken_example", bytes(16))]
    with pytest.raises(CorruptSaveError):
        read_save_info(build_index(tmp_path, sections))


def test_unknown_game_info_schema_uses_fallback_layout(tmp_path: Path) -> None:
    save_info = read_save_info(
        build_index(tmp_path, sections_with(game_info=game_info_body(schema=47)))
    )
    assert save_info.section_schemas["game_info"] == 47
    assert save_info.game_date == date(2031, 3, 1)


def test_unknown_build_warning_from_a_direct_call_points_at_the_caller(tmp_path: Path) -> None:
    sections = sections_with(
        save_game_summary=save_summary_body(version="26.4.0+2400000"),
        game_info=game_info_body(build_numbers=(2400000, 2400000, 2400000)),
    )
    index = build_index(tmp_path, sections)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always")
        read_save_info(index)
    build_warnings = unknown_build_warnings(caught_warnings)
    assert len(build_warnings) == 1
    assert build_warnings[0].filename == __file__


def test_save_info_survives_pickle_and_deepcopy(tmp_path: Path) -> None:
    save_info = read_save_info(build_index(tmp_path))
    for copied_info in (pickle.loads(pickle.dumps(save_info)), copy.deepcopy(save_info)):
        assert copied_info == save_info
        assert copied_info.section_schemas == dict(save_info.section_schemas)
        assert copied_info.sections[0].unknown == {"tail0": 0, "tail1": 0}


def test_save_info_holds_the_summary_strings_in_file_order(tmp_path: Path) -> None:
    save_info = read_save_info(build_index(tmp_path))
    assert save_info.summary_strings == (
        "Alex Example",
        "Example League",
        "26.3.2+2329565",
        "Northbridge FC",
    )
    copied_info = pickle.loads(pickle.dumps(save_info))
    assert copied_info.summary_strings == save_info.summary_strings


def test_summary_is_read_once_for_the_version_and_the_strings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = build_index(tmp_path)
    section_reads: list[str] = []
    original_read_section = version_module.read_section

    def counting_read_section(container_index: ContainerIndex, name: str) -> bytes:
        section_reads.append(name)
        return original_read_section(container_index, name)

    monkeypatch.setattr(version_module, "read_section", counting_read_section)
    save_info = read_save_info(index)
    assert section_reads.count("save_game_summary") == 1
    assert "Northbridge FC" in save_info.summary_strings


def test_save_info_repr_hides_folder_save_name_and_sections(tmp_path: Path) -> None:
    fragment_path = build_container_fragment(save_name="Example Career").write(
        tmp_path / "privatefolder" / "fragment.bin"
    )
    description = repr(read_save_info(read_index(fragment_path)))
    assert "privatefolder" not in description
    assert "Example Career" not in description
    assert "SectionInfo" not in description


def test_save_info_is_immutable(tmp_path: Path) -> None:
    save_info = read_save_info(build_index(tmp_path))
    with pytest.raises(AttributeError):
        save_info.game = "FM99"  # type: ignore[misc]
    with pytest.raises(TypeError):
        save_info.section_schemas["game_info"] = 1  # type: ignore[index]


@pytest.mark.parametrize("section_name", ["save_game_summary", "game_info"])
def test_a_metadata_section_past_its_cap_is_corrupt_before_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section_name: str
) -> None:
    body = {"save_game_summary": save_summary_body(), "game_info": game_info_body()}[section_name]
    padded_body = body + bytes(version_module.MAX_METADATA_SECTION_BYTES + 1 - len(body))
    index = build_index(tmp_path, sections_with(**{section_name: padded_body}))
    section_reads: list[str] = []
    original_read_section = version_module.read_section

    def counting_read_section(container_index: ContainerIndex, name: str) -> bytes:
        section_reads.append(name)
        return original_read_section(container_index, name)

    monkeypatch.setattr(version_module, "read_section", counting_read_section)
    with pytest.raises(CorruptSaveError, match=f"section '{section_name}' declares"):
        read_save_info(index)
    assert section_name not in section_reads


def test_a_metadata_section_at_its_cap_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(version_module, "MAX_METADATA_SECTION_BYTES", 4096)
    summary = save_summary_body()
    game_info = game_info_body()
    sections = sections_with(
        save_game_summary=summary + bytes(4096 - len(summary)),
        game_info=game_info + bytes(4096 - len(game_info)),
    )
    assert read_save_info(build_index(tmp_path, sections)).build == "26.3.2+2329565"
