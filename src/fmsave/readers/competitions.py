"""Competitions, collected from the stage table, and the editor database id of each.

The stage table determines which competitions this reader returns. One `Competition` is
built per distinct competition id the stage table carries, in ascending id.

The name is the one field no save can fill, because the game renders competition names from
its own installed database. A name therefore arrives only from a user-supplied map, and that
map is keyed on the **editor database id** rather than on the competition id, since the
database id is what every source outside the save is keyed on and is the same value on every
save. Recovering it is what this module adds: elsewhere in `game_db` the save writes records
that pair a stage-space entity id with its database id, and those records cover every entity
in that space, so the map they give is restricted to the ids the stage table calls
competitions and is never read as a list of competitions in its own right.

`CompetitionIndex.name_for` is the single lookup every other reader uses to denormalise a
`competition_name`, so no reader repeats the rule.
"""

from __future__ import annotations

import functools
import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass, replace

from fmsave._layouts import CompetitionIdPairLayout, find_layout
from fmsave._reader_stats import CompetitionStats
from fmsave._scan import decode_date
from fmsave.models.competitions import Competition
from fmsave.readers._common import GAME_DB_SECTION, build_gap_padded_struct
from fmsave.readers.stages import StageIndex


@dataclass(frozen=True, slots=True, repr=False)
class CompetitionIndex:
    """Every competition the stage table names, with the lookups other readers join through.

    One index is cached and shared by every reader of a save: never mutate its mappings.

    Attributes:
        competitions: Every competition, in ascending competition id.
        competition_by_id: The competition for each competition id.
        database_id_by_competition_id: The editor database id of each competition that has
            one.
        stats: What the index counted, for the competition checks.
    """

    competitions: tuple[Competition, ...]
    competition_by_id: Mapping[int, Competition]
    database_id_by_competition_id: Mapping[int, int]
    stats: CompetitionStats

    def name_for(self, competition_id: int | None) -> str | None:
        """The name of a competition, or None for an unknown id, no id, or an unnamed one."""
        if competition_id is None:
            return None
        competition = self.competition_by_id.get(competition_id)
        return None if competition is None else competition.name

    def __repr__(self) -> str:
        return (
            f"<fmsave CompetitionIndex {len(self.competitions)} competitions, "
            f"{len(self.database_id_by_competition_id)} with a database id>"
        )


@dataclass(frozen=True, slots=True)
class _IdPairScan:
    """Everything the id-pair search needs from a `CompetitionIdPairLayout`, derived once.

    `words_struct` unpacks the three words from the record start. `lowest_offset` and
    `highest_offset_end` bound the prefix and the bytes checked after the marker match.
    """

    marker: re.Pattern[bytes]
    marker_offset: int
    words_struct: struct.Struct
    words_start: int
    entity_id_index: int
    uid_index: int
    database_id_index: int
    lowest_entity_id: int
    highest_entity_id: int
    lowest_database_id: int
    highest_database_id: int
    constant_bytes: tuple[tuple[int, int], ...]
    lowest_offset: int
    highest_offset_end: int


@functools.cache
def _id_pair_scan(layout: CompetitionIdPairLayout) -> _IdPairScan:
    """The layout's derived struct and bounds, built on first use for each layout.

    Raises:
        ValueError: The marker is empty, two words overlap, or an id range's upper
            bound is below its lower bound.
    """
    if not layout.marker_pattern:
        raise ValueError("the id-pair marker must not be empty")
    words_struct, words_start, index_by_name = build_gap_padded_struct(
        [
            (layout.entity_id_offset, "I", "entity_id"),
            (layout.uid_offset, "I", "uid"),
            (layout.database_id_offset, "I", "database_id"),
        ]
    )
    lowest_entity_id, highest_entity_id = layout.entity_id_range
    lowest_database_id, highest_database_id = layout.database_id_range
    if highest_entity_id < lowest_entity_id or highest_database_id < lowest_database_id:
        raise ValueError("an id range's upper bound is below its lower bound")
    constant_offsets = [offset for offset, _value in layout.constant_bytes]
    words_end = words_start + words_struct.size
    return _IdPairScan(
        marker=re.compile(layout.marker_pattern, re.DOTALL),
        marker_offset=layout.marker_offset,
        words_struct=words_struct,
        words_start=words_start,
        entity_id_index=index_by_name["entity_id"],
        uid_index=index_by_name["uid"],
        database_id_index=index_by_name["database_id"],
        lowest_entity_id=lowest_entity_id,
        highest_entity_id=highest_entity_id,
        lowest_database_id=lowest_database_id,
        highest_database_id=highest_database_id,
        constant_bytes=layout.constant_bytes,
        lowest_offset=min(
            -layout.prefix_bytes, -len(layout.editor_id_prefix), words_start, *constant_offsets
        ),
        highest_offset_end=max([words_end, *(offset + 1 for offset in constant_offsets)]),
    )


