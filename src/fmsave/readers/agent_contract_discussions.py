"""Read saved agent discussions about renewals from the human manager's conversation list."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from struct import Struct
from typing import NamedTuple

from fmsave._scan import decode_date, read_u32
from fmsave.models.agent_contract_discussions import AgentContractDiscussion
from fmsave.models.common import CodedValue
from fmsave.models.contracts import SquadStatus
from fmsave.readers._common import HUMANS_SECTION, layout_mismatch
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.player_scan import PlayerRecords

AGENT_DISCUSSIONS_SCHEMA = 24

_LIST_PREFIX = b"\xff\xff\xff\xff\xff\x00\xff\xff\x00\x03"
_LIST_SUFFIX = bytes(8) + b"\x07\x1e"
_LIST_ANCHOR = re.compile(re.escape(_LIST_PREFIX))
_ROW_TAG = b"\x12\x00"
_PRECEDING_LIST_ROW_TAG = b"\x04\x00"
_ROW_HEADER_BYTES = 34
_HEADER = re.compile(
    rb"\x12\x00....(?P<parties>.{8})(?P<kind>.{5}).{4}\x07\x08\x00(?P=parties)", re.DOTALL
)
_RENEWAL_LAYOUTS = {
    # Legacy distance from the footer, and stored selector minus player index.
    b"\x01\x00\x00\x0c\x00": (67, 1),
    b"\x01\x00\x00\x04\x00": (86, 0),
}
_DATE_AT = 19
_FOOTER = re.compile(rb".{4}(?P<end_date>.{4}).{5}\x7d\x02(?P=end_date)\x01.{4}", re.DOTALL)
_UNPAIRED_FOOTER_KIND = b"\x00\x00\x00\x28\x00"
_UNPAIRED_FOOTER = re.compile(rb".{13}\x7d\x02(?P<end_date>.{4})\x01.{4}", re.DOTALL)
_DATES_FROM_END = 24
_WAGES_AND_PLAYING_TIME = Struct("<IIIIH")
_WAGE_PREFIX = b"\xff" * 8
_WAGE_FROM_PREFIX = len(_WAGE_PREFIX) + 4
_EXTRA_TERMS_COUNT_AT = _WAGES_AND_PLAYING_TIME.size + 4
_EXTRA_TERMS_ITEM_BYTES = 19
_WAGES_FROM_END_WITHOUT_EXTRA_TERMS = 67


class StoredAgentDiscussion(NamedTuple):
    player_pindex: int
    club_index: int
    discussed_on: date
    proposed_end: date
    weekly_wage_min: int
    weekly_wage_max: int
    playing_time: int


def _read_wages(humans: bytes, wage_at: int) -> tuple[int, int, int] | None:
    minimum, maximum, min_copy, max_copy, playing_time = _WAGES_AND_PLAYING_TIME.unpack_from(
        humans, wage_at
    )
    if minimum > maximum or (minimum, maximum) != (min_copy, max_copy):
        return None
    return minimum, maximum, playing_time


def _counted_wages(
    humans: bytes, footer_end: int, first_wage_at: int
) -> tuple[int, int, int] | None:
    # Each possible extra terms count determines where the wages would begin.
    last_wage_at = footer_end - _WAGES_FROM_END_WITHOUT_EXTRA_TERMS
    match = None
    for count, wage_at in enumerate(
        range(last_wage_at, first_wage_at - 1, -_EXTRA_TERMS_ITEM_BYTES)
    ):
        if not humans.startswith(_WAGE_PREFIX, wage_at - _WAGE_FROM_PREFIX):
            continue
        if read_u32(humans, wage_at + _EXTRA_TERMS_COUNT_AT) != count:
            continue
        wages = _read_wages(humans, wage_at)
        if wages is not None:
            if match is not None:
                return None
            match = wages
    return match


def _read_discussion(
    humans: bytes,
    header: re.Match[bytes],
    following_start: int | None,
    file_name: str,
    *,
    counted_terms: bool,
) -> StoredAgentDiscussion:
    start = header.start()
    wages_from_end, selector_adjustment = _RENEWAL_LAYOUTS[header.group("kind")]
    date_at = start + _DATE_AT
    discussion_date = humans[date_at : date_at + 4]
    first_wage_at = header.end() + _WAGE_FROM_PREFIX
    footer_start = (
        first_wage_at + _WAGES_FROM_END_WITHOUT_EXTRA_TERMS
        if counted_terms
        else header.end() + wages_from_end
    ) - _DATES_FROM_END
    matches = [
        footer
        for footer in _FOOTER.finditer(humans, footer_start, following_start or len(humans))
        if humans.startswith(discussion_date, footer.start())
        and (
            humans.startswith(_LIST_SUFFIX, footer.end())
            if following_start is None
            else footer.end() == following_start
        )
    ]
    if len(matches) != 1:
        raise layout_mismatch(file_name, "an agent discussion has no unique footer", HUMANS_SECTION)
    footer = matches[0]
    discussed = decode_date(humans, date_at)
    proposed = decode_date(humans, footer.start("end_date"))
    wages = (
        _counted_wages(humans, footer.end(), first_wage_at)
        if counted_terms
        else _read_wages(humans, footer.end() - wages_from_end)
    )
    if discussed is None or proposed is None or proposed < discussed or wages is None:
        raise layout_mismatch(
            file_name, "an agent discussion has conflicting terms", HUMANS_SECTION
        )
    minimum, maximum, playing_time = wages
    return StoredAgentDiscussion(
        read_u32(humans, start + 6) - selector_adjustment,
        read_u32(humans, start + 10),
        discussed,
        proposed,
        minimum,
        maximum,
        playing_time,
    )


def read_agent_contract_discussions(
    humans: bytes, file_name: str, *, counted_terms: bool = False
) -> tuple[StoredAgentDiscussion, ...]:
    """Require the list's declared count and the repeated references in the record headers."""
    headers = tuple(
        header
        for header in _HEADER.finditer(humans)
        if decode_date(humans, header.start() + _DATE_AT) is not None
    )
    count_anchors: list[tuple[int, int]] = []
    for anchor in _LIST_ANCHOR.finditer(humans):
        first = anchor.end() + 4
        if first > len(humans):
            continue
        count = read_u32(humans, anchor.end())
        # Previous records can end with the same marker. Their next word is too large
        # to fit a list, unlike a declared count even when its first header is damaged.
        if count <= (len(humans) - first) // _ROW_HEADER_BYTES or humans.startswith(
            _ROW_TAG, first
        ):
            count_anchors.append((first, count))
    if len(count_anchors) > 1:
        list_start = (
            headers[0].start()
            if headers
            else next(
                (
                    start
                    for start, count in count_anchors
                    if count == 0 and humans.startswith(_LIST_SUFFIX, start)
                ),
                None,
            )
        )
        if list_start is not None:
            # A preceding counted list can use the same anchor with a different row tag.
            count_anchors = [
                anchor
                for anchor in count_anchors
                if anchor[0] >= list_start
                or not humans.startswith(_PRECEDING_LIST_ROW_TAG, anchor[0])
            ]
    if not count_anchors and not any(
        header.group("kind") in _RENEWAL_LAYOUTS for header in headers
    ):
        return ()
    if (
        len(count_anchors) != 1
        or count_anchors[0][1] != len(headers)
        or (headers and headers[0].start() != count_anchors[0][0])
        or (not headers and not humans.startswith(_LIST_SUFFIX, count_anchors[0][0]))
    ):
        raise layout_mismatch(
            file_name, "the agent discussion list cannot be bounded", HUMANS_SECTION
        )
    if not headers:
        return ()
    last = headers[-1]
    last_kind = last.group("kind")
    if last_kind not in _RENEWAL_LAYOUTS:
        footer_count = sum(
            humans.startswith(_LIST_SUFFIX, footer.end())
            for footer in _FOOTER.finditer(humans, last.end())
        )
        if footer_count == 0 and last_kind == _UNPAIRED_FOOTER_KIND:
            footer_count = sum(
                humans.startswith(_LIST_SUFFIX, footer.end())
                and decode_date(humans, footer.start("end_date")) is not None
                for footer in _UNPAIRED_FOOTER.finditer(humans, last.end())
            )
        if footer_count != 1:
            raise layout_mismatch(
                file_name, "the agent discussion list has no unique footer", HUMANS_SECTION
            )
    return tuple(
        _read_discussion(
            humans,
            header,
            following.start() if following else None,
            file_name,
            counted_terms=counted_terms,
        )
        for header, following in zip(headers, (*headers[1:], None), strict=True)
        if header.group("kind") in _RENEWAL_LAYOUTS
    )


def build_agent_contract_discussions(
    discussions: Sequence[StoredAgentDiscussion],
    club_uid: int,
    clubs: ClubIndex,
    records: PlayerRecords,
) -> tuple[AgentContractDiscussion, ...]:
    rows: list[AgentContractDiscussion] = []
    for discussion in discussions:
        if clubs.uid_by_club_index.get(discussion.club_index) != club_uid:
            continue
        position = records.position_by_pindex.get(discussion.player_pindex)
        rows.append(
            AgentContractDiscussion(
                club_uid,
                None if position is None else records.uids[position],
                discussion.discussed_on,
                discussion.proposed_end,
                discussion.weekly_wage_min,
                discussion.weekly_wage_max,
                CodedValue.from_raw(SquadStatus, discussion.playing_time),
            )
        )
    return tuple(rows)
