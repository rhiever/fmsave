"""The save reader behind the fmsave web app.

The app's worker runs this module in Pyodide, next to fmsave installed from PyPI. It uses
only fmsave's public API, so it works with any released fmsave that has these readers. The
worker calls open_save, read_players, read_stats, and close_save in that order, then
player_detail, stats_columns, and write_csv on demand while the page is open.

Numbers cross to the page as packed little-endian float32 (or float64 for uids), one buffer
per column, with NaN for a missing value. Dates cross as days since 1970-01-01. Text crosses
as plain lists.
"""

from __future__ import annotations

import csv
import dataclasses
import gc
import math
import os
import re
import time
import warnings
from array import array
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from operator import attrgetter, itemgetter
from typing import Any

import fmsave
from fmsave import export

# fmsave's own models name the fields, so a field added to them reaches the page too.
ATTRIBUTES = tuple(field.name for field in dataclasses.fields(fmsave.Attributes))
POSITIONS = tuple(field.name for field in dataclasses.fields(fmsave.Positions))
PERSONALITY = tuple(field.name for field in dataclasses.fields(fmsave.Personality))
# Every season-stats column that holds a number about the player's play.
STAT_SKIP = frozenset(
    {"player_uid", "player_name", "kind", "team_id", "club_uid", "club_name", "club_short_name"}
)
STAT_KINDS = ("overall", "league", "cup", "continental", "international")
STAT_ROLLUP_COLUMNS = ("team_slot",)
# Stored fields that describe a row rather than count something, so they are not added up.
STAT_IDENTITY = frozenset({*STAT_SKIP, *STAT_ROLLUP_COLUMNS, "average_rating"})

# Uids and money need float64: float32 is exact only up to 16,777,216.
WIDE_COLUMNS = frozenset({"uid", "club_uid", "transfer_value", "contract_wage"})
_EPOCH = date(1970, 1, 1)
# A cell starting with one of these runs as a formula when the download is opened in a
# spreadsheet, so text that does gets a leading apostrophe, as app.js does for its own list.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
# A negative number starts with "-" too, and is left as the number it is.
_PLAIN_NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_state: dict[str, Any] = {}
_previous_state: dict[str, Any] | None = None


class AppError(Exception):
    """An error with a message that is safe to show: it never holds text from the save."""


def friendly_error(error: BaseException) -> str:
    """The message the page shows for an error, which never echoes save content."""
    if isinstance(error, AppError):
        return str(error)
    if isinstance(error, fmsave.NotAFmSaveError):
        return "This file is not a Football Manager save. Pick a .fm file from your games folder."
    if isinstance(error, fmsave.UnsupportedGameError):
        return (
            "This save comes from a game or build fmsave cannot read yet. fmsave reads "
            "Football Manager 26 and supported 27 builds (reader 0.8.0 or later)."
        )
    if isinstance(error, fmsave.CorruptSaveError):
        return (
            "This save looks damaged or incomplete. Try a fresh copy of the save file. If the "
            "game opens it and a fresh copy fails too, please report it on fmsave's GitHub "
            "issues page."
        )
    if isinstance(error, fmsave.SaveChangedError):
        return "The save changed while it was being read. Wait for the game to finish saving."
    if isinstance(error, fmsave.FmsaveError):
        return f"fmsave could not read this save ({type(error).__name__})."
    if isinstance(error, OSError):
        return (
            "The save could not be read from disk. The game may have saved over it. "
            "Open it again or copy the save and open the copy."
        )
    if isinstance(error, MemoryError):
        return "The browser ran out of memory reading this save. Close other tabs and try again."
    return f"Something went wrong reading this save ({type(error).__name__})."


def _day(value: date | None) -> float:
    return math.nan if value is None else float((value - _EPOCH).days)


def _number(value: object) -> float:
    if value is None:
        return math.nan
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, date):
        return _day(value)
    return float(value)  # pyright: ignore[reportArgumentType]


