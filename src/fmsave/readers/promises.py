"""Reading the counted promise list between the conversation log and its auxiliary lists."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Sequence
from datetime import date
from typing import NamedTuple

from fmsave._layouts.fm27_27_1_1 import BUILD as FM27_27_1_1_BUILD
from fmsave._scan import decode_date, read_u32
from fmsave.models.common import CodedValue
from fmsave.models.promises import PlayerPromise, PromiseKind
from fmsave.models.tactics import TacticPosition
from fmsave.readers._common import INTERACTION_MANAGER_SECTION, layout_mismatch
from fmsave.readers.player_scan import PlayerRecords

PROMISES_SCHEMA = 47

_CONVERSATION_COUNTS_OFFSET = 8
_CONVERSATION_START_OFFSET = 16
_CONVERSATION_END = re.compile(rb"\x05\x8c\x0c\x00\xff")
_ROW_HEADER_BYTES = 6
_ROW_PAYLOAD_BYTES = 53
_ROW_MARKER = b"\x0a\x00"
_EXTENDED_ROW_MARKER = b"\x0a\x01"
_EXTENDED_ROW_BYTES = 16
_FOOTER_HEADER_BYTES = 8
_FOOTER_ROW_BYTES = 8
_ROLE_CODE_OFFSET = 29
_POSITION_MASK_OFFSET = 33
_POSITION_LABELS = {
    1 << TacticPosition.DEFENDER_CENTRE: TacticPosition.DEFENDER_CENTRE,
    1 << TacticPosition.ATTACKING_MIDFIELDER_LEFT: TacticPosition.ATTACKING_MIDFIELDER_LEFT,
}
_ROLE_LABELS = {
    (TacticPosition.DEFENDER_CENTRE, 24): "Ball-Playing Centre-Back",
    (TacticPosition.ATTACKING_MIDFIELDER_LEFT, 45): "Wide Forward",
}


class StoredPromise(NamedTuple):
    player_selector: int
    team_id: int
    kind_code: int
    made_on: date | None
    deadline: date | None
    preferred_position_and_role: tuple[int, int] | None


def _count_offsets(section: bytes) -> Iterator[int]:
    if section.startswith(bytes(8), _CONVERSATION_COUNTS_OFFSET):
        yield _CONVERSATION_START_OFFSET
    else:
        for match in _CONVERSATION_END.finditer(section, _CONVERSATION_START_OFFSET):
            yield match.end()


def _walk_rows(section: bytes, first: int, count: int) -> tuple[tuple[int, ...], int] | None:
    payloads: list[int] = []
    start = first
    for _ in range(count):
        payload = start + _ROW_HEADER_BYTES
        marker = section[payload - 2 : payload]
        if marker == _EXTENDED_ROW_MARKER:
            # The optional block precedes the dates. The following payload is the same width.
            payload += _EXTENDED_ROW_BYTES
        elif marker != _ROW_MARKER:
            return None
        start = payload + _ROW_PAYLOAD_BYTES
        if start + _FOOTER_HEADER_BYTES > len(section):
            return None
        payloads.append(payload)
    return tuple(payloads), start


def _promise_payloads(section: bytes, file_name: str) -> tuple[int, ...]:
    size = len(section)
    found: tuple[int, ...] | None = None
    for count_offset in _count_offsets(section):
        first = count_offset + 4
        if first + _FOOTER_HEADER_BYTES > size:
            continue
        count = read_u32(section, count_offset)
        minimum_end = first + (_ROW_HEADER_BYTES + _ROW_PAYLOAD_BYTES) * count
        if minimum_end + _FOOTER_HEADER_BYTES > size:
            continue
        walked = _walk_rows(section, first, count)
        if walked is None:
            continue
        payloads, end = walked
        if read_u32(section, end) != 0:
            continue
        footer_count = read_u32(section, end + 4)
        if end + _FOOTER_HEADER_BYTES + _FOOTER_ROW_BYTES * footer_count != size:
            continue
        if found is not None:
            raise layout_mismatch(
                file_name, "the promise list is ambiguous", INTERACTION_MANAGER_SECTION
            )
        found = payloads
    if found is None:
        raise layout_mismatch(
            file_name,
            "no bounded promise list was found",
            INTERACTION_MANAGER_SECTION,
            share_detail=True,
        )
    return found


def read_human_promises(
    section: bytes, manager_selector: int, file_name: str, *, build: str
) -> tuple[StoredPromise, ...]:
    """Read promises by this manager after binding the complete list to the section footer."""
    promises: list[StoredPromise] = []
    for at in _promise_payloads(section, file_name):
        if read_u32(section, at + 12) != manager_selector:
            continue
        kind_code = section[at + 26]
        preferred_position_and_role = None
        if build == FM27_27_1_1_BUILD and kind_code == PromiseKind.PREFERRED_POSITION_AND_ROLE:
            preferred_position_and_role = (
                read_u32(section, at + _POSITION_MASK_OFFSET),
                read_u32(section, at + _ROLE_CODE_OFFSET),
            )
        promises.append(
            StoredPromise(
                player_selector=read_u32(section, at + 8),
                team_id=read_u32(section, at + 17),
                kind_code=kind_code,
                made_on=decode_date(section, at),
                deadline=decode_date(section, at + 4),
                preferred_position_and_role=preferred_position_and_role,
            )
        )
    return tuple(promises)


def build_player_promises(
    promises: Sequence[StoredPromise],
    club_uid: int,
    team_ids: Collection[int],
    records: PlayerRecords,
) -> tuple[PlayerPromise, ...]:
    """Join save-local player selectors without dropping a promise with an unresolved recipient."""
    rows: list[PlayerPromise] = []
    for promise in promises:
        if promise.team_id not in team_ids:
            continue
        player_index = records.position_by_pindex.get(promise.player_selector - 1)
        position = role = role_code = None
        if promise.preferred_position_and_role is not None:
            position_mask, role_code = promise.preferred_position_and_role
            position_label = _POSITION_LABELS.get(position_mask, TacticPosition.UNKNOWN)
            position = CodedValue(position_label, position_mask)
            role = _ROLE_LABELS.get((position_label, role_code))
        rows.append(
            PlayerPromise(
                club_uid=club_uid,
                player_uid=None if player_index is None else records.uids[player_index],
                kind=CodedValue.from_raw(PromiseKind, promise.kind_code),
                made_on=promise.made_on,
                deadline=promise.deadline,
                position=position,
                role=role,
                role_code=role_code,
            )
        )
    return tuple(rows)