def find_competition_id_pair_layout(
    game_db_schema: int | None, build: str
) -> CompetitionIdPairLayout:
    """Look up the id-pair layout for a `game_db` schema, falling back to the build."""
    match = find_layout(CompetitionIdPairLayout, GAME_DB_SECTION, game_db_schema, build)
    if not match.exact and match.layout.compact_tail_stride is not None:
        return replace(match.layout, compact_tail_stride=None)
    return match.layout


def _compact_tail_id(
    game_db: bytes,
    layout: CompetitionIdPairLayout,
    scan: _IdPairScan,
    last_competition_id: int,
    anchor_offsets: Mapping[int, int | None],
    claims: Mapping[int, set[int]],
) -> int | None:
    """Read a terminal footer only as the continuation of two fully checked compact records."""
    stride = layout.compact_tail_stride
    uid_minimum = layout.editor_uid_minimum
    if stride is None or uid_minimum is None:
        return None
    if not scan.lowest_entity_id <= last_competition_id <= scan.highest_entity_id:
        return None
    previous = anchor_offsets.get(last_competition_id - 1)
    earlier = anchor_offsets.get(last_competition_id - 2)
    if previous is None or earlier is None or previous - earlier != stride:
        return None
    final = previous + stride
    if final + scan.words_start + scan.words_struct.size > len(game_db):
        return None
    words_at = scan.words_struct.unpack_from
    final_words = words_at(game_db, final + scan.words_start)
    uid: int = final_words[scan.uid_index]
    if (
        final_words[scan.entity_id_index] != last_competition_id
        or final_words[scan.database_id_index] != uid
        or not uid_minimum <= uid <= scan.highest_database_id
    ):
        return None
    for row_offset, expected_uid in ((earlier, uid - 2), (previous, uid - 1)):
        words = words_at(game_db, row_offset + scan.words_start)
        if words[scan.uid_index] != expected_uid or words[scan.database_id_index] != expected_uid:
            return None
    footer_prefix = game_db[final - layout.prefix_bytes : final]
    if not footer_prefix.startswith(b"\xff" * 16) or any(
        game_db[row - layout.prefix_bytes : row] != footer_prefix for row in (earlier, previous)
    ):
        return None
    return None if any(uid in values for values in claims.values()) else uid