def _pack(values: Iterable[object], code: str = "f") -> bytes:
    return array(code, map(_number, values)).tobytes()


def _label(coded: object) -> str | None:
    """The snake_case label of a coded value, or None when the code is not named."""
    if coded is None:
        return None
    label = getattr(coded, "label", None)
    if label is None or label.name == "UNKNOWN":
        return None
    return label.name.lower()


def _getter(*paths: str) -> Callable[[object], tuple[object, ...]]:
    get = attrgetter(*paths)
    if len(paths) == 1:
        return lambda record: (get(record),)
    return get


def _pack_columns(rows: Sequence[tuple[object, ...]], names: Sequence[str]) -> dict[str, bytes]:
    return {
        name: _pack(map(itemgetter(index), rows), "d" if name in WIDE_COLUMNS else "f")
        for index, name in enumerate(names)
    }


def _columns(records: Sequence[Any], names: Sequence[str], *paths: str) -> dict[str, bytes]:
    get = _getter(*paths)
    rows = [get(record) for record in records]
    return _pack_columns(rows, names)


def _optional_columns(
    records: Sequence[Any], group: str, fields: Sequence[str], prefix: str
) -> dict[str, bytes]:
    get = _getter(*fields)
    blank = (None,) * len(fields)
    rows = [blank if (part := getattr(record, group)) is None else get(part) for record in records]
    return _pack_columns(rows, [f"{prefix}{field}" for field in fields])


def player_numbers(players: Sequence[Any]) -> dict[str, bytes]:
    """Pack player columns a group at a time, keyed by fmsave's export column names."""
    columns = _columns(
        players,
        (
            "uid",
            "club_uid",
            "age",
            "birth_date",
            "height_cm",
            "nation_id",
            "left_foot",
            "right_foot",
            "transfer_value",
            "raw_condition",
            "raw_match_sharpness",
            "on_loan",
            "loan_end",
            "club_join_date",
        ),
        "uid",
        "club_uid",
        "age",
        "birth_date",
        "height_cm",
        "nation_id",
        "left_foot",
        "right_foot",
        "transfer_value",
        "raw_condition",
        "raw_match_sharpness",
        "on_loan",
        "loan_end",
        "club_join_date",
    )
    columns |= _columns(
        players,
        ("ability_current", "ability_potential"),
        "ability.current",
        "ability.potential",
    )
    columns |= _columns(
        players,
        ("reputation_current", "reputation_home", "reputation_world"),
        "reputation.current",
        "reputation.home",
        "reputation.world",
    )
    columns |= _columns(
        players,
        [f"attributes_{name}" for name in ATTRIBUTES],
        *(f"attributes.{name}" for name in ATTRIBUTES),
    )
    columns |= _columns(
        players,
        [f"positions_{name}" for name in POSITIONS],
        *(f"positions.{name}" for name in POSITIONS),
    )
    columns |= _optional_columns(players, "personality", PERSONALITY, "personality_")
    columns |= _optional_columns(players, "contract", ("wage", "start", "end"), "contract_")
    return columns


def player_text(players: Sequence[Any]) -> dict[str, list[str | None]]:
    """The text player columns the page shows, keyed by fmsave's export column names."""
    contracts = [player.contract for player in players]
    return {
        "name": [player.name for player in players],
        "club_name": [player.club_name for player in players],
        "natural_positions": [" ".join(player.natural_positions) for player in players],
        "accomplished_positions": [" ".join(player.accomplished_positions) for player in players],
        "loan_parent_club_name": [player.loan_parent_club_name for player in players],
        "contract_squad_status": [
            None if contract is None else _label(contract.squad_status) for contract in contracts
        ],
        "contract_kind": [
            None if contract is None else _label(contract.kind) for contract in contracts
        ],
    }


def stat_names() -> list[str]:
    """The numeric season-stats columns, in fmsave's export order."""
    return [
        name
        for name in export.column_names(fmsave.PlayerSeasonStats)
        if name not in STAT_SKIP and name not in STAT_ROLLUP_COLUMNS
    ]


