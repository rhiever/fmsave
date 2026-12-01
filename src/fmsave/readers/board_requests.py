"""Read the managed club's saved objectives and requests."""

from __future__ import annotations

import struct
from collections.abc import Collection
from datetime import date

from fmsave._scan import decode_date, read_u16, read_u32
from fmsave.models.board_requests import BoardRequest, BoardRequestKind, BoardRequestStatus
from fmsave.models.common import CodedValue
from fmsave.models.competition_objectives import CompetitionObjective, CompetitionObjectiveKind
from fmsave.readers._common import MANAGER_MANAGER_SECTION, layout_mismatch
from fmsave.readers.competitions import CompetitionIndex

BOARD_REQUESTS_SCHEMA = 35

_CLUB_MARKER = b"\x01\x05"
_GOAL_EXTENSION = b"\x01\x07"
_PRESENT_DESCRIPTOR = b"\x01\x04"
_GOAL_BYTES = 35
_COMPETITION_REFERENCE = 25
_DESCRIPTOR_BYTES = 24
_REQUEST_MARKER = b"\x08\x07"
_REQUEST_BYTES = 147
_REQUEST_EXTENSION_BYTES = 4
_TEAM_FOOTER_BYTES = 80
_TEAM_FOOTER_ITEM_BYTES = 28
_NULL_DATE = b"\x01\x00\x6c\x07"


def _goals_end(
    data: bytes, offset: int, count: int, *, core_offsets: list[int] | None = None
) -> int | None:
    for _ in range(count):
        if data.startswith(_GOAL_EXTENSION, offset):
            offset += len(_GOAL_EXTENSION)
            for _ in range(3):
                if data.startswith(_PRESENT_DESCRIPTOR, offset):
                    offset += _DESCRIPTOR_BYTES
                elif data.startswith(b"\x00", offset):
                    offset += 1
                else:
                    return None
            if data[offset : offset + 1] not in (b"\x00", b"\x01"):
                return None
            offset += 1
        next_goal = offset + _GOAL_BYTES
        if next_goal > len(data):
            return None
        if data[offset + 2] not in (1, 2) or data[offset + 15] != 2 or data[offset + 18] != 1:
            return None
        if core_offsets is not None:
            core_offsets.append(offset)
        offset = next_goal
    return offset


def _request_offsets(data: bytes, count_at: int) -> tuple[tuple[int, ...], int] | None:
    offset = count_at + 4
    if offset > len(data):
        return None
    count = read_u32(data, count_at)
    if count > (len(data) - offset) // _REQUEST_BYTES:
        return None
    rows: list[int] = []
    for _ in range(count):
        if offset + _REQUEST_BYTES > len(data) or not data.startswith(_REQUEST_MARKER, offset):
            return None
        rows.append(offset)
        extension = 0 if data[offset + 125] == 0xFF else _REQUEST_EXTENSION_BYTES
        offset += _REQUEST_BYTES + extension
    return tuple(rows), offset


def _team_matches(data: bytes, footer: int, team_id: int) -> bool:
    if data.startswith(_PRESENT_DESCRIPTOR, footer + 1):
        footer += _DESCRIPTOR_BYTES - 1
    if footer + _TEAM_FOOTER_BYTES > len(data):
        return False
    for delta in (2, 6, 10):
        at = footer + delta
        if not data.startswith(_NULL_DATE, at) and decode_date(data, at) is None:
            return False
    count = read_u32(data, footer + 71)
    at = footer + 76 + _TEAM_FOOTER_ITEM_BYTES * count
    return at + 4 <= len(data) and read_u32(data, at) == team_id


def _club_board_offsets(
    data: bytes, club_selector: int, team_id: int, file_name: str, list_name: str
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Find both counted lists through the club selector and its senior team footer."""
    marker = _CLUB_MARKER + struct.pack("<I", club_selector)
    found: tuple[tuple[int, ...], tuple[int, ...]] | None = None
    offset = data.find(marker)
    while offset >= 0:
        clock_at = offset + len(marker)
        if clock_at + 5 <= len(data) and decode_date(data, clock_at) is not None:
            goals: list[int] = []
            goals_end = _goals_end(data, clock_at + 5, data[clock_at + 4], core_offsets=goals)
            if goals_end is not None:
                requests = _request_offsets(data, goals_end)
                if requests is not None and _team_matches(data, requests[1], team_id):
                    if found is not None:
                        raise layout_mismatch(
                            file_name,
                            f"the {list_name} is ambiguous",
                            MANAGER_MANAGER_SECTION,
                        )
                    found = tuple(goals), requests[0]
        offset = data.find(marker, offset + 1)
    if found is None:
        raise layout_mismatch(
            file_name,
            f"no bounded {list_name} was found",
            MANAGER_MANAGER_SECTION,
            share_detail=True,
        )
    return found


def read_board_requests(
    data: bytes,
    club_uid: int,
    club_selector: int,
    senior_team: int,
    team_ids: Collection[int],
    game_date: date,
    file_name: str,
) -> tuple[BoardRequest, ...]:
    rows: list[BoardRequest] = []
    _, requests = _club_board_offsets(
        data, club_selector, senior_team, file_name, "board request list"
    )
    for at in requests:
        kind = CodedValue.from_raw(BoardRequestKind, read_u16(data, at + 105))
        first = decode_date(data, at + 107)
        due = decode_date(data, at + 111)
        waiting = decode_date(data, at + 119)
        if first is None or first > game_date:
            continue
        if waiting is not None and data.startswith(_NULL_DATE, at + 111):
            team_id = None
            if (
                kind.label == BoardRequestKind.COACHES_ALLOWED
                and data[at + 27] == 1
                and data[at + 31] == 0x18
            ):
                candidate = int.from_bytes(data[at + 28 : at + 31], "little")
                if candidate in team_ids:
                    team_id = candidate
            rows.append(
                BoardRequest(club_uid, kind, BoardRequestStatus.PENDING, team_id, first, None, None)
            )
        elif (
            data.startswith(_NULL_DATE, at + 119)
            and due is not None
            and first < due
            and game_date <= due
        ):
            rows.append(
                BoardRequest(club_uid, kind, BoardRequestStatus.IN_PROGRESS, None, None, first, due)
            )
    return tuple(rows)


def read_competition_objectives(
    data: bytes,
    club_uid: int,
    club_selector: int,
    senior_team: int,
    competitions: CompetitionIndex,
    file_name: str,
) -> tuple[CompetitionObjective, ...]:
    goals, _ = _club_board_offsets(
        data, club_selector, senior_team, file_name, "competition objective list"
    )
    rows: list[CompetitionObjective] = []
    for at in goals:
        if data[at + 22] != _COMPETITION_REFERENCE:
            continue
        kind_code = read_u16(data, at + 16)
        if kind_code not in CompetitionObjectiveKind:
            continue
        competition_id = int.from_bytes(data[at + 19 : at + 22], "little")
        competition = competitions.competition_by_id.get(competition_id)
        if competition is not None:
            rows.append(
                CompetitionObjective(
                    club_uid,
                    CodedValue(CompetitionObjectiveKind(kind_code), kind_code),
                    competition.id,
                    competition.name,
                    data[at + 2],
                )
            )
    return tuple(rows)
