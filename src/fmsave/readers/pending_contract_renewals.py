"""Match pending renewal markers to copies of their submitted terms."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import date
from struct import Struct
from typing import NamedTuple

from fmsave._errors import ReaderCheckError
from fmsave._scan import decode_date, read_u16, read_u32
from fmsave.models.common import CodedValue
from fmsave.models.contracts import Clause, ClauseKind, ContractBonus, SquadStatus
from fmsave.models.pending_contract_renewals import PendingContractRenewal
from fmsave.readers._common import MISSING_REFERENCE, layout_mismatch
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.player_scan import PlayerRecords, build_header_layout

CONTRACT_RENEWALS_SECTION = "contract_man"
EDIT_SESSION_SECTION = "edit_session_man"
CONTRACT_RENEWALS_SCHEMA = 14
EDIT_SESSION_SCHEMA = 176

_CONTRACT_HEADER = b"\x03\x01tad.\x0e\x00"
_SESSION_HEADER = b"\x03\x01tad.\xb0\x00"
_GROUP_HEADER_BYTES = 7
_GROUP_ITEM_BYTES = 22
_PENDING_ROW_BYTES = 62
_PENDING_ROW_MARKER = 3
_PENDING_FLAGS = b"\x01\x01\x01\x00\x00\x00\x05"
_TIMESTAMP_AT = 57
_AMOUNT_FIELDS = Struct("<3I")
_CLAUSE = Struct("<BIBH")
_COMPETITION_ITEM_BYTES = 31
_COMPETITION_ITEM_PREFIX = b"\x01\x00\x01\x00\x6c\x07"
_AWARD = Struct("<BBHIB")
_PARTIES = Struct("<4I")
_TERM_HEAD = re.compile(
    rb"\x08\x01\x00(?P<team>.{4})\x00\x00\xff{4}(?P<role>.)\x03\x04.{11}\x01", re.DOTALL
)
_TERM_TAIL = b"\x00\x02" + bytes(36) + b"\x02" + bytes(36)
_TERM_PARTIES_TAG = 13
_EXTENDED_TERM_PARTIES_TAG = 14


class PendingMarker(NamedTuple):
    player_selector: int
    club_index: int
    submitted_on: date
    timestamp: bytes
    role: int


class _OfferTerms(NamedTuple):
    proposed_end: date
    weekly_wage: int
    loyalty_bonus: int
    agent_fee: int
    clauses: tuple[Clause, ...]
    award_bonuses: tuple[ContractBonus, ...]
    competition_terms: bytes


def _list_error(file_name: str) -> ReaderCheckError:
    return layout_mismatch(
        file_name,
        "the pending renewal list cannot be bounded",
        CONTRACT_RENEWALS_SECTION,
        share_detail=True,
    )


def _counted_end(data: bytes, start: int, width: int, file_name: str) -> int:
    if start + 4 > len(data):
        raise _list_error(file_name)
    end = start + 4 + read_u32(data, start) * width
    if end > len(data):
        raise _list_error(file_name)
    return end


def _preceding_groups_end(data: bytes, start: int, file_name: str) -> int:
    if start + 4 > len(data):
        raise _list_error(file_name)
    group_count = read_u32(data, start)
    start += 4
    if group_count > (len(data) - start) // _GROUP_HEADER_BYTES:
        raise _list_error(file_name)
    for _ in range(group_count):
        items = start + _GROUP_HEADER_BYTES
        if items > len(data) or data[start] != 1:
            raise _list_error(file_name)
        end = items + read_u16(data, start + 5) * _GROUP_ITEM_BYTES
        if end > len(data) or any(
            data[offset] != 1 for offset in range(items, end, _GROUP_ITEM_BYTES)
        ):
            raise _list_error(file_name)
        start = end
    return start


def read_pending_renewal_markers(data: bytes, file_name: str) -> tuple[PendingMarker, ...]:
    """Walk the counted lists around the pending renewal markers."""
    if not data.startswith(_CONTRACT_HEADER):
        raise _list_error(file_name)
    start = _counted_end(data, len(_CONTRACT_HEADER), 8, file_name)
    start = _preceding_groups_end(data, start, file_name)
    start = _counted_end(data, start, 10, file_name)
    pending_end = _counted_end(data, start, _PENDING_ROW_BYTES, file_name)
    following_end = _counted_end(data, pending_end, 23, file_name)
    if data[following_end:] != bytes(8):
        raise _list_error(file_name)
    markers: list[PendingMarker] = []
    for offset in range(start + 4, pending_end, _PENDING_ROW_BYTES):
        date_at = offset + _TIMESTAMP_AT
        submitted = decode_date(data, date_at)
        if (
            data[offset] != _PENDING_ROW_MARKER
            or not data.startswith(_PENDING_FLAGS, offset + 9)
            or data[offset + 61] != 8
            or submitted is None
        ):
            raise _list_error(file_name)
        markers.append(
            PendingMarker(
                read_u32(data, offset + 1),
                read_u32(data, offset + 5),
                submitted,
                data[date_at : date_at + 4],
                data[offset + 39],
            )
        )
    if len(set(markers)) != len(markers):
        raise _list_error(file_name)
    return tuple(markers)


def resolve_renewal_players(
    markers: Sequence[PendingMarker],
    game_db: bytes,
    records: PlayerRecords,
    clubs: ClubIndex,
    club_uid: int,
) -> tuple[tuple[PendingMarker, int], ...]:
    """Join unambiguous player selectors to the managed club through their stored teams."""
    header_layout = build_header_layout(records.layout)
    resolved: list[tuple[PendingMarker, int]] = []
    for marker in markers:
        if clubs.uid_by_club_index.get(marker.club_index) != club_uid:
            continue
        position = records.position_by_pindex.get(marker.player_selector - 1)
        if position is None:
            continue
        fields = header_layout.struct_object.unpack_from(
            game_db, records.record_offsets[position] + header_layout.start_offset
        )
        team_id: int = fields[header_layout.team_id_index]
        if team_id == MISSING_REFERENCE:
            continue
        owner = clubs.affiliate_team_to_club.get(team_id) or clubs.team_to_club.get(team_id)
        if owner is not None and owner[0] == club_uid:
            resolved.append((marker, records.uids[position]))
    return tuple(resolved)


def _session_terms(
    data: bytes, wage_at: int, manager_selector: int, *, has_competition_terms: bool
) -> tuple[int, int, _OfferTerms] | None:
    clause_count_at = wage_at + 25
    if clause_count_at >= len(data):
        return None
    clauses_at = clause_count_at + 1
    terms_end = clauses_at + data[clause_count_at] * _CLAUSE.size
    if terms_end >= len(data):
        return None
    competition_count = data[terms_end]
    if competition_count and not has_competition_terms:
        return None
    competition_at = terms_end + 1
    competition_end = competition_at + competition_count * _COMPETITION_ITEM_BYTES
    award_at = competition_end + 4
    if award_at > len(data) or any(
        not data.startswith(_COMPETITION_ITEM_PREFIX, offset)
        for offset in range(competition_at, competition_end, _COMPETITION_ITEM_BYTES)
    ):
        return None
    award_end = award_at + read_u32(data, competition_end) * _AWARD.size
    parties_tag_at = award_end + len(_TERM_TAIL)
    parties_at = parties_tag_at + 1
    if parties_at + _PARTIES.size > len(data) or not data.startswith(_TERM_TAIL, award_end):
        return None
    tag = data[parties_tag_at]
    if tag != _TERM_PARTIES_TAG and not (
        has_competition_terms and tag == _EXTENDED_TERM_PARTIES_TAG
    ):
        return None
    agent, player, manager, repeated_agent = _PARTIES.unpack_from(data, parties_at)
    if manager != manager_selector or agent != repeated_agent:
        return None
    end = decode_date(data, wage_at + 21)
    if end is None:
        return None
    clauses: list[Clause] = []
    for tag, value, kind, parameter in _CLAUSE.iter_unpack(data[clauses_at:terms_end]):
        if tag != 1:
            return None
        clauses.append(
            Clause(
                CodedValue.from_raw(ClauseKind, kind),
                None if parameter == 0xFFFF else parameter,
                None if value == MISSING_REFERENCE else value,
            )
        )
    awards: list[ContractBonus] = []
    for tag, flag, target, value, tail in _AWARD.iter_unpack(data[award_at:award_end]):
        if (tag, flag, tail) != (1, 0, 0):
            return None
        awards.append(ContractBonus(target, value))
    wage, loyalty_bonus, agent_fee = _AMOUNT_FIELDS.unpack_from(data, wage_at)
    return (
        player,
        agent,
        _OfferTerms(
            end,
            wage,
            loyalty_bonus,
            agent_fee,
            tuple(clauses),
            tuple(awards),
            data[competition_at:competition_end],
        ),
    )


def build_pending_contract_renewals(
    markers: Sequence[tuple[PendingMarker, int]],
    data: bytes,
    club_uid: int,
    team_ids: Collection[int],
    manager_selector: int,
    file_name: str,
    *,
    has_competition_terms: bool = False,
) -> tuple[PendingContractRenewal, ...]:
    """Join terms only to a current club member and a matching submitted marker."""
    if not data.startswith(_SESSION_HEADER):
        raise layout_mismatch(
            file_name, "the pending renewal terms header is invalid", EDIT_SESSION_SECTION
        )
    wanted = {(marker.timestamp, marker.role) for marker, _ in markers}
    groups: defaultdict[tuple[int, bytes, int], list[tuple[int, int, _OfferTerms]]] = defaultdict(
        list
    )
    for head in _TERM_HEAD.finditer(data, len(_SESSION_HEADER)):
        team_id = read_u32(data, head.start("team"))
        wage_at = head.end()
        timestamp = data[wage_at + 17 : wage_at + 21]
        role = data[head.start("role")]
        if team_id not in team_ids or (timestamp, role) not in wanted:
            continue
        terms = _session_terms(
            data, wage_at, manager_selector, has_competition_terms=has_competition_terms
        )
        if terms is not None:
            selector, agent, offer = terms
            groups[(selector, timestamp, role)].append((team_id, agent, offer))

    results: list[PendingContractRenewal] = []
    for marker, player_uid in markers:
        copies = groups.get((marker.player_selector, marker.timestamp, marker.role), ())
        if (
            len(copies) != 3
            or len(set(copies)) != 1
            or copies[0][2].proposed_end < marker.submitted_on
        ):
            raise layout_mismatch(
                file_name,
                "the pending renewal terms lack agreeing copies",
                EDIT_SESSION_SECTION,
                share_detail=True,
            )
        _, _, offer = copies[0]
        results.append(
            PendingContractRenewal(
                club_uid,
                player_uid,
                marker.submitted_on,
                offer.proposed_end,
                offer.weekly_wage,
                offer.loyalty_bonus,
                offer.agent_fee,
                CodedValue.from_raw(SquadStatus, marker.role),
                offer.clauses,
                offer.award_bonuses,
            )
        )
    return tuple(results)