def combined(rows: Sequence[Any]) -> Any:
    """One row for a player with rows for several teams, such as a reserve side and the senior
    side: every count added up, the rating weighted by rated appearances, and no team.

    fmsave computes the per-90 and percentage columns from the counts, so they follow.
    """
    if len(rows) == 1:
        return rows[0]
    totals: dict[str, object] = {"team_id": None, "club_uid": None, "club_name": None}
    totals |= {"club_short_name": None, "team_slot": None}
    for field in dataclasses.fields(rows[0]):
        if field.name in STAT_IDENTITY:
            continue
        values = [getattr(row, field.name) for row in rows]
        present = [v for v in values if v is not None]
        totals[field.name] = sum(present) if present else None
    rated = [(row.average_rating, row.rated_appearances) for row in rows if row.average_rating]
    weight = sum(n for _, n in rated)
    totals["average_rating"] = sum(r * n for r, n in rated) / weight if weight else None
    return dataclasses.replace(rows[0], **totals)


def stats_columns(kind: str) -> dict[str, bytes]:
    """One packed column per stat for one competition kind, aligned to the player order.

    A player with rows for more than one team in that kind gets them added up. A player with
    no row gets NaN.
    """
    if kind not in STAT_KINDS:
        raise AppError("Unknown competition.")
    if "stats" not in _state:
        raise AppError("Season stats could not be read from this save.")
    order: dict[int, int] = _state["order"]
    grouped: dict[int, list[Any]] = {}
    for row in _state["stats"]:
        index = order.get(row.player_uid)
        if row.kind == kind and index is not None:
            grouped.setdefault(index, []).append(row)
    chosen = {index: combined(rows) for index, rows in grouped.items()}
    names = stat_names()
    blank = (None,) * len(names)
    get = _getter(*names)
    rows = [get(chosen[index]) if index in chosen else blank for index in range(len(order))]
    return {name: _pack(row[position] for row in rows) for position, name in enumerate(names)}


def open_save(path: str) -> dict[str, object]:
    """Open the save at path and return what the page shows while the players load.

    A file that is not a save, or one fmsave cannot read, fails before the last save is
    dropped, so the page can keep showing it.
    """
    global _state, _previous_state
    started = time.monotonic()
    career_save = fmsave.open(path)
    if _previous_state is not None:
        close_save()
        _state = _previous_state
    _previous_state = _state
    _state = {}
    # WebAssembly memory never shrinks, so the last save is collected before the next is read.
    gc.collect()
    _state["save"] = career_save
    _state["started"] = started
    info = career_save.info
    try:
        managed = career_save.managed_clubs()
    except fmsave.FmsaveError:
        managed = ()
    club = managed[0] if managed else None
    _state["club_uid"] = None if club is None else club.club_uid
    note = ""
    if info.game == "FM27":
        note = "Money is in stored units. Wages are weekly."
        if not info.known_build:
            note = f"FM27 build {info.build} is unverified. " + note
    return {
        "game": info.game,
        "build": info.build,
        "coverage_note": note,
        "save": info.save_name,
        "date": None if info.game_date is None else info.game_date.isoformat(),
        "club": None if club is None else club.club_name,
        "club_uid": _state["club_uid"],
        "fmsave": fmsave.__version__,
    }


