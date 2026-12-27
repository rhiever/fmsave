"""Decoding player records in `game_db` into `Player`.

`readers/player_scan.py` locates player records (the marker and completeness scans,
acceptance, and the private `PlayerRecords` index); this module turns one located record
into a public `Player`. A `PlayerDecoder`, built once per `players()` call from the save's
layout and its `ClubIndex`, holds everything a single record's decode needs, so decoding
never repeats a layout lookup, a team-to-club join, or a struct-layout computation.
"""

from __future__ import annotations

import functools
import struct
from array import array
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from fmsave._layouts import ContractLayout, GateBounds, PersonBlockLayout, PlayerRecordLayout
from fmsave._reader_stats import PlayerStats
from fmsave._scan import decode_date
from fmsave.models.common import TransferValueState, round_attribute_for_display
from fmsave.models.contracts import Contract
from fmsave.models.players import Ability, Attributes, Player, Positions, Reputation
from fmsave.readers._common import MISSING_REFERENCE
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.contracts import ContractDecoder, build_contract_decoder
from fmsave.readers.names import NamePools
from fmsave.readers.persons import PersonBlockDecoder, PersonTuple, build_person_block_decoder
from fmsave.readers.player_scan import (
    ClosingPersonHeader,
    HeaderLayout,
    build_header_layout,
    closing_person_header,
    indexed_struct,
    unordered_person_boundary,
)
from fmsave.readers.suspensions import SuspensionEntry, player_suspensions

# The club fields, team slot and stored registration club of one team id, in Player's order.
_TeamFields = tuple[
    int,
    "str | None",
    "str | None",
    "int | None",
    "int | None",
    "int | None",
    "int | None",
    int,
    "int | None",
    "str | None",
]

_DATE_CACHE_MISS = object()

_UINT32 = struct.Struct("<I")
_INT16 = struct.Struct("<h")

# The flag word sits before this block of unset dates. Variable-length data earlier
# in the record moves the block, even between saves from the same build.
_UNSET_TRAINING_DATE = struct.pack("<HH", 1, 1900)
_TRAINING_DATE_TRAILER = _UNSET_TRAINING_DATE + b"\0" + _UNSET_TRAINING_DATE * 2 + b"\xff"
_TRAINING_FLAGS_DISTANCE = 10
_WEAKER_FOOT_TRAINING = 0x20
_TRAINING_INTENSITY_DISTANCE = 15
_TRAINING_INTENSITY_LABELS = {0: "half", 1: "normal", 2: "double", 0xFF: "automatic"}
_TRAINING_NAME_LENGTH_OFFSET = len(_TRAINING_DATE_TRAILER) + 1
_TRAINING_NAME_TRAILER_BYTES = 12

_SCALE_TABLE = bytes(round_attribute_for_display(raw_value) for raw_value in range(256))

# The None/empty value for every person field, used when no person block validates.
_EMPTY_PERSON_TUPLE: tuple[
    None,
    None,
    None,
    None,
    None,
    None,
    None,
    None,
    None,
    tuple[()],
    tuple[()],
    tuple[()],
    tuple[()],
    None,
    None,
    tuple[()],
] = (None, None, None, None, None, None, None, None, None, (), (), (), (), None, None, ())


def _new_date_cache() -> dict[int, date | None]:
    return {}


