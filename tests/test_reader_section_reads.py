"""What a cold call to each public reader decompresses, counted section by section.

A section is decompressed where its borrow starts, so counting the reads counts the
decompressions. Two readers shipped a cold call that decompressed the several-hundred-megabyte
game database twice, both times because a lookup that reads it too was called just outside the
borrow instead of just inside it; both were caught by eye rather than by a test. This file pins
the whole picture for every reader fmsave has, so the next one cannot pass unnoticed: a reader
that opens a second borrow of a section it already holds, or reaches for a section it has no
business in, changes a number here.

The pinned cold counts use one freshly opened save, one reader, and nothing cached. They are
not performance targets; they are the shape of the call, and a change to one is a change that
has to be made deliberately.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

import fmsave
from fmsave import _context as context_module
from fmsave._container import ContainerIndex, DirectoryEntry, FrameSpan
from fmsave._context import SaveContext
from fmsave.readers import season_history as season_history_module
from fmsave.readers import season_stats as season_stats_module
from tests.fixtures.career import career_fragment
from tests.fixtures.season_history import history_archive, history_index, history_unit
from tests.test_officials import official_bytes

GAME_DB = "game_db"
HUMANS = "humans"
SAVE_SUMMARY = "save_game_summary"
SPAN = "region:unlisted_after_non_pl_hist_ls"
# One frame of the span decompressed on its own, as the season statistics are.
SPAN_FRAME = "frame:unlisted_after_non_pl_hist_ls"
FEEDER = "feeder_man"
JOB_CENTRE = "job_centre"
INJURY_MANAGER = "injury_manager"
TRAINING = "training_man"
TACTICS = "tactics_man"
SEASON_READERS = {
    "player_season_stats": season_stats_module,
    "player_season_history": season_history_module,
}

# Every public reader, with what one cold call decompresses and how many per-match entries it
# reads. A reader absent from a section's entry never touches that section.
READER_SECTION_READS: dict[str, tuple[dict[str, int], int]] = {
    "clubs": ({GAME_DB: 1}, 0),
    "players": ({GAME_DB: 1}, 0),
    "contracts": ({GAME_DB: 1}, 0),
    "suspensions": ({GAME_DB: 1}, 0),
    "managed_clubs": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1}, 0),
    "stages": ({GAME_DB: 1}, 0),
    "competitions": ({GAME_DB: 1}, 0),
    "nations": ({GAME_DB: 1}, 0),
    "fixtures": ({GAME_DB: 1, SPAN: 1}, 0),
    "officials": ({GAME_DB: 1}, 0),
    "league_tables": ({GAME_DB: 1, SPAN: 1}, 0),
    "transfer_windows": ({GAME_DB: 1}, 0),
    "competition_rules": ({GAME_DB: 1, SPAN: 1}, 0),
    "player_match_stats": ({GAME_DB: 1}, 0),
    "player_season_stats": ({GAME_DB: 1, SPAN_FRAME: 1}, 0),
    "player_season_history": ({GAME_DB: 1, SPAN_FRAME: 1, "player_stats_hist_dt": 1}, 0),
    "stadiums": ({GAME_DB: 1, SPAN: 1}, 0),
    "finances": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1}, 0),
    "sponsorships": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1}, 0),
    "affiliates": ({GAME_DB: 1, FEEDER: 1}, 0),
    "job_vacancies": ({GAME_DB: 1, JOB_CENTRE: 1}, 0),
    "staff": ({GAME_DB: 1, HUMANS: 1}, 0),
    "staff_lists": ({GAME_DB: 1, HUMANS: 1}, 0),
    # The injury type names live in the per-match entries and nowhere else, so this is the one
    # reader that decompresses no section at all.
    "injury_types": ({}, 2),
    "injuries": ({GAME_DB: 1, INJURY_MANAGER: 1}, 2),
    "training": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1, TRAINING: 1}, 0),
    "mentoring": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1, TRAINING: 1}, 0),
    "tactics": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1, TACTICS: 1}, 0),
    "set_pieces": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1, TACTICS: 1}, 0),
    "selections": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1, TACTICS: 1}, 0),
    "captaincy": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1, TACTICS: 1}, 0),
    "facilities": ({GAME_DB: 1, HUMANS: 1, SAVE_SUMMARY: 1}, 0),
}


@pytest.fixture(scope="module")
def career_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One career fragment for the whole module; every test here only reads it."""
    return career_fragment(
        extra_staff=official_bytes(),
        history_archive_section=history_archive([history_unit(starts=1, minutes=90)]),
        history_index_section=history_index([(0,)]),
        player_history_selectors=(0, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
    ).write(tmp_path_factory.mktemp("section reads") / "career.bin")


class ReadCounter:
    """Counts what a call decompresses, by section name and by per-match entry."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sections_read: list[str] = []
        self.match_entries_read: list[str] = []
        read_section = context_module.read_section
        read_region_frames = context_module.read_region_frames
        read_directory_entry = context_module.read_directory_entry
        read_chosen_region_frames = season_stats_module.read_chosen_region_frames

        def counting_read_section(container_index: ContainerIndex, name: str) -> bytes:
            self.sections_read.append(name)
            return read_section(container_index, name)

        def counting_read_region_frames(
            container_index: ContainerIndex, region_name: str
        ) -> Iterator[bytes]:
            self.sections_read.append(f"region:{region_name}")
            return read_region_frames(container_index, region_name)

        def counting_read_directory_entry(
            container_index: ContainerIndex, entry: DirectoryEntry
        ) -> bytes:
            self.match_entries_read.append(f"{entry.name}{entry.extension}")
            return read_directory_entry(container_index, entry)

        def counting_read_chosen_region_frames(
            container_index: ContainerIndex, region_name: str, spans: Iterable[FrameSpan]
        ) -> Iterator[bytes]:
            for frame_bytes in read_chosen_region_frames(container_index, region_name, spans):
                self.sections_read.append(f"frame:{region_name}")
                yield frame_bytes

        monkeypatch.setattr(context_module, "read_section", counting_read_section)
        for season_module in (season_stats_module, season_history_module):
            monkeypatch.setattr(
                season_module, "read_chosen_region_frames", counting_read_chosen_region_frames
            )
        monkeypatch.setattr(context_module, "read_region_frames", counting_read_region_frames)
        monkeypatch.setattr(context_module, "read_directory_entry", counting_read_directory_entry)

    def section_counts(self) -> dict[str, int]:
        return dict(Counter(self.sections_read))


@pytest.mark.parametrize("reader_name", sorted(READER_SECTION_READS))
def test_a_cold_reader_call_decompresses_each_section_the_pinned_number_of_times(
    career_path: Path, monkeypatch: pytest.MonkeyPatch, reader_name: str
) -> None:
    expected_sections, expected_match_entries = READER_SECTION_READS[reader_name]
    counter = ReadCounter(monkeypatch)

    with fmsave.open(career_path) as career_save:
        rows = getattr(career_save, reader_name)()
        assert len(rows) > 0, reader_name

    assert counter.section_counts() == expected_sections
    assert len(counter.match_entries_read) == expected_match_entries


@pytest.mark.parametrize("reader_name", SEASON_READERS)
@pytest.mark.parametrize(
    ("preload", "game_db_reads"),
    [
        pytest.param(("clubs",), 1, id="clubs-first"),
        pytest.param(("players",), 0, id="players-first"),
        pytest.param(("clubs", "players"), 0, id="clubs-then-players"),
        pytest.param(("players", "clubs"), 0, id="players-then-clubs"),
    ],
)
def test_a_first_season_read_reuses_cached_player_and_club_data(
    career_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reader_name: str,
    preload: tuple[str, ...],
    game_db_reads: int,
) -> None:
    with fmsave.open(career_path, strict=True) as cold_save:
        cold_rows = getattr(cold_save, reader_name)()
        cold_check = cold_save._reader_check(reader_name)
    assert len(cold_rows) > 0
    assert cold_check is not None

    with fmsave.open(career_path, strict=True) as warm_save:
        for dependency in preload:
            getattr(warm_save, dependency)()
        counter = ReadCounter(monkeypatch)
        assert getattr(warm_save, reader_name)() == cold_rows
        assert warm_save._reader_check(reader_name) == cold_check

    reads = counter.section_counts()
    assert reads.pop(GAME_DB, 0) == game_db_reads
    expected_sections, _ = READER_SECTION_READS[reader_name]
    assert reads == {name: count for name, count in expected_sections.items() if name != GAME_DB}
    assert counter.match_entries_read == []


@pytest.mark.parametrize("reader_name", SEASON_READERS)
def test_a_first_season_read_rechecks_the_save_after_reading_the_span(
    career_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader_name: str
) -> None:
    save_path = tmp_path / "changing career.bin"
    original_bytes = career_path.read_bytes()
    save_path.write_bytes(original_bytes)
    counter = ReadCounter(monkeypatch)
    season_module = SEASON_READERS[reader_name]
    read_frames = season_module.read_chosen_region_frames

    def read_then_change_header(
        container_index: ContainerIndex, region_name: str, spans: Iterable[FrameSpan]
    ) -> Iterator[bytes]:
        yield from read_frames(container_index, region_name, spans)
        status = save_path.stat()
        with save_path.open("r+b") as handle:
            handle.write(bytes([original_bytes[0] ^ 0xFF]))
        os.utime(save_path, ns=(status.st_atime_ns, status.st_mtime_ns))

    monkeypatch.setattr(season_module, "read_chosen_region_frames", read_then_change_header)
    with fmsave.open(save_path) as career_save:
        career_save.players()
        career_save.clubs()
        counter.sections_read.clear()
        with pytest.raises(fmsave.SaveChangedError):
            getattr(career_save, reader_name)()

    assert "player_stats_hist_dt" not in counter.sections_read


def test_every_reader_validate_runs_has_a_pinned_read_count(career_path: Path) -> None:
    """The pinned readers are exactly the ones `validate` runs, so a new one cannot skip this.

    A reader added to `validate_save` without a line above would otherwise never have its cold
    call counted, which is how the two doubled decompressions went unnoticed in the first
    place.
    """
    with fmsave.open(career_path) as career_save:
        report = fmsave.validate_save(career_save)

    assert sorted(reader.reader for reader in report.readers) == sorted(READER_SECTION_READS)


def test_a_failing_pass_is_decoded_once_however_many_readers_want_it(
    career_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that fails costs what it costs once, not once per reader that asked for it.

    Six of the readers `validate` runs share the player pass. While a failed build stored
    nothing, each of them paid to decode it again and fail again, so the slowest run of all
    was the one over a save fmsave cannot read.
    """
    builder_calls: list[int] = []

    def failing_build(self: object) -> object:
        builder_calls.append(1)
        raise fmsave.CorruptSaveError("fictional failure")

    monkeypatch.setattr(SaveContext, "_build_player_records", failing_build)

    with fmsave.open(career_path) as career_save:
        report = fmsave.validate_save(career_save)

    assert builder_calls == [1]
    failed_readers = [reader.reader for reader in report.readers if reader.status != "ok"]
    assert len(failed_readers) > 1, failed_readers


def test_a_warm_second_call_decompresses_nothing(
    career_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tables are cached, so calling every reader twice reads no section a second time."""
    counter = ReadCounter(monkeypatch)

    with fmsave.open(career_path) as career_save:
        for reader_name in READER_SECTION_READS:
            getattr(career_save, reader_name)()
        first_pass_counts = counter.section_counts()
        first_pass_entries = len(counter.match_entries_read)
        for reader_name in READER_SECTION_READS:
            getattr(career_save, reader_name)()

    assert counter.section_counts() == first_pass_counts
    assert len(counter.match_entries_read) == first_pass_entries