def _read_with_warnings[ResultT](read: Callable[[], ResultT]) -> tuple[ResultT, list[str]]:
    """Collect reader check messages for display next to the decoded data."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", fmsave.ReaderCheckWarning)
        result = read()
    messages = []
    for warning in caught:
        if issubclass(warning.category, fmsave.ReaderCheckWarning):
            messages.append(str(warning.message))
        else:
            warnings.showwarning(
                warning.message, warning.category, warning.filename, warning.lineno
            )
    return result, messages


def read_players() -> dict[str, object]:
    """Read every named player and publish the replacement only after packing succeeds."""
    global _previous_state
    table, check_warnings = _read_with_warnings(_state["save"].players)
    players = table.filter(lambda player: bool(player.name))
    _state["players"] = players
    _state["order"] = {player.uid: index for index, player in enumerate(players)}
    numbers = player_numbers(players)
    text = player_text(players)
    if _previous_state is not None:
        previous_save = _previous_state.pop("save", None)
        if previous_save is not None:
            previous_save.close()
        _previous_state = None
    return {
        "count": len(players),
        "scouting": callable(getattr(fmsave, "scouting_score", None)),
        "numbers": numbers,
        "text": text,
        "warnings": check_warnings,
        "seconds": round(time.monotonic() - _state["started"], 1),
    }


def scouting_columns(position: str) -> dict[str, bytes]:
    """Score the selected position in player-list order."""
    score = getattr(fmsave, "scouting_score", None)
    if not callable(score):
        raise AppError("Scouting scores need a newer reader.")
    return {
        f"scouting_score_{model}": _pack(
            (score(player, position, model=model) for player in _state["players"]), "d"
        )
        for model in ("full", "visible")
    }


def read_stats() -> dict[str, object]:
    """Return overall columns for this season's stats. The worker closes the save."""
    stats, check_warnings = _read_with_warnings(_state["save"].player_season_stats)
    _state["stats"] = stats
    by_player: dict[int, list[Any]] = {}
    for row in stats:
        by_player.setdefault(row.player_uid, []).append(row)
    _state["stats_by_player"] = by_player
    return {
        "kind": "overall",
        "numbers": stats_columns("overall"),
        "warnings": check_warnings,
        "seconds": round(time.monotonic() - _state["started"], 1),
    }


def read_staff() -> dict[str, object]:
    """Return staff candidates or fall back to club staff with the published reader."""
    career_save = _state["save"]
    discover = getattr(career_save, "staff_candidates", None)
    capability = "candidates" if callable(discover) else "employed_only"
    table, check_warnings = _read_with_warnings(
        discover if callable(discover) else career_save.staff
    )
    rows: list[dict[str, Any]] = []
    if capability == "candidates":
        rows = [
            export.record_to_dict(row, json_ready=True) for row in table if not row.is_human_manager
        ]
    else:
        grouped: dict[int, dict[str, Any]] = {}
        for row in table:
            # A department-list entry alone does not establish a current appointment.
            clock = career_save.info.game_date
            active_terms = (
                row.has_contract
                and clock is not None
                and row.contract_start is not None
                and row.contract_start <= clock
                and (row.contract_end is None or clock <= row.contract_end)
            )
            explicit_role = (
                not row.has_contract and row.team_id is not None and career_save.info.game == "FM27"
            )
            if row.is_human_manager or not (active_terms or explicit_role):
                continue
            record = export.record_to_dict(row, json_ready=True)
            candidate = grouped.setdefault(
                row.uid,
                {
                    **record,
                    "employment": "employed",
                    "appointments": [],
                },
            )
            candidate["appointments"].append(record)
        rows = list(grouped.values())
    attributes = tuple(field.name for field in dataclasses.fields(fmsave.StaffAttributes))
    numbers = {
        "uid": _pack((row["uid"] for row in rows), "d"),
        "age": _pack(row.get("age") for row in rows),
    }
    numbers.update(
        {key: _pack((row.get("attributes") or {}).get(key) for row in rows) for key in attributes}
    )

    def appointments_text(row: dict[str, Any], field: str) -> str:
        return "; ".join(dict.fromkeys(str(a[field]) for a in row["appointments"] if a.get(field)))

    text = {
        "name": [row.get("name") for row in rows],
        "employment": [row["employment"] for row in rows],
        "club_name": [appointments_text(row, "club_name") for row in rows],
        "job": [appointments_text(row, "job") for row in rows],
    }
    if capability == "employed_only":
        note = "This reader shows club staff only. Free-agent detection is unavailable."
        if career_save.info.game == "FM26":
            note += " Appointments can include contract offers."
    elif career_save.info.game == "FM26":
        note = (
            "Free-agent detection is unavailable for FM26. Some staff ratings are unconfirmed. "
            "Appointments can include contract offers."
        )
    else:
        note = "FM27 free-agent detection has had limited in-game checks."
    return {
        "count": len(rows),
        "numbers": numbers,
        "text": text,
        "rows": [
            {
                "uid": row["uid"],
                "employment": row["employment"],
                "appointments": row["appointments"],
            }
            for row in rows
        ],
        "warnings": check_warnings,
        "capability": capability,
        "coverage_note": note,
        "ratings_status": "verified"
        if career_save.info.game == "FM27" and career_save.info.known_build
        else "unconfirmed",
    }