def _derived_positions(
    ratings: bytes, position_codes: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(natural_positions, accomplished_positions): best rating first, ties in array order."""
    qualifying = [(rating, index) for index, rating in enumerate(ratings) if rating >= 15]
    qualifying.sort(key=lambda item: -item[0])
    natural_positions = tuple(position_codes[index] for rating, index in qualifying if rating >= 18)
    accomplished_positions = tuple(
        position_codes[index] for rating, index in qualifying if rating < 18
    )
    return natural_positions, accomplished_positions


def _transfer_value(raw_value: int, placeholder: int) -> tuple[int | None, TransferValueState]:
    if raw_value == MISSING_REFERENCE:
        return None, TransferValueState.UNSET
    if raw_value == placeholder:
        return None, TransferValueState.PLACEHOLDER
    if raw_value == 0:
        return None, TransferValueState.ZERO
    return raw_value, TransferValueState.OK


def _individual_training(
    game_db: bytes, start: int, person_start: int | None, *, has_verified_intensity: bool
) -> tuple[bool | None, str | None]:
    """Read individual settings from one recognizable block within the player's record."""
    if person_start is None:
        return None, None
    found: int | None = None
    search_start = start + _TRAINING_FLAGS_DISTANCE
    names_limit = person_start - _TRAINING_NAME_TRAILER_BYTES
    while (trailer := game_db.find(_TRAINING_DATE_TRAILER, search_start, person_start)) >= 0:
        search_start = trailer + len(_TRAINING_DATE_TRAILER)
        # The date trailer is followed by an optional counted name and three references.
        name_length_offset = trailer + _TRAINING_NAME_LENGTH_OFFSET
        name_start = name_length_offset + _UINT32.size
        if name_start > names_limit:
            continue
        name_length = _UINT32.unpack_from(game_db, name_length_offset)[0]
        if name_length > names_limit - name_start:
            continue
        if name_length:
            try:
                name = game_db[name_start : name_start + name_length].decode("utf-8")
            except UnicodeDecodeError:
                continue
            if not name.isprintable():
                continue
        if found is not None:
            return None, None
        found = trailer
    if found is None:
        return None, None

    weaker_foot = bool(game_db[found - _TRAINING_FLAGS_DISTANCE] & _WEAKER_FOOT_TRAINING)
    intensity_offset = found - _TRAINING_INTENSITY_DISTANCE
    intensity = None
    if has_verified_intensity and intensity_offset >= start:
        intensity = _TRAINING_INTENSITY_LABELS.get(game_db[intensity_offset])
    return weaker_foot, intensity


@dataclass(frozen=True, slots=True)
class _TailLayout:
    """A struct spanning transfer_value_offset..height_offset+1, and each field's index."""

    struct_object: struct.Struct
    start_offset: int
    transfer_value_index: int
    club_join_date_index: int
    match_sharpness_index: int
    condition_index: int
    height_index: int


_TAIL_FIELD_SPECS: tuple[tuple[str, str], ...] = (
    ("transfer_value_offset", "I"),
    ("club_join_date_offset", "I"),
    ("match_sharpness_offset", "H"),
    ("condition_offset", "H"),
    ("height_offset", "B"),
)


@functools.cache
def _tail_layout(layout: PlayerRecordLayout) -> _TailLayout:
    tail_struct, start_offset, index_by_field = indexed_struct(layout, _TAIL_FIELD_SPECS)
    return _TailLayout(
        struct_object=tail_struct,
        start_offset=start_offset,
        transfer_value_index=index_by_field["transfer_value_offset"],
        club_join_date_index=index_by_field["club_join_date_offset"],
        match_sharpness_index=index_by_field["match_sharpness_offset"],
        condition_index=index_by_field["condition_offset"],
        height_index=index_by_field["height_offset"],
    )


@functools.cache
def _attribute_struct_without_feet(layout: PlayerRecordLayout) -> struct.Struct:
    """Unpacks the 54-byte attribute slice, skipping the two foot-strength bytes."""
    first_index, second_index = sorted((layout.left_foot_index, layout.right_foot_index))
    before_count = first_index
    between_count = second_index - first_index - 1
    after_count = layout.attribute_count - second_index - 1
    return struct.Struct(f"<{before_count}Bx{between_count}Bx{after_count}B")


@dataclass(slots=True)
class PlayerDecoder:
    """Decodes player records for one save; built once per `players()` call.

    Holds every layout- and club-derived value a record decode needs, so a single record
    never repeats a layout lookup, a team-to-club join, or a date decode already seen.
    """

    layout: PlayerRecordLayout
    person_decoder: PersonBlockDecoder
    person_window_start_offset: int
    header_layout: HeaderLayout
    tail_layout: _TailLayout
    attribute_struct: struct.Struct
    scale_table: bytes
    team_fields: Mapping[int, _TeamFields]
    contract_decoder: ContractDecoder
    has_individual_training: bool
    has_verified_training_intensity: bool
    date_cache: dict[int, date | None] = field(default_factory=_new_date_cache)
    edited_attribute_records: int = 0

    def closing_header(
        self,
        game_db: bytes,
        record_offset: int,
        record_window_end: int,
        pindex: int,
        uid: int,
        *,
        is_last_record: bool,
        next_record_ambiguous: bool,
    ) -> ClosingPersonHeader | None:
        layout = self.layout
        # Prefer closing UIDs no higher than the next known record's UID when available.
        next_uid = (
            None
            if is_last_record or next_record_ambiguous
            else _UINT32.unpack_from(game_db, record_window_end + layout.uid_offset)[0]
        )
        # An ambiguous header still bounds the search, but cannot supply the closing UID.
        closing_search_end = (
            record_window_end + layout.pindex_offset if next_record_ambiguous else record_window_end
        )
        return closing_person_header(
            game_db,
            pindex,
            record_offset + layout.decode_extent,
            closing_search_end,
            uid,
            next_uid,
            allocated_uid_minimum=layout.allocated_uid_minimum,
            next_header_offset=(
                None if next_uid is None else record_window_end + layout.pindex_offset
            ),
        )

    def decode_person(
        self,
        game_db: bytes,
        record_offset: int,
        record_window_end: int,
        closing_header: ClosingPersonHeader | None,
        *,
        pindex: int,
        uid: int,
    ) -> PersonTuple | None:
        closing_offset = None if closing_header is None else closing_header.offset
        if (
            closing_offset is None
            and self.person_decoder.require_unique_candidate
            and (
                uid >= self.layout.allocated_uid_minimum
                or (
                    closing_header is not None
                    and closing_header.uid >= self.layout.allocated_uid_minimum
                )
            )
        ):
            # Out-of-order UIDs do not bound contracts. A confirmed next-person header
            # can still keep a neighboring person's name block outside this player's search.
            closing_offset = unordered_person_boundary(
                game_db,
                pindex,
                record_offset + self.layout.decode_extent,
                record_window_end,
                uid,
                self.layout,
            )
        person_window_end = record_window_end if closing_offset is None else closing_offset
        person_window_start = record_offset + self.person_window_start_offset
        return self.person_decoder.decode(game_db, person_window_start, person_window_end)

    def decode(
        self,
        game_db: bytes,
        record_offset: int,
        record_window_end: int,
        *,
        is_last_record: bool,
        suspension_entries: tuple[SuspensionEntry, ...] | None,
        next_record_ambiguous: bool = False,
        retirement_dates: tuple[date | None, date | None] = (None, None),
    ) -> tuple[Player, Contract | None]:
        """Decode one player record's public fields, including its person block and contract.

        `record_window_end` bounds the person-block and contract-chain search: the next
        record's offset, or `len(game_db)` for the last record (see `player_scan.window_end`).
        `is_last_record` tells the contract chain search and fallback reader whether
        `record_window_end` is that last-record `len(game_db)` case. `suspension_entries` are
        the record's entries from `readers.suspensions.locate_suspensions`, which fill
        `Player.suspensions`. An ambiguous next record still ends this record's window.
        """
        layout = self.layout
        header_layout = self.header_layout
        header_values = header_layout.struct_object.unpack_from(
            game_db, record_offset + header_layout.start_offset
        )
        uid: int = header_values[header_layout.uid_index]
        pindex: int = header_values[header_layout.pindex_index]
        home_reputation: int = header_values[header_layout.home_reputation_index]
        current_reputation: int = header_values[header_layout.current_reputation_index]
        world_reputation: int = header_values[header_layout.world_reputation_index]
        current_ability: int = header_values[header_layout.current_ability_index]
        potential_ability_raw: int = header_values[header_layout.potential_ability_index]
        reputation_bucket: int = header_values[header_layout.reputation_bucket_index]
        stored_team_id: int = header_values[header_layout.team_id_index]

        reputation = Reputation(
            reputation_bucket, home_reputation, current_reputation, world_reputation
        )
        if potential_ability_raw < 0:
            ability = Ability(current_ability, None, potential_ability_raw)
        else:
            ability = Ability(current_ability, potential_ability_raw, None)

        team_id = None if stored_team_id == MISSING_REFERENCE else stored_team_id
        team_fields = self.team_fields.get(team_id) if team_id is not None else None
        if team_fields is None:
            club_uid = club_name = club_short_name = None
            club_nation_id = club_fa_nation_id = None
            club_reputation = club_last_league_position = None
            team_slot = None
            team_club_uid = None
            team_club_name = None
        else:
            (
                club_uid,
                club_name,
                club_short_name,
                club_nation_id,
                club_fa_nation_id,
                club_reputation,
                club_last_league_position,
                team_slot,
                team_club_uid,
                team_club_name,
            ) = team_fields

        ratings_start = record_offset + layout.ratings_offset
        ratings = game_db[ratings_start : ratings_start + layout.ratings_count]
        positions = Positions(*ratings)
        natural_positions, accomplished_positions = _derived_positions(
            ratings, layout.position_codes
        )

        attributes_start = record_offset + layout.attributes_offset
        raw_attribute_bytes = game_db[attributes_start : attributes_start + layout.attribute_count]
        if max(raw_attribute_bytes) > layout.attribute_range[1]:
            self.edited_attribute_records += 1
        scaled_attribute_bytes = raw_attribute_bytes.translate(self.scale_table)
        raw_attributes = Attributes(*self.attribute_struct.unpack(raw_attribute_bytes))
        attributes = Attributes(*self.attribute_struct.unpack(scaled_attribute_bytes))
        raw_left_foot = raw_attribute_bytes[layout.left_foot_index]
        raw_right_foot = raw_attribute_bytes[layout.right_foot_index]
        left_foot = scaled_attribute_bytes[layout.left_foot_index]
        right_foot = scaled_attribute_bytes[layout.right_foot_index]

        tail_layout = self.tail_layout
        tail_values = tail_layout.struct_object.unpack_from(
            game_db, record_offset + tail_layout.start_offset
        )
        transfer_value_raw: int = tail_values[tail_layout.transfer_value_index]
        club_join_date_raw: int = tail_values[tail_layout.club_join_date_index]
        raw_match_sharpness: int = tail_values[tail_layout.match_sharpness_index]
        raw_condition: int = tail_values[tail_layout.condition_index]
        height_cm: int = tail_values[tail_layout.height_index]
        morale_offset = layout.morale_offset
        raw_morale = None if morale_offset is None else game_db[record_offset + morale_offset]

        fatigue_offset = layout.fatigue_offset
        raw_fatigue = (
            None
            if fatigue_offset is None
            else _INT16.unpack_from(game_db, record_offset + fatigue_offset)[0]
        )

        transfer_value, transfer_value_state = _transfer_value(
            transfer_value_raw, layout.transfer_value_placeholder
        )
        club_join_date = self._cached_date(
            game_db, record_offset + layout.club_join_date_offset, club_join_date_raw
        )

        closing_header = self.closing_header(
            game_db,
            record_offset,
            record_window_end,
            pindex,
            uid,
            is_last_record=is_last_record,
            next_record_ambiguous=next_record_ambiguous,
        )
        unique_id = None if closing_header is None else closing_header.uid
        closing_offset = None if closing_header is None else closing_header.offset
        person = self.decode_person(
            game_db, record_offset, record_window_end, closing_header, pindex=pindex, uid=uid
        )
        weaker_foot_training = individual_training_intensity = None
        if self.has_individual_training:
            weaker_foot_training, individual_training_intensity = _individual_training(
                game_db,
                record_offset + layout.decode_extent,
                self.person_decoder.last_block_start,
                has_verified_intensity=self.has_verified_training_intensity,
            )
        (
            name,
            first_name,
            last_name,
            common_name,
            full_name,
            legal_name,
            birth_date,
            age,
            nation_id,
            second_nation_ids,
            home_grown_nation_ids,
            home_grown_club_uids,
            home_grown_club_names,
            personality,
            trait_bits,
            traits,
        ) = _EMPTY_PERSON_TUPLE if person is None else person

        contract, on_loan, loan_parent_club_uid, loan_parent_club_name, loan_start, loan_end = (
            self.contract_decoder.decode(
                game_db,
                record_offset,
                record_window_end,
                is_last_record,
                pindex,
                uid,
                name,
                club_uid,
                registration_missing=stored_team_id == MISSING_REFERENCE,
                object_end=closing_offset,
            )
        )

        suspensions = (
            None
            if suspension_entries is None
            else player_suspensions(suspension_entries)
            if suspension_entries
            else ()
        )

        # Positional, matching Player's field order in models/players.py.
        player = Player(
            uid,
            unique_id,
            name,
            first_name,
            last_name,
            common_name,
            full_name,
            legal_name,
            birth_date,
            age,
            nation_id,
            second_nation_ids,
            home_grown_nation_ids,
            home_grown_club_uids,
            home_grown_club_names,
            height_cm,
            ability,
            reputation,
            club_uid,
            club_name,
            club_short_name,
            club_nation_id,
            club_fa_nation_id,
            club_reputation,
            club_last_league_position,
            team_id,
            team_slot,
            team_club_uid,
            team_club_name,
            club_join_date,
            natural_positions,
            accomplished_positions,
            personality,
            attributes,
            raw_attributes,
            left_foot,
            right_foot,
            raw_left_foot,
            raw_right_foot,
            positions,
            transfer_value,
            transfer_value_state,
            raw_condition,
            raw_match_sharpness,
            traits,
            trait_bits,
            on_loan,
            loan_parent_club_uid,
            loan_parent_club_name,
            loan_start,
            loan_end,
            contract,
            suspensions,
            raw_morale=raw_morale,
            raw_fatigue=raw_fatigue,
            weaker_foot_training=weaker_foot_training,
            individual_training_intensity=individual_training_intensity,
            retirement_announcement_date=retirement_dates[0],
            retirement_date=retirement_dates[1],
        )
        return player, contract

    def _cached_date(self, game_db: bytes, date_offset: int, raw_date: int) -> date | None:
        """The date at date_offset, decoded by fmsave._scan.decode_date on a cache miss."""
        cache = self.date_cache
        cached = cache.get(raw_date, _DATE_CACHE_MISS)
        if cached is not _DATE_CACHE_MISS:
            return cached  # type: ignore[return-value]
        decoded = decode_date(game_db, date_offset)
        cache[raw_date] = decoded
        return decoded


def collect_player_stats(
    players: Sequence[Player], decoder: PlayerDecoder, markerless_count: int, bounds: GateBounds
) -> PlayerStats:
    """Count what the player checks look at, in one loop over the decoded players.

    The relation counts come from the person-block decoder, which kept them while it read each
    relation list; `markerless_count` comes from the record scan. The ranges counted inside
    come from `bounds`.
    """
    with_person_block = 0
    with_resolved_name = 0
    handling_above_finishing = 0
    outfield_players = 0
    outfield_goalkeeper_block_low = 0
    with_natural_position = 0
    condition_sharpness_in_range = 0
    with_valid_join_date = 0
    world_not_above_current = 0
    home_near_current = 0
    with_team = 0
    team_resolved = 0
    aged_in_range = 0
    home_grown_club_refs = 0
    home_grown_club_refs_resolved = 0
    height_counts = [0] * 256
    ages = array("i")
    append_age = ages.append
    lowest_age, highest_age = bounds.age_range_years
    home_reputation_window = bounds.home_reputation_window
    condition_sharpness_maximum = bounds.condition_sharpness_maximum
    natural_goalkeeper_rating = bounds.natural_goalkeeper_rating
    goalkeeper_block_low_maximum = bounds.goalkeeper_block_low_maximum
    for player in players:
        if player.personality is not None:
            with_person_block += 1
            if player.name:
                with_resolved_name += 1
        raw_attributes = player.raw_attributes
        if raw_attributes.handling > raw_attributes.finishing:
            handling_above_finishing += 1
        if player.positions.gk < natural_goalkeeper_rating:
            outfield_players += 1
            if (
                raw_attributes.handling <= goalkeeper_block_low_maximum
                and raw_attributes.throwing <= goalkeeper_block_low_maximum
            ):
                outfield_goalkeeper_block_low += 1
        if player.natural_positions:
            with_natural_position += 1
        height_counts[player.height_cm] += 1
        if (
            player.raw_condition <= condition_sharpness_maximum
            and player.raw_match_sharpness <= condition_sharpness_maximum
        ):
            condition_sharpness_in_range += 1
        if player.club_join_date is not None:
            with_valid_join_date += 1
        reputation = player.reputation
        current_reputation = reputation.current
        if reputation.world <= current_reputation:
            world_not_above_current += 1
        if abs(reputation.home - current_reputation) <= home_reputation_window:
            home_near_current += 1
        if player.team_id is not None:
            with_team += 1
            if player.club_uid is not None:
                team_resolved += 1
        age = player.age
        if age is not None:
            append_age(age)
            if lowest_age <= age <= highest_age:
                aged_in_range += 1
        home_grown_club_uids = player.home_grown_club_uids
        if home_grown_club_uids:
            reference_count = len(home_grown_club_uids)
            home_grown_club_refs += reference_count
            home_grown_club_refs_resolved += reference_count - home_grown_club_uids.count(None)
    lowest_height, highest_height = bounds.height_range_cm
    person_decoder = decoder.person_decoder
    unresolved_home_grown = person_decoder.home_grown_unresolved_refs
    return PlayerStats(
        records=len(players),
        markerless=markerless_count,
        edited_attributes=decoder.edited_attribute_records,
        with_person_block=with_person_block,
        with_resolved_name=with_resolved_name,
        relation_entries=person_decoder.relation_entry_count,
        relation_sentinel_ok=person_decoder.relation_sentinel_ok_count,
        second_nation_entries=person_decoder.second_nation_entry_count,
        second_nation_qualifier_ok=person_decoder.second_nation_qualifier_ok_count,
        handling_above_finishing=handling_above_finishing,
        outfield_players=outfield_players,
        outfield_goalkeeper_block_low=outfield_goalkeeper_block_low,
        with_natural_position=with_natural_position,
        height_in_range=sum(height_counts[lowest_height : highest_height + 1]),
        condition_sharpness_in_range=condition_sharpness_in_range,
        with_valid_join_date=with_valid_join_date,
        world_not_above_current=world_not_above_current,
        home_near_current=home_near_current,
        with_team=with_team,
        team_resolved=team_resolved,
        aged_in_range=aged_in_range,
        home_grown_club_refs=home_grown_club_refs,
        home_grown_club_refs_resolved=home_grown_club_refs_resolved,
        ages=ages,
        heights_median=_low_median_of_counts(height_counts),
        home_grown_refs_to_extended_rows=unresolved_home_grown.get("extended_row", 0),
        home_grown_refs_to_unanchored_rows=unresolved_home_grown.get("unanchored_row", 0),
        home_grown_refs_to_rejected_rows=unresolved_home_grown.get("rejected_row", 0),
        home_grown_refs_out_of_range=unresolved_home_grown.get("out_of_range", 0),
        home_grown_refs_empty=unresolved_home_grown.get("empty", 0),
        home_grown_refs_other=unresolved_home_grown.get("other", 0),
    )


def _low_median_of_counts(value_counts: Sequence[int]) -> int | None:
    """The low median of values given as a count per value (index), or None with no values."""
    total = sum(value_counts)
    if total == 0:
        return None
    median_position = (total - 1) // 2
    seen = 0
    for value, count in enumerate(value_counts):
        seen += count
        if seen > median_position:
            return value
    return None


def build_player_decoder(
    layout: PlayerRecordLayout,
    club_index: ClubIndex,
    name_pools: NamePools,
    clock: date,
    person_layout: PersonBlockLayout,
    contract_layout: ContractLayout,
    file_name: str,
    *,
    has_individual_training: bool = False,
    has_verified_training_intensity: bool = False,
) -> PlayerDecoder:
    """Build the per-save decoder from the save's layout, its ClubIndex, name pools and clock."""
    team_fields: dict[int, _TeamFields] = {}
    affiliate_team_to_club = club_index.affiliate_team_to_club
    for team_id, (storing_club_uid, stored_slot) in club_index.team_to_club.items():
        # A team another club controls is fielded by that club, in a slot of its team list.
        fielding_club = affiliate_team_to_club.get(team_id)
        if fielding_club is None:
            club_uid, team_slot = storing_club_uid, stored_slot
            registration_club_uid: int | None = None
            registration_club_name: str | None = None
        else:
            club_uid, team_slot = fielding_club
            registration_club_uid = storing_club_uid
            registration_club_name = club_index.club_by_uid[storing_club_uid].name
        club = club_index.club_by_uid[club_uid]
        team_fields[team_id] = (
            club_uid,
            club.name,
            club.short_name,
            club.nation_id,
            club.fa_nation_id,
            club.reputation,
            club.last_league_position,
            team_slot,
            registration_club_uid,
            registration_club_name,
        )
    person_decoder = build_person_block_decoder(
        person_layout, name_pools, club_index, clock, file_name
    )
    return PlayerDecoder(
        layout=layout,
        person_decoder=person_decoder,
        person_window_start_offset=person_layout.window_start_offset,
        header_layout=build_header_layout(layout),
        tail_layout=_tail_layout(layout),
        attribute_struct=_attribute_struct_without_feet(layout),
        scale_table=_SCALE_TABLE,
        team_fields=team_fields,
        contract_decoder=build_contract_decoder(contract_layout, club_index, clock, file_name),
        has_individual_training=has_individual_training,
        has_verified_training_intensity=has_verified_training_intensity,
    )