def locate_competition_database_ids(
    game_db: bytes,
    layout: CompetitionIdPairLayout,
    *,
    last_competition_id: int | None = None,
) -> dict[int, int]:
    """The editor database id of every stage-space entity the save pairs with exactly one.

    The keys are **stage-space entity ids**, of which competitions are a subset: these records
    cover stages and other entities of that space too, so the result holds about three times
    as many entries as a save has competitions. Only `build_competition_index` reads it, and
    only at the ids the stage table calls competitions.

    A record must fit inside `game_db`, keep its ids in range, and match the layout's
    signature. The two stored ids agree in ordinary records. In the FM27 editor
    variant, the first is a remapped UID and the second is the stable editor ID.
    An entity with conflicting database IDs is left out. The last competition can have no
    following marker. In the compact layout, two preceding records with matching stride,
    prefix and ID sequence can establish the terminal footer instead.

    Raises:
        ValueError: The layout is inconsistent (see `_id_pair_scan`).
    """
    scan = _id_pair_scan(layout)
    buffer_length = len(game_db)
    marker_offset = scan.marker_offset
    unpack_words = scan.words_struct.unpack_from
    words_start = scan.words_start
    entity_id_index = scan.entity_id_index
    database_id_index = scan.database_id_index
    uid_index = scan.uid_index
    editor_id_prefix = layout.editor_id_prefix
    editor_uid_minimum = layout.editor_uid_minimum
    lowest_entity_id = scan.lowest_entity_id
    highest_entity_id = scan.highest_entity_id
    lowest_database_id = scan.lowest_database_id
    highest_database_id = scan.highest_database_id
    constant_bytes = scan.constant_bytes
    lowest_offset = scan.lowest_offset
    highest_offset_end = scan.highest_offset_end
    late_date_offset = layout.late_date_offset

    database_ids_by_entity: dict[int, set[int]] = {}
    tail_anchors: set[int] = (
        {last_competition_id - 2, last_competition_id - 1}
        if last_competition_id is not None and layout.compact_tail_stride is not None
        else set()
    )
    anchor_offsets: dict[int, int | None] = {}
    for match in scan.marker.finditer(game_db):
        record_start = match.start() - marker_offset
        if record_start + lowest_offset < 0 or record_start + highest_offset_end > buffer_length:
            continue
        field_values = unpack_words(game_db, record_start + words_start)
        uid: int = field_values[uid_index]
        database_id: int = field_values[database_id_index]
        if uid != database_id and (
            editor_uid_minimum is None
            or not editor_uid_minimum <= uid <= highest_database_id
            or not game_db.startswith(editor_id_prefix, record_start - len(editor_id_prefix))
        ):
            continue
        entity_id: int = field_values[entity_id_index]
        if not lowest_entity_id <= entity_id <= highest_entity_id:
            continue
        if not lowest_database_id <= database_id <= highest_database_id:
            continue
        if any(
            game_db[record_start + offset] != value
            and not (
                late_date_offset is not None
                and offset == late_date_offset + 1
                and game_db[record_start + offset] == 1
                and decode_date(game_db, record_start + late_date_offset) is not None
            )
            for offset, value in constant_bytes
        ):
            continue
        claimed = database_ids_by_entity.get(entity_id)
        if claimed is None:
            database_ids_by_entity[entity_id] = {database_id}
        else:
            claimed.add(database_id)
        if entity_id in tail_anchors:
            anchor_offsets[entity_id] = None if entity_id in anchor_offsets else record_start
    if (
        last_competition_id is not None
        and len(anchor_offsets) == 2
        and max(database_ids_by_entity) == last_competition_id - 1
    ):
        tail_id = _compact_tail_id(
            game_db, layout, scan, last_competition_id, anchor_offsets, database_ids_by_entity
        )
        if tail_id is not None:
            database_ids_by_entity[last_competition_id] = {tail_id}
    return {
        entity_id: next(iter(database_ids))
        for entity_id, database_ids in database_ids_by_entity.items()
        if len(database_ids) == 1
    }


def build_competition_index(
    stage_index: StageIndex,
    database_ids: Mapping[int, int],
    competition_names: Mapping[int, str],
) -> CompetitionIndex:
    """Collect one competition per distinct competition id in the stage table.

    A database id that two competitions claim names neither of them: both are left without
    one and counted as conflicts, because nothing says which of the two it belongs to and a
    wrong database id would name the wrong competition. An entity the id-pair records
    disagreed about has already been left out of `database_ids` for the same reason.

    Args:
        stage_index: The walked stage table.
        database_ids: The editor database id of each stage-space entity id that has one, as
            `locate_competition_database_ids` gives it. Entities the stage table does not call
            competitions are ignored here.
        competition_names: Names keyed by **database** id, as a user-supplied name map is,
            so a competition is named only once its database id resolves.
    """
    competition_ids = sorted(stage_index.stage_ids_by_competition_id)
    competitions_by_database_id: dict[int, list[int]] = {}
    for competition_id in competition_ids:
        database_id = database_ids.get(competition_id)
        if database_id is not None:
            competitions_by_database_id.setdefault(database_id, []).append(competition_id)
    contested_competition_ids = {
        competition_id
        for claimants in competitions_by_database_id.values()
        if len(claimants) > 1
        for competition_id in claimants
    }

    competitions: list[Competition] = []
    competition_by_id: dict[int, Competition] = {}
    database_id_by_competition_id: dict[int, int] = {}
    named_count = 0
    for competition_id in competition_ids:
        database_id = (
            None
            if competition_id in contested_competition_ids
            else database_ids.get(competition_id)
        )
        name = None if database_id is None else competition_names.get(database_id)
        if database_id is not None:
            database_id_by_competition_id[competition_id] = database_id
        if name is not None:
            named_count += 1
        competition = Competition(
            id=competition_id,
            database_id=database_id,
            name=name,
            stage_ids=stage_index.stage_ids_by_competition_id[competition_id],
        )
        competitions.append(competition)
        competition_by_id[competition_id] = competition
    stats = CompetitionStats(
        competitions=len(competitions),
        with_database_id=len(database_id_by_competition_id),
        database_id_conflicts=len(contested_competition_ids),
        with_name=named_count,
    )
    return CompetitionIndex(
        competitions=tuple(competitions),
        competition_by_id=competition_by_id,
        database_id_by_competition_id=database_id_by_competition_id,
        stats=stats,
    )