def close_save() -> None:
    """Close the open save, if any. The players and stats already read stay in memory."""
    career_save = _state.pop("save", None)
    if career_save is not None:
        career_save.close()


def player_detail(uid: int) -> dict[str, object]:
    """Everything fmsave reads about one player, plus their season-stats rows."""
    players = _state["players"]
    player = players.get_by_uid(uid)
    if player is None:
        raise AppError("That player is not in this save.")
    rows = [
        export.record_to_dict(row, json_ready=True)
        for row in _state.get("stats_by_player", {}).get(uid, ())
    ]
    return {"player": export.record_to_dict(player, json_ready=True), "stats": rows}


def defused_cell(cell: str) -> str:
    """The cell as a spreadsheet will show it, with an apostrophe before text it would run."""
    if cell.startswith(FORMULA_STARTS) and not _PLAIN_NUMBER.fullmatch(cell):
        return "'" + cell
    return cell


def defuse_formulas(path: str) -> None:
    """Rewrite the CSV at path so no cell runs as a formula when a spreadsheet opens it.

    fmsave writes every cell as it is, which suits a program reading the file. These downloads
    are opened in spreadsheets, where a name from the save that starts with "=" would run. The
    rewrite is done here rather than through fmsave so it works with any release the page loads.
    """
    defused_path = path + ".defused"
    with (
        open(path, encoding="utf-8", newline="") as source,
        open(defused_path, "w", encoding="utf-8", newline="") as target,
    ):
        writer = csv.writer(target)
        for row in csv.reader(source):
            writer.writerow([defused_cell(cell) for cell in row])
    os.replace(defused_path, path)


def write_csv(name: str, path: str) -> int:
    """Write one of the page's CSV downloads to path and return its row count."""
    players = _state["players"]
    if name == "players":
        table = players
    elif name == "squad":
        if _state["club_uid"] is None:
            raise AppError("This save has no managed club, so there is no squad to download.")
        table = players.where(club_uid=_state["club_uid"])
    elif name == "season-stats":
        if "stats" not in _state:
            raise AppError("Season stats could not be read from this save.")
        table = _state["stats"]
    else:
        raise AppError("Unknown download.")
    table.write_csv(path)
    defuse_formulas(path)
    return len(table)


ENTRY_POINTS: dict[str, Callable[..., object]] = {
    "open_save": open_save,
    "read_players": read_players,
    "read_stats": read_stats,
    "read_staff": read_staff,
    "close_save": close_save,
    "stats_columns": stats_columns,
    "scouting_columns": scouting_columns,
    "player_detail": player_detail,
    "write_csv": write_csv,
}


def call(name: str, *args: object) -> dict[str, object]:
    """Run one entry point for the worker; an error comes back as a message safe to show.

    The error's class name comes back too, for the report the page lets someone copy.
    """
    global _state, _previous_state
    try:
        return {"ok": ENTRY_POINTS[name](*args)}
    except Exception as error:  # noqa: BLE001 - every error reaches the page as a message
        if name in {"open_save", "read_players"} and _previous_state is not None:
            close_save()
            _state = _previous_state
            _previous_state = None
        return {"error": friendly_error(error), "kind": type(error).__name__}
