"""The Save object returned by fmsave.open."""

from __future__ import annotations

import datetime
import os
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from types import TracebackType
from typing import NamedTuple, Self, cast

from fmsave import _checks
from fmsave._checks import GateResult, ReaderCheck
from fmsave._container import (
    ContainerIndex,
    open_verified,
    read_index,
    read_region_frames_bounded,
    read_section,
    read_section_heads,
)
from fmsave._context import SaveContext, closed_save_error
from fmsave._errors import (
    CorruptSaveError,
    FmsaveError,
    ManagedClubAmbiguityError,
    ReaderCheckError,
    ReaderCheckWarning,
    UnsupportedGameError,
)
from fmsave._frozen import FrozenMapping
from fmsave._layouts import (
    ContractLayout,
    FixtureCalendarLayout,
    GateBounds,
    HumansLayout,
    Layout,
    LayoutMatch,
    LeagueTableLayout,
    MatchReportLayout,
    MatchSummaryLayout,
    PersonBlockLayout,
    SaveSummaryLayout,
    StadiumTableLayout,
    StaffLayout,
    StageResultLayout,
    SuspensionLayout,
    find_layout,
)
from fmsave._layouts.fm27_27_1_1 import BUILD as FM27_27_1_1_BUILD
from fmsave._layouts.fm27_27_2_0 import BUILD as FM27_27_2_0_BUILD
from fmsave._layouts.fm27_27_2_1 import BUILD as FM27_27_2_1_BUILD
from fmsave._reader_stats import ResultStats, SelectionStats, TacticStats
from fmsave._version import read_save_metadata, read_structured_summary
from fmsave.models.affiliates import AffiliateGroup
from fmsave.models.agent_contract_discussions import AgentContractDiscussion
from fmsave.models.board_requests import BoardRequest
from fmsave.models.captaincy import Captaincy
from fmsave.models.clubs import Club
from fmsave.models.competition_objectives import CompetitionObjective
from fmsave.models.competitions import Competition, Stage
from fmsave.models.contracts import Contract
from fmsave.models.facilities import ClubFacilities
from fmsave.models.finances import FinanceMonth, Sponsorship
from fmsave.models.fixtures import Fixture
from fmsave.models.injuries import InjuryRecord, InjuryType
from fmsave.models.jobs import JobVacancy
from fmsave.models.league_tables import LeagueTable
from fmsave.models.managed import ManagedClub
from fmsave.models.matches import PlayerMatchStats
from fmsave.models.meta import ReaderAvailability, SaveInfo
from fmsave.models.nations import Nation
from fmsave.models.officials import Official
from fmsave.models.pending_contract_renewals import PendingContractRenewal
from fmsave.models.players import Player
from fmsave.models.promises import PlayerPromise
from fmsave.models.rules import CompetitionRules, TransferWindow
from fmsave.models.season_history import PlayerSeasonHistory
from fmsave.models.season_stats import PlayerSeasonStats
from fmsave.models.squad_planner import SquadPlannerSlot
from fmsave.models.stadiums import Stadium
from fmsave.models.staff import Staff, StaffCandidate, StaffList
from fmsave.models.suspensions import Suspension
from fmsave.models.tactics import Selection, SetPieceRoutine, Tactic
from fmsave.models.team_match_stats import TeamMatchStats
from fmsave.models.training import MentoringGroup, TeamTraining
from fmsave.models.transfer_offers import LoanOffer, TransferOffer
from fmsave.name_maps import (
    _EMPTY_COMPETITION_NAMES,  # pyright: ignore[reportPrivateUsage]
    _normalized_competition_names,  # pyright: ignore[reportPrivateUsage]
)
from fmsave.readers._common import (
    FEEDER_SECTION,
    GAME_DB_SECTION,
    HUMANS_SECTION,
    INJURY_MANAGER_SECTION,
    INTERACTION_MANAGER_SECTION,
    JOB_CENTRE_SECTION,
    MANAGER_MANAGER_SECTION,
    MATCH_REPORTS_SECTION,
    MISSING_REFERENCE,
    SAVE_SUMMARY_SECTION,
    SPAN_REGION,
    TACTICS_SECTION,
    TRAINING_SECTION,
    layout_mismatch,
)
from fmsave.readers.affiliates import (
    build_affiliate_groups,
    find_affiliate_layout,
    walk_affiliate_groups,
)
from fmsave.readers.agent_contract_discussions import (
    AGENT_DISCUSSIONS_SCHEMA,
    build_agent_contract_discussions,
    read_agent_contract_discussions,
)
from fmsave.readers.board_requests import (
    BOARD_REJECTION_NEWS_SCHEMA,
    BOARD_REJECTION_NEWS_SECTION,
    BOARD_REQUESTS_SCHEMA,
    read_board_requests,
    read_competition_objectives,
)
from fmsave.readers.clubs import ClubIndex
from fmsave.readers.facilities import find_facility_layout, read_club_facilities
from fmsave.readers.finances import find_finance_layouts, read_club_finances
from fmsave.readers.fixtures import build_fixtures_with_offsets
from fmsave.readers.fm27_span import Fm27Span, Fm27SpanLimits, read_fm27_span
from fmsave.readers.injuries import (
    build_injury_records,
    find_injury_manager_layout,
    find_injury_type_layout,
    read_injury_types,
    walk_injury_manager,
)
from fmsave.readers.jobs import find_job_centre_layout, read_job_vacancies
from fmsave.readers.league_tables import build_league_tables
from fmsave.readers.managed import (
    find_managed_club_layouts,
    first_human,
    resolve_managed_clubs,
)
from fmsave.readers.match_summaries import (
    MatchSummaryScores,
    find_match_summary_layout,
    locate_match_summary_scores,
    locate_officials,
)
from fmsave.readers.matches import (
    build_player_match_stats,
    find_match_record_layout,
    locate_match_records,
)
from fmsave.readers.nations import find_nation_table_layout, read_nations
from fmsave.readers.pending_contract_renewals import (
    CONTRACT_RENEWALS_SCHEMA,
    CONTRACT_RENEWALS_SECTION,
    EDIT_SESSION_SCHEMA,
    EDIT_SESSION_SECTION,
    build_pending_contract_renewals,
    read_pending_renewal_markers,
    resolve_renewal_players,
)
from fmsave.readers.persons import PersonBlockDecoder, build_person_block_decoder
from fmsave.readers.player_scan import PlayerRecords, window_end
from fmsave.readers.players import build_player_decoder, collect_player_stats
from fmsave.readers.promises import PROMISES_SCHEMA, build_player_promises, read_human_promises
from fmsave.readers.results import (
    apply_results,
    calendar_dates,
    find_result_layout,
    locate_stage_results,
    result_in_scope,
)
from fmsave.readers.retirements import (
    RETIREMENT_SCHEMA,
    RETIREMENT_SECTION,
    read_announced_retirements,
)
from fmsave.readers.rules import (
    build_competition_rules,
    find_transfer_window_layouts,
    read_transfer_windows,
)
from fmsave.readers.season_history import (
    ARCHIVE_SECTION,
    build_history,
    find_history_layout,
    history_selector,
    read_history_index,
)
from fmsave.readers.season_stats import (
    GOALKEEPER_POSITION,
    SeasonPlayer,
    build_season_stats,
    find_season_stats_layout,
    read_season_stats_section,
)
from fmsave.readers.span import SPAN_RECORDS_CACHE_KEY, SpanRecords
from fmsave.readers.squad_planner import (
    PlannerSelectors,
    build_squad_planner,
    find_multiplayer_squad_planner_layout,
    find_squad_planner_layout,
    multiplayer_planners_by_team,
    read_multiplayer_planner_selectors,
    read_planner_selectors,
)
from fmsave.readers.stadiums import (
    StadiumIndex,
    build_stadiums,
    find_stadium_layout,
    stadium_table_stats,
)
from fmsave.readers.staff import (
    find_staff_layouts,
    locate_human_header,
    read_staff,
    read_staff_candidates,
    resolve_staff_uids,
)
from fmsave.readers.stages import StageIndex, named_stages
from fmsave.readers.suspensions import (
    SuspensionEntry,
    locate_suspensions,
    named_entries,
    suspension_rows,
    suspension_stats,
)
from fmsave.readers.tactics import (
    CAPTAINCY_SCHEMAS_BY_BUILD,
    build_selection_table,
    build_tactic_tables,
    find_tactics_layout,
    read_captaincy,
    read_tactics_header,
    walk_tactic_blocks,
)
from fmsave.readers.team_match_stats import read_team_match_stats
from fmsave.readers.training import (
    build_training_tables,
    find_training_layout,
    locate_schedule_library,
    unmanaged_training_stats,
    walk_training_blocks,
)
from fmsave.readers.transfer_offers import (
    TRANSFER_SCHEMAS,
    TRANSFER_SECTION,
    ActiveTransferBids,
    build_managed_transfer_offers,
    has_verified_loan_offer_layout,
    read_active_transfer_bids,
)
from fmsave.table import Table

CLUBS_TABLE_CACHE_KEY = "table:clubs"
PLAYERS_TABLE_CACHE_KEY = "table:players"
CONTRACTS_TABLE_CACHE_KEY = "table:contracts"
SUSPENSIONS_TABLE_CACHE_KEY = "table:suspensions"
MANAGED_CLUBS_TABLE_CACHE_KEY = "table:managed_clubs"
MANAGED_HUMAN_SELECTOR_CACHE_KEY = "managed:human_selector"
STAGES_TABLE_CACHE_KEY = "table:stages"
NATIONS_TABLE_CACHE_KEY = "table:nations"
COMPETITIONS_TABLE_CACHE_KEY = "table:competitions"
FIXTURES_TABLE_CACHE_KEY = "table:fixtures"
OFFICIALS_TABLE_CACHE_KEY = "table:officials"
TRANSFER_WINDOWS_TABLE_CACHE_KEY = "table:transfer_windows"
TRANSFER_OFFERS_TABLE_CACHE_KEY = "table:transfer_offers"
LOAN_OFFERS_TABLE_CACHE_KEY = "table:loan_offers"
TRANSFER_BIDS_CACHE_KEY = "transfer_bids"
TRANSFER_OFFER_TABLES_CACHE_KEY = "transfer_offer_tables"
LEAGUE_TABLES_TABLE_CACHE_KEY = "table:league_tables"
COMPETITION_RULES_TABLE_CACHE_KEY = "table:competition_rules"
PLAYER_MATCH_STATS_TABLE_CACHE_KEY = "table:player_match_stats"
TEAM_MATCH_STATS_TABLE_CACHE_KEY = "table:team_match_stats"
PLAYER_SEASON_HISTORY_TABLE_CACHE_KEY = "table:player_season_history"
HISTORY_SELECTORS_CACHE_KEY = "player_history_selectors"
OMITTED_HISTORY_SELECTORS_CACHE_KEY = "omitted_player_history_selectors"
PLAYER_SEASON_STATS_TABLE_CACHE_KEY = "table:player_season_stats"
INJURY_TYPES_TABLE_CACHE_KEY = "table:injury_types"
INJURIES_TABLE_CACHE_KEY = "table:injuries"
FINANCE_TABLES_CACHE_KEY = "finance_tables"
SPONSORSHIPS_TABLE_CACHE_KEY = "table:sponsorships"
FACILITIES_TABLE_CACHE_KEY = "table:facilities"
AFFILIATES_TABLE_CACHE_KEY = "table:affiliates"
JOB_VACANCIES_TABLE_CACHE_KEY = "table:job_vacancies"
STADIUMS_TABLE_CACHE_KEY = "table:stadiums"
STAFF_TABLE_CACHE_KEY = "table:staff"
STAFF_CANDIDATES_TABLE_CACHE_KEY = "table:staff_candidates"
STAFF_LISTS_TABLE_CACHE_KEY = "table:staff_lists"
SQUAD_PLANNER_TABLE_CACHE_KEY = "table:squad_planner"
SQUAD_PLANNER_TEAM_TABLES_CACHE_KEY = "table:squad_planner_teams"
PLAYER_PROMISES_TABLE_CACHE_KEY = "table:player_promises"
AGENT_CONTRACT_DISCUSSIONS_TABLE_CACHE_KEY = "table:agent_contract_discussions"
PENDING_CONTRACT_RENEWALS_TABLE_CACHE_KEY = "table:pending_contract_renewals"
TACTICS_TABLE_CACHE_KEY = "table:tactics"
SET_PIECES_TABLE_CACHE_KEY = "table:set_pieces"
SELECTIONS_TABLE_CACHE_KEY = "table:selections"
TRAINING_TABLE_CACHE_KEY = "table:training"
MENTORING_TABLE_CACHE_KEY = "table:mentoring"

# What each shared decode is kept under. While nothing is stored there the decode has not
# finished, which is what tells a failed pass from a failed reader of a pass that ran.
_SHARED_PASS_CACHE_KEYS: Mapping[str, str] = {
    _checks.PLAYER_PASS: PLAYERS_TABLE_CACHE_KEY,
    _checks.SPAN_PASS: SPAN_RECORDS_CACHE_KEY,
    _checks.FINANCE_PASS: FINANCE_TABLES_CACHE_KEY,
    _checks.STAFF_PASS: STAFF_TABLE_CACHE_KEY,
    _checks.TACTICS_PASS: TACTICS_TABLE_CACHE_KEY,
    _checks.TRAINING_PASS: TRAINING_TABLE_CACHE_KEY,
}


class _TransferOfferTables(NamedTuple):
    """The permanent and loan offer tables decoded from the same transfer section."""

    transfers: Table[TransferOffer]
    loans: Table[LoanOffer]
    transfer_checks: tuple[ReaderCheck, ...] = ()
    loan_checks: tuple[ReaderCheck, ...] = ()


def _offer_people_check(
    reader: str, gate_name: str, row_count: int, unjoined: tuple[int, ...], staff: set[int]
) -> ReaderCheck:
    staff_bids = sum(selector in staff for selector in unjoined)
    unresolved = len(unjoined) - staff_bids
    return ReaderCheck(
        reader,
        row_count,
        (GateResult(gate_name, unresolved, None, 0, unresolved == 0, applied=True),),
        FrozenMapping(
            {
                "staff_bids_excluded": staff_bids,
                "unresolved_person_selectors": unresolved,
            }
        ),
    )


class _FinanceTables(NamedTuple):
    """The two tables built in one pass over the club records."""

    finances: Table[FinanceMonth]
    sponsorships: Table[Sponsorship]
    sponsorship_check: ReaderCheck


# What a save with no managed club counts: a manager between jobs has no team block at all, so
# every tactic check stands aside rather than judging an empty result.
_EMPTY_TACTIC_STATS = TacticStats(
    managed_club_exists=False,
    club_team_count=0,
    header_blocks=0,
    stored_blocks=0,
    stored_club_blocks=0,
    blocks_found=0,
    selector_matches=False,
    selection_selectors=0,
    selection_selectors_resolved=0,
    selection_selectors_at_club=0,
    tactic_blocks=0,
    tactic_blocks_count_matching=0,
    stored_tactics=0,
    preset_tactics=0,
    slot_walks_complete=0,
    oop_index_permutations=0,
    routine_blocks=0,
    routine_blocks_complete=0,
    routines=0,
    named_routines=0,
)
_EMPTY_SELECTION_STATS = SelectionStats(
    managed_club_exists=False, picks=0, picks_resolved=0, picks_at_club=0
)


class _TacticTables(NamedTuple):
    """The three tables one walk over the manager's team blocks builds, and their _checks.

    `failed_selection_check` is set when the selection check failed on a strict save: the
    other two tables are kept, and only `selections()` raises.
    """

    tactics: Table[Tactic]
    set_pieces: Table[SetPieceRoutine]
    selections: Table[Selection]
    reader_checks: tuple[ReaderCheck, ...]
    failed_selection_check: ReaderCheck | None = None


class _StaffTables(NamedTuple):
    """The two tables one decode pass over the club lists and the staff objects builds."""

    staff: Table[Staff]
    staff_lists: Table[StaffList]
    reader_checks: tuple[ReaderCheck, ...]


class _TrainingTables(NamedTuple):
    """The two tables one walk over the training section builds, and their _checks."""

    training: Table[TeamTraining]
    mentoring: Table[MentoringGroup]
    reader_checks: tuple[ReaderCheck, ...]


class _PlayerTables(NamedTuple):
    """The three tables one decode pass over the player records builds, and their _checks.

    `failed_suspension_check` is set when a build that judges suspensions apart from the pass
    failed that check: the suspension table is then empty and must not be handed out.
    """

    players: Table[Player]
    contracts: Table[Contract]
    suspensions: Table[Suspension]
    reader_checks: tuple[ReaderCheck, ...]
    failed_suspension_check: ReaderCheck | None = None


def _passed_suspensions(tables: _PlayerTables) -> Table[Suspension]:
    """The pass's suspension table, or the error of the check it failed on its own.

    Raises:
        ReaderCheckError: The suspension check was judged apart from the pass and failed.
    """
    if tables.failed_suspension_check is not None:
        _checks.enforce_checks((tables.failed_suspension_check,), strict=True)
    return tables.suspensions


def _passed_selections(tables: _TacticTables) -> Table[Selection]:
    """The walk's selection table, or the error of the check it failed on its own.

    Raises:
        ReaderCheckError: The selection check failed on a strict save.
    """
    if tables.failed_selection_check is not None:
        _checks.enforce_checks((tables.failed_selection_check,), strict=True)
    return tables.selections


def _check_cache_key(reader_name: str) -> str:
    return f"check:{reader_name}"


def _returning[ValueT](value: ValueT) -> Callable[[], ValueT]:
    return lambda: value


class Save:
    """A supported Football Manager save opened for reading.

    Opening reads only the header, the directory and the save metadata; the file is
    not kept open. Each reader reopens the file, checks that it has not changed since
    it was opened, and reads only the parts it needs.

    Reader checks warn with `ReaderCheckWarning` and leave the table available by default.
    In strict mode, blocking checks raise `ReaderCheckError` and advisory checks still warn.
    Structural failures raise in either mode. `fmsave.validate_save` reports each reader's
    checks without raising or warning.

    A Save is not thread-safe: use one Save per thread. Records and tables it returns
    are immutable, safe to share, and keep working after the Save is closed.
    """

    __slots__ = (
        "_container_index",
        "_context",
        "_info",
        "_simulation_date",
        "_strict",
        "_warned_readers",
    )

    def __init__(
        self,
        container_index: ContainerIndex,
        info: SaveInfo,
        *,
        strict: bool = False,
        competition_names: FrozenMapping[int, str] = _EMPTY_COMPETITION_NAMES,
        _simulation_date: datetime.date | None = None,
    ) -> None:
        self._container_index = container_index
        self._info = info
        self._simulation_date = _simulation_date
        # Settled when the save is opened and never changed afterwards, which is what makes a
        # failed check safe to cache: the result cache remembers a build that raised the
        # library's own error and raises it again without rebuilding, so a reader that raised
        # for a failed check must raise for every later call on this save. Nothing may switch
        # this on or off around a call. `validate_save` used to, and a caller who ran it on a
        # save opened the ordinary way was left with readers that raised ever after.
        self._strict = strict
        # The readers already warned about, so a save warns at most once for each of them.
        self._warned_readers: set[str] = set()
        self._context = SaveContext(container_index, info, competition_names=competition_names)

    @property
    def info(self) -> SaveInfo:
        """Game, build, database version, in-game date and section schemas."""
        return self._info

    def experimental_span(self) -> Fm27Span:
        """Partially decoded raw FM27 fixture cores and counted rules, not semantic tables.

        Available for supported FM27 builds. This does not
        identify the authoritative fixture calendar or link rules to competitions. Unknown
        status is None, never an assumed unplayed match; each raw record names unsupported
        fields. The bounded pass is cached without retaining decompressed section bytes.
        """
        self._require_open()
        if self._info.game != "FM27":
            raise UnsupportedGameError(
                "experimental_span is available only for supported FM27 builds"
            )
        return self._context.cached("fm27:raw_span", self._read_experimental_span)

    def _read_experimental_span(self) -> Fm27Span:
        index = self._require_open()
        clock = self._info.game_date
        if clock is None:
            raise ReaderCheckError("experimental FM27 span requires a readable save clock")
        limits = Fm27SpanLimits()
        frames = read_region_frames_bounded(
            index,
            SPAN_REGION,
            maximum_frames=limits.maximum_frames,
            maximum_decompressed_bytes=limits.maximum_span_bytes,
            maximum_frame_output_bytes=limits.maximum_frame_bytes,
        )
        return read_fm27_span(frames, clock_year=clock.year, limits=limits)

    @property
    def closed(self) -> bool:
        """Whether the save has been closed. Readers raise SaveClosedError once it is."""
        return self._context.closed

    def reader_check(self, reader_name: str) -> ReaderCheck | None:
        """Return the cached checks for a reader, including failed advisory and blocking gates.

        This lookup never reads save sections or evaluates additional checks. A shared
        decode pass can cache checks for multiple readers. Returns None when no
        `ReaderCheck` has been cached, including unknown reader names and readers
        that run without caching their own checks. This can occur even after a
        reader has returned a table. In strict mode, `GateCheckError.checks` carries
        the checks from a failed pass.

        Raises:
            SaveClosedError: The save is closed.
        """
        stored = self._context.cached_value(_check_cache_key(reader_name))
        return stored if isinstance(stored, ReaderCheck) else None

    def reader_checks(self) -> Mapping[str, ReaderCheck]:
        """Return an immutable snapshot of every currently cached reader check.

        Like `reader_check()`, this lookup performs no additional decoding. Shared
        decode passes can cache checks for several readers. Readers without a cached
        check are omitted. A snapshot remains available after the save closes.

        Raises:
            SaveClosedError: The save is closed.
        """
        return FrozenMapping(
            {
                check.reader: check
                for check in self._context.cached_values(_check_cache_key(""))
                if isinstance(check, ReaderCheck)
            }
        )

    _reader_check = reader_check

    def reader_availability(self) -> Mapping[str, ReaderAvailability]:
        """Check build, schema, and manager-count requirements before running a reader.

        Returns an immutable mapping keyed by reader method name. It covers
        `board_requests`, `captaincy`, `competition_objectives`, `agent_contract_discussions`,
        `pending_contract_renewals`, `transfer_offers`, and `loan_offers`. Other readers are omitted.

        `supported` means the reader can be tried. It may return an empty table or raise an
        error when run. `unsupported_layout` means the game, build, or section schema is
        unsupported. `unsupported_manager_count` means the save has multiple managers
        and the reader requires a single-manager save. `unknown_manager_count` means the manager header could not be read.

        This lookup can read the manager section's prefix. It does not run table readers or
        decode the game database or span. Gate checks and fallback warnings occur during reads.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed before the manager header could be read.
        """
        index = self._require_open()
        manager_layouts = {
            "captaincy": self._captaincy_humans_layout(),
            "competition_objectives": self._competition_objectives_humans_layout(),
            "agent_contract_discussions": self._fm27_manager_humans_layout(),
            "pending_contract_renewals": self._pending_renewals_humans_layout(),
        }
        length = max(
            (
                max(layout.human_count_offset + 2, layout.first_selector_offset + 4)
                for layout in manager_layouts.values()
                if layout is not None
            ),
            default=0,
        )
        manager_head = b""
        if length:
            try:
                manager_head = read_section_heads(index, (HUMANS_SECTION,), length)[HUMANS_SECTION]
            except CorruptSaveError:
                # A damaged manager section does not determine the layout of other readers.
                pass

        offer_status: ReaderAvailability = (
            "supported" if self._transfer_offer_schema() is not None else "unsupported_layout"
        )
        statuses: dict[str, ReaderAvailability] = {
            "board_requests": "supported"
            if self._has_board_request_layout()
            else "unsupported_layout",
            "transfer_offers": offer_status,
            "loan_offers": offer_status,
        }
        for reader, layout in manager_layouts.items():
            if layout is None:
                statuses[reader] = "unsupported_layout"
                continue
            try:
                owner = first_human(manager_head, layout, self._info.file_name)
            except CorruptSaveError:
                statuses[reader] = "unknown_manager_count"
            else:
                # Zero managers and a missing selector can give an ordinary empty table.
                statuses[reader] = (
                    "unsupported_manager_count"
                    if owner is not None and owner[0] > 1
                    else "supported"
                )
        return FrozenMapping(statuses)

    def clubs(self) -> Table[Club]:
        """Every club in the save's game database, in club index order.

        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The club table cannot be read completely, no club record is
                accepted, a club uid or club index appears in two records, or a team id is
                listed twice (by one club or by two).

        Warns:
            ReaderCheckWarning: The club records fail an advisory check, or fail a blocking
                check outside strict mode.
        """
        context = self._context
        return context.cached(CLUBS_TABLE_CACHE_KEY, self._read_clubs)

    def players(self) -> Table[Player]:
        """Players with unambiguous IDs in the game database, in record offset order.

        Person fields (name, birth date, nationality, personality, traits and the rest) are filled
        in from each player's person block, or stay None or empty when no block validates.
        The table is read on the first call to `players()`, `contracts()` or `suspensions()`,
        from one decode pass; later calls to any of them return the same tables. On FM27
        retirement manager schema 2, players also carry dates for announced, upcoming
        retirements. A blocking check of the shared pass raises in all three readers.
        A failed FM27 suspension check stops only `suspensions()`.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written, a player's relation
                header or entry list runs past its record window, or a legal name is not
                valid UTF-8.
            ReaderCheckError: No club record is accepted, a club uid or club index appears
                in two records, a team id is listed twice (by one club or by two), no player
                records were found, two player records share a pindex, or the save's in-game
                date is unreadable. With a name map, also anything the competition reader
                raises, since the pass names each ban's competition from that table.

        Warns:
            ReaderCheckWarning: Unreadable or conflicting retirement dates are omitted.
                Player records sharing a uid are omitted. On a full-size save, the
                players, contracts or suspensions decoded may fall outside the checks'
                bounds, as may the competition table with a name map. Blocking checks raise
                ReaderCheckError in strict mode.
        """
        context = self._context
        return context.cached(PLAYERS_TABLE_CACHE_KEY, self._players_table_entry_point)

    def contracts(self) -> Table[Contract]:
        """Every player's contract in the save's game database, in player order.

        Only players whose contract is not None appear. The table is read on the first
        call to `players()`, `contracts()` or `suspensions()`, from one decode pass; later
        calls to any of them return the same tables. When a blocking check of that pass raises,
        all three readers raise, except that a failed FM27
        suspension check stops only `suspensions()`.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written, a player's relation
                header or entry list runs past its record window, or a legal name is not
                valid UTF-8.
            ReaderCheckError: No club record is accepted, a club uid or club index appears
                in two records, a team id is listed twice (by one club or by two), no player
                records were found, two player records share a pindex, or the save's in-game
                date is unreadable. With a name map, also anything the competition reader
                raises, since the pass names each ban's competition from that table.

        Warns:
            ReaderCheckWarning: Player records sharing a uid are omitted. On a full-size save,
                the players, contracts or suspensions decoded may fall outside the checks'
                bounds, as may the competition table with a name map. Blocking checks raise
                ReaderCheckError in strict mode.
        """
        context = self._context
        return context.cached(CONTRACTS_TABLE_CACHE_KEY, self._contracts_table_entry_point)

    def suspensions(self) -> Table[Suspension]:
        """Every unserved suspension in the save's game database, in player order.

        Every unserved ban the save holds is listed, including bans the game no longer
        displays. Each player's
        suspensions keep the order the save stores them in, and each row carries the club the
        player belongs to, which for a player registered with a team another club controls is
        that controlling club. The table is read on the first call to
        `players()`, `contracts()` or `suspensions()`, from one decode pass; later calls to
        any of them return the same tables. A blocking failure can stop the whole pass.
        In strict mode on FM27, a suspension-only failure raises here. `players()` and
        `contracts()` remain available, with every `Player.suspensions` None. FM27 ban coverage has
        not been compared with the game.

        A ban covering one competition carries `competition_id` in the stage id space, which
        joins `stages()`, `competitions()`, `fixtures()`, `league_tables()` and
        `player_match_stats()`; a ban referencing a nation carries `nation_id` instead.
        The Europe form leaves both IDs empty. `competition_name` requires a name map and
        stays None for competitions created during the career, whose IDs are absent from
        external name maps.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written, a player's relation
                header or entry list runs past its record window, or a legal name is not
                valid UTF-8.
            ReaderCheckError: No club record is accepted, a club uid or club index appears
                in two records, a team id is listed twice (by one club or by two), no player
                records were found, two player records share a pindex, or the save's in-game
                date is unreadable. With a name map, also anything the competition reader
                raises, since every competition name a ban carries comes from that table.

        Warns:
            ReaderCheckWarning: Player records sharing a uid are omitted. On a full-size save,
                the players, contracts or suspensions decoded may fall outside the checks'
                bounds, as may the competition table with a name map. Blocking checks raise
                ReaderCheckError in strict mode.
        """
        context = self._context
        return context.cached(SUSPENSIONS_TABLE_CACHE_KEY, self._suspensions_table_entry_point)

    def managed_clubs(self) -> Table[ManagedClub]:
        """The club run by the save's first human manager.

        An empty table means no managed club was found: the save has no human manager, or
        the manager has no current club, for example while between jobs. The link from a
        human manager to a club is proven only on saves with a single human manager; on a
        save with several, only the first is listed. The club comes from the manager's
        current contract and is checked against the save summary, which also stores the
        manager's name. The table is read on the first call; later calls return the same
        table. It does not decode players.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted, a club uid or club index appears in
                two records, a team id is listed twice, the save's in-game date is unreadable,
                the contract and the save summary link the manager to different clubs, or,
                with no current contract, the save summary links the manager to more than
                one club.
        """
        context = self._context
        return context.cached(MANAGED_CLUBS_TABLE_CACHE_KEY, self._read_managed_clubs)

    def board_requests(self) -> Table[BoardRequest]:
        """Pending requests and scheduled board work at the first human manager's club.

        Available on FM27 with a supported manager section. The table is empty when the
        manager has no club or the club has no live board requests.

        Raises:
            UnsupportedGameError: The game or manager section is unsupported.
            ReaderCheckError: The manager, club, or request list cannot be located.
            CorruptSaveError: A required section is damaged.
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
        """
        return self._context.cached("table:board_requests", self._read_board_requests)

    def _has_board_request_layout(self) -> bool:
        info = self._info
        return (
            info.game == "FM27"
            and info.section_schemas.get(MANAGER_MANAGER_SECTION) == BOARD_REQUESTS_SCHEMA
        )

    def _read_board_requests(self) -> Table[BoardRequest]:
        context = self._context
        info = self._info
        schema = info.section_schemas.get(MANAGER_MANAGER_SECTION)
        if not self._has_board_request_layout():
            raise UnsupportedGameError(
                f"board requests have no supported layout for {info.game} build {info.build} "
                f"and manager schema {schema}"
            )
        managed = self.managed_clubs()
        if not managed:
            return Table((), BoardRequest)
        clock = info.game_date
        club_uid = managed[0].club_uid
        index = context.club_index()
        selector = next((i for i, uid in index.uid_by_club_index.items() if uid == club_uid), None)
        teams = index.club_by_uid[club_uid].teams
        senior = next((team.team_id for team in teams if team.slot == 0), None)
        if clock is None or selector is None or senior is None:
            raise layout_mismatch(
                info.file_name, "the board request club cannot be located", MANAGER_MANAGER_SECTION
            )
        team_ids = {team.team_id for team in teams}
        with context.section(MANAGER_MANAGER_SECTION) as data:
            rows = read_board_requests(
                data,
                club_uid,
                selector,
                senior,
                team_ids,
                clock,
                info.file_name,
                time_slot=info.time_slot,
                rejection_news=self._board_rejection_news,
            )
        return Table(rows, BoardRequest)

    def _board_rejection_news(self) -> tuple[int, bytes] | None:
        if (
            self._info.build != FM27_27_1_1_BUILD
            or self._info.section_schemas.get(BOARD_REJECTION_NEWS_SECTION)
            != BOARD_REJECTION_NEWS_SCHEMA
        ):
            return None
        layout = self._fm27_manager_humans_layout()
        if layout is None:
            return None
        try:
            with self._context.section(HUMANS_SECTION) as humans:
                owner = first_human(humans, layout, self._info.file_name)
            if owner is None or owner[0] != 1 or owner[1] is None:
                return None
            with self._context.section(BOARD_REJECTION_NEWS_SECTION) as news:
                return owner[1], news
        except CorruptSaveError:
            return None

    def competition_objectives(self) -> Table[CompetitionObjective]:
        """Saved competition objective definitions for the current managed club.

        Available for FM27 builds 27.1.1+2511875, 27.2.0+2531741, and 27.2.1+2536568 with
        one human manager and a supported manager section. Each row has a competition that
        resolves in the save. Kinds without verified labels keep their raw codes. A competition can have
        several stored rows from different seasons. Club Vision can display additional
        objectives, importance, and assessments.

        Raises:
            UnsupportedGameError: The build, schema, or number of human managers is unsupported.
            ReaderCheckError: The managed club or its objective list cannot be located.
            CorruptSaveError: A required section is damaged.
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
        """
        return self._context.cached(
            "table:competition_objectives", self._read_competition_objectives
        )

    def _competition_objectives_humans_layout(self) -> HumansLayout | None:
        if not self._has_board_request_layout():
            return None
        return self._fm27_manager_humans_layout(additional_builds=(FM27_27_2_1_BUILD,))

    def _read_competition_objectives(self) -> Table[CompetitionObjective]:
        context = self._context
        info = self._info
        schema = info.section_schemas.get(MANAGER_MANAGER_SECTION)
        humans_layout = self._competition_objectives_humans_layout()
        if humans_layout is None:
            raise UnsupportedGameError(
                f"competition objectives have no supported layout for {info.game} "
                f"build {info.build}, manager schema {schema}, "
                f"and humans schema {info.section_schemas.get(HUMANS_SECTION)}"
            )
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, humans_layout, info.file_name)
        if owner is None:
            return Table((), CompetitionObjective)
        if owner[0] != 1:
            raise UnsupportedGameError("competition objectives require one human manager")
        if owner[1] is None:
            return Table((), CompetitionObjective)
        with context.section(GAME_DB_SECTION):
            managed = self.managed_clubs()
            if not managed:
                return Table((), CompetitionObjective)
            club_uid = managed[0].club_uid
            index = context.club_index()
            selector = next(
                (i for i, uid in index.uid_by_club_index.items() if uid == club_uid), None
            )
            teams = index.club_by_uid[club_uid].teams
            senior = next(
                (team.team_id for team in teams if team.slot == 0 and not team.is_affiliate), None
            )
            if selector is None or senior is None:
                raise layout_mismatch(
                    info.file_name,
                    "the competition objective club cannot be located",
                    MANAGER_MANAGER_SECTION,
                )
            self.competitions()
            competitions = context.competition_index()
        with context.section(MANAGER_MANAGER_SECTION) as data:
            rows = read_competition_objectives(
                data, club_uid, selector, senior, competitions, info.file_name
            )
        return Table(rows, CompetitionObjective)

    def player_promises(self) -> Table[PlayerPromise]:
        """Saved promises to players from the first human manager at their current club.

        Available on FM27 with a supported interaction schema. A save with no human
        manager or no managed club returns an empty table. The table gives the dates and
        kind of each stored promise. FM27 27.1.1+2511875 also gives the stored position and
        role for preferred-position-and-role promises, with labels for the supported pairs.

        Raises:
            UnsupportedGameError: The game or interaction schema is unsupported.
            ReaderCheckError: The promise list or manager's club cannot be located.
            CorruptSaveError: A required section is damaged.
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
        """
        return self._context.cached(PLAYER_PROMISES_TABLE_CACHE_KEY, self._read_player_promises)

    def _read_player_promises(self) -> Table[PlayerPromise]:
        context = self._context
        info = self._info
        schema = info.section_schemas.get(INTERACTION_MANAGER_SECTION)
        if info.game != "FM27" or schema != PROMISES_SCHEMA:
            raise UnsupportedGameError(
                f"player promises have no supported layout for {info.game} build {info.build} "
                f"and interaction schema {schema}"
            )
        humans_schema = info.section_schemas.get(HUMANS_SECTION)
        humans_layout = find_layout(HumansLayout, HUMANS_SECTION, humans_schema, info.build).layout
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, humans_layout, info.file_name)
        if owner is None or owner[1] is None:
            return Table((), PlayerPromise)
        with context.section(INTERACTION_MANAGER_SECTION) as interactions:
            promises = read_human_promises(interactions, owner[1], info.file_name, build=info.build)
        if not promises or not (managed_clubs := self.managed_clubs()):
            return Table((), PlayerPromise)
        club_uid = managed_clubs[0].club_uid
        club = context.club_index().club_by_uid[club_uid]
        team_ids = {team.team_id for team in club.teams}
        rows = build_player_promises(promises, club_uid, team_ids, context.player_records())
        return Table(rows, PlayerPromise)

    def agent_contract_discussions(self) -> Table[AgentContractDiscussion]:
        """Saved renewal discussions for the human manager's current club.

        Available for single-manager FM27 saves on builds 27.1.1+2511875 and 27.2.0+2531741 with
        humans schema 24.
        Each record gives the agent's requested terms on the discussion date. The saved list can
        change as the career advances.

        Raises:
            UnsupportedGameError: The build, schema, or number of human managers is unsupported.
            ReaderCheckError: The stored discussion list or terms cannot be read consistently.
        """
        return self._context.cached(
            AGENT_CONTRACT_DISCUSSIONS_TABLE_CACHE_KEY, self._read_agent_contract_discussions
        )

    def _fm27_manager_humans_layout(
        self, *, additional_builds: tuple[str, ...] = ()
    ) -> HumansLayout | None:
        info = self._info
        schema = info.section_schemas.get(HUMANS_SECTION)
        if (
            info.game != "FM27"
            or info.build not in (FM27_27_1_1_BUILD, FM27_27_2_0_BUILD, *additional_builds)
            or schema != AGENT_DISCUSSIONS_SCHEMA
        ):
            return None
        return find_layout(HumansLayout, HUMANS_SECTION, schema, info.build).layout

    def _has_agent_contract_discussion_scope(self) -> bool:
        return self._has_single_managed_scope(self._fm27_manager_humans_layout())

    def _has_single_managed_scope(self, layout: HumansLayout | None) -> bool:
        try:
            if layout is None:
                return False
            with self._context.section(HUMANS_SECTION) as humans:
                owner = first_human(humans, layout, self._info.file_name)
            return (
                owner is not None
                and owner[0] == 1
                and owner[1] is not None
                and bool(self.managed_clubs())
            )
        except FmsaveError:
            # The managed-clubs pass already reports damage to its scope inputs.
            return False

    def _read_agent_contract_discussions(self) -> Table[AgentContractDiscussion]:
        context = self._context
        info = self._info
        layout = self._fm27_manager_humans_layout()
        if layout is None:
            schema = info.section_schemas.get(HUMANS_SECTION)
            raise UnsupportedGameError(
                f"agent contract discussions have no supported layout for {info.game} "
                f"build {info.build} and humans schema {schema}"
            )
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, layout, info.file_name)
            if owner is None:
                return Table((), AgentContractDiscussion)
            if owner[0] != 1:
                raise UnsupportedGameError("agent contract discussions require one human manager")
            if owner[1] is None or not (managed := self.managed_clubs()):
                return Table((), AgentContractDiscussion)
            discussions = read_agent_contract_discussions(
                humans, info.file_name, counted_terms=info.build == FM27_27_2_0_BUILD
            )
        if not discussions:
            return Table((), AgentContractDiscussion)
        rows = build_agent_contract_discussions(
            discussions, managed[0].club_uid, context.club_index(), context.player_records()
        )
        return Table(rows, AgentContractDiscussion)

    def pending_contract_renewals(self) -> Table[PendingContractRenewal]:
        """Submitted renewal offers awaiting a response at the current managed club.

        This reader supports single-manager FM27 saves on builds 27.1.1+2511875 and
        27.2.0+2531741 with humans, contract_man, and edit_session_man schemas 24, 14, and 176.
        Offers cover current club players. The wage, fees, and bonuses use the save's base
        currency.

        Raises:
            UnsupportedGameError: The build, section layouts, or human manager count is unsupported.
            ReaderCheckError: The pending list or the matched offer terms cannot be read consistently.
        """
        return self._context.cached(
            PENDING_CONTRACT_RENEWALS_TABLE_CACHE_KEY, self._read_pending_contract_renewals
        )

    def _pending_renewals_humans_layout(self) -> HumansLayout | None:
        schemas = self._info.section_schemas
        if (
            schemas.get(CONTRACT_RENEWALS_SECTION) != CONTRACT_RENEWALS_SCHEMA
            or schemas.get(EDIT_SESSION_SECTION) != EDIT_SESSION_SCHEMA
        ):
            return None
        return self._fm27_manager_humans_layout()

    def _read_pending_contract_renewals(self) -> Table[PendingContractRenewal]:
        context = self._context
        info = self._info
        layout = self._pending_renewals_humans_layout()
        if layout is None:
            raise UnsupportedGameError(
                f"pending contract renewals have no supported layout for {info.game} build {info.build}"
            )
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, layout, info.file_name)
        if owner is None:
            return Table((), PendingContractRenewal)
        count, manager = owner
        if count != 1:
            raise UnsupportedGameError("pending contract renewals require one human manager")
        if manager is None or not (managed := self.managed_clubs()):
            return Table((), PendingContractRenewal)
        with context.section(CONTRACT_RENEWALS_SECTION) as contracts:
            markers = read_pending_renewal_markers(contracts, info.file_name)
        if not markers:
            return Table((), PendingContractRenewal)
        club_uid = managed[0].club_uid
        with context.section(GAME_DB_SECTION) as game_db:
            clubs = context.club_index()
            matched = resolve_renewal_players(
                markers, game_db, context.player_records(), clubs, club_uid
            )
        del game_db
        if not matched:
            return Table((), PendingContractRenewal)
        team_ids = {team.team_id for team in clubs.club_by_uid[club_uid].teams}
        with context.section(EDIT_SESSION_SECTION) as sessions:
            rows = build_pending_contract_renewals(
                matched,
                sessions,
                club_uid,
                team_ids,
                manager,
                info.file_name,
                has_competition_terms=info.build == FM27_27_2_0_BUILD,
            )
        return Table(rows, PendingContractRenewal)

    def stages(self) -> Table[Stage]:
        """Every stage of every competition, in the order the save's stage table stores them.

        A stage is one part of a competition: a league season is one stage, a cup round is one,
        and each leg of a two-legged tie is its own stage carrying the same round. Stage ids are
        what fixtures, league-table groups and per-match records join through. No save stores a
        competition name, so `competition_name` is None unless the save was opened with a name
        map, and then it is filled in for the competitions that map names. The table is read on
        the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No stage table was found in the tail of the game database, or a
                stage id appears in two rows. With a name map the competition reader runs
                first, so anything it raises is raised here too, since a stage's competition
                name is read out of that table.

        Warns:
            ReaderCheckWarning: On a full-size save, the stage table falls outside the checks'
                bounds, or, with a name map, the competition table does. A save opened with
                strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(STAGES_TABLE_CACHE_KEY, self._read_stages)

    def competitions(self) -> Table[Competition]:
        """Every competition the save's stage table names, in ascending competition id.

        Each row carries the ids of its stages and, for about nine competitions in ten, the
        competition's id in the game's own editor database, which is the same value on every
        save and is what an external name source is keyed on. The save stores no competition
        names, so `name` is None on every row until a name map is supplied.
        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No stage table was found in the tail of the game database, or a
                stage id appears in two rows.

        Warns:
            ReaderCheckWarning: On a full-size save, fewer competitions were found than the
                checks allow. A save opened with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(COMPETITIONS_TABLE_CACHE_KEY, self._read_competitions)

    def nations(self) -> Table[Nation]:
        """Every save-local nation id paired with its game database id.

        Join other tables' nation fields to `Nation.nation_id`, then use `database_id`
        with an external name map. The save stores no nation names. The first call reads
        the table; later calls return the cached table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed after opening.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: A check fails on a strict save.

        Warns:
            ReaderCheckWarning: A full-size save has no unambiguous nation table or its
                database id copies disagree.
        """
        return self._context.cached(NATIONS_TABLE_CACHE_KEY, self._read_nations)

    def fixtures(self) -> Table[Fixture]:
        """Matches recovered from the fixture calendar, in date and kick-off order.

        The save holds several copies of the calendar; only the largest is returned, so the
        block of template matches every save carries is left out. Each row joins to its
        competition through its stage, and to a club through each team id; an id the save does
        not resolve leaves its fields empty rather than being guessed.

        `home_goals` and `away_goals` carry unambiguous decoded scores; coverage varies
        between saves. A played match with empty goals has no unambiguous decoded
        result. This does not establish whether the save retained its score, and does not mean
        the match finished goalless.

        `referee_id` joins to `officials()` on builds with a registered calendar layout.

        `stadium_uid` names the ground each match is played at, which comes from the stadium
        table: this reader therefore needs that table and raises when the game database holds
        none.

        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted, a club uid or club index appears in
                two records, a team id is listed twice, no stage table was found in the tail of
                the game database, a stage id appears in two rows, no stadium table was found,
                or the save's in-game date is unreadable. With a competition name map, the
                competition reader runs first and raises here too, so no row is named from a
                table that could not be read.

        Warns:
            ReaderCheckWarning: On a full-size span, the calendar or the scores joined onto it
                fall outside the checks' bounds. The stadium table's checks run here as well,
                and with a name map the competition table's, since a row carries a ground and a
                name from each. A save opened with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(FIXTURES_TABLE_CACHE_KEY, self._read_fixtures)

    def _read_fixtures(self) -> Table[Fixture]:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        calendar = find_layout(FixtureCalendarLayout, SPAN_REGION, None, save_info.build)
        # One game_db borrow covers all three indexes the joins go through, so a cold call
        # decompresses that section once rather than once per index. The span is streamed after
        # the borrow ends, so the two large regions are never held in memory together.
        with context.section(GAME_DB_SECTION) as game_db:
            club_index = context.club_index()
            # With a name map the competitions are read first, checks and all. Every
            # competition name a fixture row carries comes out of the competition index, so
            # that index must have passed its own checks before a name of its leaves this
            # reader: a build that mis-paired entity ids with database ids would otherwise put
            # another competition's name on every one of a hundred thousand fixture rows and
            # raise nothing at all. Reading the competition table runs those checks inside this
            # same borrow, so game_db is still decompressed once. Without a map every
            # competition_name is None anyway, so nothing is read on its account.
            if context.competition_names:
                self.competitions()
            stage_index = context.stage_index()
            competition_index = context.competition_index()
            # The stadium table is read inside this same borrow, and its own checks run here,
            # so no ground uid reaches a fixture row from a table whose shape did not pass.
            stadium_index = self._checked_stadium_index()
            summaries = locate_match_summary_scores(
                game_db,
                find_match_summary_layout(
                    save_info.section_schemas.get(GAME_DB_SECTION), save_info.build
                ),
            )
        del game_db
        span_records = context.span_records()
        fixtures, fixture_stats, fixture_offsets = build_fixtures_with_offsets(
            span_records,
            stage_index,
            competition_index,
            club_index,
            stadium_index,
            calendar.layout,
            include_referee_ids=calendar.exact,
        )
        fixtures, result_stats = self._scored_fixtures(
            fixtures,
            span_records,
            stage_index,
            find_result_layout(save_info.build),
            summaries=summaries,
            fixture_offsets=fixture_offsets,
        )
        fixture_check = _checks.check_fixtures(
            fixture_stats, result_stats, gate_bounds, span_records.span_bytes
        )
        self._enforce_checks((fixture_check,))
        self._store_reader_checks((fixture_check,))
        return Table(fixtures, Fixture)

    def officials(self) -> Table[Official]:
        """Match officials with readable person records, in referee ID order.

        Join `Fixture.referee_id` to `Official.referee_id` within the same save.
        Coverage varies. A fixture can reference an official absent from this table.

        Raises:
            UnsupportedGameError: No usable match summary or person layout is available.
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed after opening.
            CorruptSaveError: The game database is damaged or was being written.
            ReaderCheckError: The name pools, club index, or in-game date could not be read.
        """
        return self._context.cached(OFFICIALS_TABLE_CACHE_KEY, self._read_officials)

    def _read_officials(self) -> Table[Official]:
        context = self._context
        info = context.info
        schema = info.section_schemas.get(GAME_DB_SECTION)
        summary = find_layout(MatchSummaryLayout, GAME_DB_SECTION, schema, info.build)
        self._note_reader_layout(_checks.OFFICIALS_READER, GAME_DB_SECTION, schema, summary)
        person_layout = find_layout(PersonBlockLayout, GAME_DB_SECTION, schema, info.build).layout

        def person_decoder() -> PersonBlockDecoder:
            clock = info.game_date
            if clock is None:
                raise ReaderCheckError(f"{info.file_name}: the save's in-game date is unreadable")
            return build_person_block_decoder(
                person_layout, context.name_pools(), context.club_index(), clock, info.file_name
            )

        with context.section(GAME_DB_SECTION) as game_db:
            officials = locate_officials(game_db, summary.layout, person_decoder)
        if info.game == "FM27" and not summary.exact and not officials:
            raise layout_mismatch(
                info.file_name, "no match official could be identified", share_detail=True
            )
        return Table(officials, Official)

    def _scored_fixtures(
        self,
        fixtures: tuple[Fixture, ...],
        span_records: SpanRecords,
        stage_index: StageIndex,
        layout: StageResultLayout,
        *,
        summaries: MatchSummaryScores | None = None,
        fixture_offsets: tuple[int, ...] = (),
    ) -> tuple[tuple[Fixture, ...], ResultStats]:
        """Join stage results, owned summaries and physically bound calendar packet scores.

        The records come from the span pass, which collected them on what each one settles by
        itself, and from the sections the layout names, read one at a time. Both routes are
        then judged by the one `result_in_scope` predicate, so neither can accept what the
        other would not.

        The window a record is accepted in is the calendar's own first and last date, taken
        from the calendar this very call built. A calendar holding no dated match at all
        therefore accepts nothing, rather than falling back on some wider rule: with no fixture
        to join, no score could be attributed anyway.

        A section the save does not list is skipped rather than raising, since a save need not
        carry every one of them.

        Summaries use a separate exact date/competition/team key and cannot replace a known
        score or revive a contradiction between stage results. Their counts remain separate
        from the stage locator's checks.
        Calendar packets use the builder's sorted physical offsets, preserve existing and
        partial scores, and cannot revive a stage or summary contradiction.
        """
        context = self._context
        # The stage table is a rejection filter here and nothing else: this join asks only
        # whether a record's stage id is one the table holds, and copies no value out of it, so
        # no score it produces carries anything of that index. That is why this reads the
        # cached index instead of going through `stages()`, which would enforce that reader's
        # _checks. Taking only a membership test is what fails safe: a stage table that had
        # moved would cost scores here and could never invent one, which is the opposite of the
        # defect the rule about handing another reader's data out unchecked exists to stop.
        # A fixture row does carry stage-derived fields, its competition and round among them,
        # but `build_fixtures` puts them there; they do not arrive through this join.
        stage_by_id = stage_index.stage_by_id
        if fixture_offsets and len(fixture_offsets) != len(fixtures):
            raise ValueError("fixture offsets do not match the sorted calendar")
        scores_by_offset: dict[int, tuple[int, int] | None] = {}
        for raw in span_records.fixture_scores:
            score = (
                None
                if raw.home_goals is None or raw.away_goals is None
                else (raw.home_goals, raw.away_goals)
            )
            if raw.span_offset in scores_by_offset and scores_by_offset[raw.span_offset] != score:
                scores_by_offset[raw.span_offset] = None
            else:
                scores_by_offset[raw.span_offset] = score
        packet_scores = {
            position: scores_by_offset[offset]
            for position, offset in enumerate(fixture_offsets)
            if offset in scores_by_offset
        }
        covered_dates = calendar_dates(fixtures)
        if covered_dates is None:
            return apply_results(
                fixtures,
                (),
                candidates=span_records.result_candidates,
                summaries=summaries,
                packet_scores=packet_scores,
            )
        earliest_date, latest_date = covered_dates
        candidates = span_records.result_candidates
        collected = [
            raw_result
            for raw_result in span_records.results
            if result_in_scope(raw_result, stage_by_id, earliest_date, latest_date)
        ]
        listed_sections = self._require_open().sections
        for section_name in layout.regions:
            if section_name not in listed_sections:
                continue
            with context.section(section_name) as section_bytes:
                located = locate_stage_results(
                    section_bytes, layout, stage_by_id, earliest_date, latest_date
                )
            candidates += located.candidates
            collected.extend(located.results)
        return apply_results(
            fixtures,
            collected,
            candidates=candidates,
            summaries=summaries,
            packet_scores=packet_scores,
        )

    def stadiums(self) -> Table[Stadium]:
        """Every ground the save's database holds, in the order the save stores them.

        A row carries the ground's capacities, its pitch, when it was built and rebuilt, and
        the club that **owns** it. Most rows carry no name: the game takes a ground's name from
        its installed database and only a couple of hundred grounds store one in the save.

        `home_club_uids` says which clubs play their home matches there, and it is **not a
        stored link**: no club record points at a ground, so it comes from the fixture
        calendar, as the ground a club used for most of its first-team home matches. A ground
        no club used often enough lists none, and a shared ground lists every club that uses
        it. Owning a ground and playing at it are different things and are separate fields.

        **A ground with no stored owner is the council's.** The game's facilities screen shows
        one such ground as owned by the council, so an empty `owner_club_uid` is what the game
        displays that way rather than an owner fmsave failed to read.

        The table's closing header marks the end of its ground records and is not returned
        as a ground.

        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No stadium table was found, or a stadium uid appears in two
                rows. The club and fixture readers run first and raise here too, since a row
                carries club names and a calendar-derived link. On FM27 a calendar that
                cannot be read leaves `home_club_uids` None instead.

        Warns:
            ReaderCheckWarning: On a full-size save, what the table or the calendar link
                decoded falls outside the checks' bounds. The club and fixture checks run here
                as well. A save opened with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(STADIUMS_TABLE_CACHE_KEY, self._read_stadiums)

    def _read_stadiums(self) -> Table[Stadium]:
        context = self._context
        gate_bounds = self._gate_bounds()
        # The calendar and the clubs are read first and in full, checks and all: a stadium row
        # carries its owner's club name and a home-ground link built out of fixture rows, so
        # neither may reach it from a table whose own checks did not pass.
        fixtures = (
            self._fm27_home_ground_calendar() if self._info.game == "FM27" else self.fixtures()
        )
        self.clubs()
        # No game_db borrow here on purpose. The calendar above reads the club and stadium
        # indexes inside its own borrow, so both are cached by now and a borrow would only
        # decompress that section a second time for two lookups already in hand.
        club_index = context.club_index()
        stadium_index = self._checked_stadium_index()
        stadiums, stadium_stats = build_stadiums(
            stadium_index,
            club_index,
            None if fixtures is None else tuple(fixtures),
            self._stadium_layout(),
        )
        stadium_check = _checks.check_stadiums(
            stadium_stats, gate_bounds, stadium_index.game_db_bytes
        )
        self._enforce_checks((stadium_check,))
        self._store_reader_checks((stadium_check,))
        return Table(stadiums, Stadium)

    def _fm27_home_ground_calendar(self) -> Table[Fixture] | None:
        """The FM27 calendar for home-ground links, or None when it cannot be read.

        The stadium table does not depend on the calendar, so a calendar that fails its checks
        or is unsupported leaves `home_club_uids` None, unknown, rather than failing the stadium
        rows too. A damaged save still raises.

        Raises:
            CorruptSaveError: The save is damaged or was being written.
        """
        try:
            return self.fixtures()
        except (ReaderCheckError, UnsupportedGameError):
            return None

    def _stadium_layout(self) -> StadiumTableLayout:
        save_info = self._context.info
        return find_stadium_layout(
            save_info.section_schemas.get(GAME_DB_SECTION), save_info.build
        ).layout

    def _checked_stadium_index(self) -> StadiumIndex:
        """The shared stadium index, once the table's own checks have passed.

        Both readers that use the index take it through here, so no ground uid leaves fmsave
        from a table whose shape was never judged. Only the table's own checks run: the
        home-ground share needs the calendar, which is read after this index and judged by the
        stadium reader instead.
        """
        context = self._context
        schema = self._info.section_schemas.get(GAME_DB_SECTION)
        match = find_stadium_layout(schema, self._info.build)
        if match.same_minor_hotfix:
            for reader in (
                _checks.STADIUMS_READER,
                _checks.FIXTURES_READER,
                _checks.LEAGUE_TABLES_READER,
                _checks.COMPETITION_RULES_READER,
            ):
                self._note_reader_layout(reader, GAME_DB_SECTION, schema, match)
        stadium_index = context.stadium_index()
        table_stats = stadium_table_stats(stadium_index, context.club_index(), match.layout)
        self._enforce(
            _checks.STADIUMS_READER,
            _checks.evaluate_stadium_table(
                table_stats, self._gate_bounds(), stadium_index.game_db_bytes
            ),
        )
        return stadium_index

    def transfer_windows(self) -> Table[TransferWindow]:
        """Every transfer window the save's rules database holds, in stored order.

        A window says when a transfer window opens and closes in a season. It is database
        content rather than career state: every save made from one installed database holds
        the same windows, whatever has happened in the career. The dates are season-relative,
        so each carries an offset from the season's start year rather than a calendar date,
        and a window has no name of its own. The table is read on the first call; later calls
        return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.

        Warns:
            ReaderCheckWarning: On a full-size save, fewer windows were decoded than the checks
                allow, or the windows that were found did not decode their dates. A save opened
                with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(TRANSFER_WINDOWS_TABLE_CACHE_KEY, self._read_transfer_windows)

    def transfer_offers(self) -> Table[TransferOffer]:
        """Active FM27 player transfer bids involving the managed club.

        The table covers permanent club-to-club bids awaiting a response or in the contract
        phase. A career with no matching offers returns an empty table. Fees use the save's
        currency.

        Raises:
            UnsupportedGameError: The save has no supported transfer section.
            ReaderCheckError: The transfer list framing or its references disagree.

        Warns:
            ReaderCheckWarning: A managed offer names a person the reader could not identify.
        """
        return self._context.cached(TRANSFER_OFFERS_TABLE_CACHE_KEY, self._read_transfer_offers)

    def loan_offers(self) -> Table[LoanOffer]:
        """Submitted FM27 player loan bids involving the primary human manager's club.

        The table gives the player, the borrowing and lending teams, and the status for bids
        awaiting a response. With `transfer_man` schema 36, it includes the playing and unused
        monthly fees in the save's base currency. FM27 builds 27.1.1+2511875, 27.2.0+2531741,
        and 27.2.1+2536568 with schema 36 also return the playing and unused wage percentages.
        The table shares a decode with `transfer_offers()`.
        A career with no matching bids returns an empty table.

        Raises:
            UnsupportedGameError: The save has no supported transfer section.
            ReaderCheckError: The transfer list framing or its references disagree.

        Warns:
            ReaderCheckWarning: A managed bid names a person the reader could not identify.
        """
        return self._context.cached(LOAN_OFFERS_TABLE_CACHE_KEY, self._read_loan_offers)

    def _read_transfer_offers(self) -> Table[TransferOffer]:
        if not self._transfer_bids().transfers:
            return Table((), TransferOffer)
        tables = self._transfer_offer_tables()
        self._enforce_checks(tables.transfer_checks)
        self._store_reader_checks(tables.transfer_checks)
        return tables.transfers

    def _read_loan_offers(self) -> Table[LoanOffer]:
        if not self._transfer_bids().loans:
            return Table((), LoanOffer)
        tables = self._transfer_offer_tables()
        self._enforce_checks(tables.loan_checks)
        self._store_reader_checks(tables.loan_checks)
        return tables.loans

    def _transfer_offer_tables(self) -> _TransferOfferTables:
        return self._context.cached(TRANSFER_OFFER_TABLES_CACHE_KEY, self._decode_transfer_offers)

    def _transfer_bids(self) -> ActiveTransferBids:
        return self._context.cached(TRANSFER_BIDS_CACHE_KEY, self._read_transfer_bids)

    def _transfer_offer_schema(self) -> int | None:
        info = self._info
        schema = info.section_schemas.get(TRANSFER_SECTION)
        return schema if info.game == "FM27" and schema in TRANSFER_SCHEMAS else None

    def _read_transfer_bids(self) -> ActiveTransferBids:
        info = self.info
        schema = self._transfer_offer_schema()
        if schema is None:
            raise UnsupportedGameError("this save has no supported FM27 transfer offers section")
        with self._context.section(TRANSFER_SECTION) as data:
            return read_active_transfer_bids(
                data,
                info.file_name,
                read_loan_wage_percentages=has_verified_loan_offer_layout(info.build, schema),
            )

    def _decode_transfer_offers(self) -> _TransferOfferTables:
        bids, loans = self._transfer_bids()
        context = self._context
        info = self.info
        with context.section(GAME_DB_SECTION) as game_db:
            managed_uids = frozenset(row.club_uid for row in self.managed_clubs())
            if not managed_uids:
                return _TransferOfferTables(Table((), TransferOffer), Table((), LoanOffer))
            records = context.player_records()
            transfers, loan_offers = build_managed_transfer_offers(
                bids, loans, context.club_index(), managed_uids, records, self.players()
            )
            unjoined = set(transfers.unjoined_selectors).union(loan_offers.unjoined_selectors)
            staff_selectors: set[int] = set()
            if unjoined:
                staff_layout = find_layout(
                    StaffLayout,
                    GAME_DB_SECTION,
                    info.section_schemas.get(GAME_DB_SECTION),
                    info.build,
                ).layout
                staff_selectors = set(
                    resolve_staff_uids(
                        game_db,
                        {selector for selector in unjoined if 0 < selector < MISSING_REFERENCE},
                        records,
                        staff_layout,
                    )
                )
        return _TransferOfferTables(
            Table(transfers.rows, TransferOffer),
            Table(loan_offers.rows, LoanOffer),
            (
                _offer_people_check(
                    _checks.TRANSFER_OFFERS_READER,
                    "transfer_offer_people_unresolved",
                    len(transfers.rows),
                    transfers.unjoined_selectors,
                    staff_selectors,
                ),
            ),
            (
                _offer_people_check(
                    _checks.LOAN_OFFERS_READER,
                    "loan_offer_people_unresolved",
                    len(loan_offers.rows),
                    loan_offers.unjoined_selectors,
                    staff_selectors,
                ),
            ),
        )

    def injury_types(self) -> Table[InjuryType]:
        """Every injury the game can hand out that the save names, in stored order.

        The names are the game's own text, as the save stores it, in the language the save was
        written in. They are in no section of the save: each per-match file it holds carries
        one copy of the table, so **a save with no per-match file has no names at all** and
        this table is then empty. On the saves measured, a new career and a pre-season save
        held none, and one appeared after the first competitive match. Some injury codes have no entry in the table, so a code an
        injury carries need not be named here. This table holds only what the save itself
        stores: fmsave ships no injury names of its own, so a code the save leaves out has no
        name here or anywhere else.

        Only as many per-match files are read as it takes to find the table, whatever a save
        lists, and no game database is read at all. The table is read on the first call; later
        calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: A per-match file is damaged or was being written.

        Warns:
            ReaderCheckWarning: On a full-size save listing at least one per-match file, fewer
                records of the table were read than the checks allow. A save opened with
                strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(INJURY_TYPES_TABLE_CACHE_KEY, self._read_injury_types)

    def _read_injury_types(self) -> Table[InjuryType]:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        layout = find_injury_type_layout(save_info.build)
        # The full-size test runs on the size the directory declares for the game database, so
        # this reader decompresses nothing but the one per-match entry it reads.
        declared_game_db_bytes = next(
            (
                section.decompressed_size
                for section in save_info.sections
                if section.name == GAME_DB_SECTION
            ),
            0,
        )
        injury_types, injury_type_stats = read_injury_types(
            context.match_file_entries(), context.read_match_file, layout
        )
        injury_type_check = _checks.check_injury_types(
            injury_type_stats, gate_bounds, declared_game_db_bytes
        )
        self._enforce_checks((injury_type_check,))
        self._store_reader_checks((injury_type_check,))
        return Table(injury_types, InjuryType)

    def injuries(self) -> Table[InjuryRecord]:
        """Every injury the save still remembers, in stored order, of both kinds.

        A `HISTORY` row is an injury the save remembers happening: when it happened, the team
        the person was at, whether it happened in training or in a match, and how bad it was,
        both of those in the game's own words. **The save keeps only about the last two years
        of them**: the oldest row on every save measured is 742 days before the in-game date,
        and rows older than that are gone rather than kept, so this is a rolling window and not
        a whole career.

        **These are not the rows the game's Injury History tab lists.** That tab reads the
        full-career store, which fmsave does not ship because nothing in it says which person a
        history belongs to: it shows injuries from years outside this window, so what is here
        is the recent part of the career that tab shows whole.

        A `TYPED` row carries the injury type of a recent or current episode, and **its date is
        the day the player is expected back** rather than the day he was hurt, which is why so
        many of these dates sit ahead of the in-game date: adding each displayed injury's date
        to the time it kept the player out lands on the date stored here, checked on eleven
        players. A date behind the in-game date is a return the game has already reached, and
        how far behind those go depends on the save, so nothing here treats a week as a rule.
        A typed row is **not a list of injuries the player has recovered from**: what it names
        is the type, which no `HISTORY` row carries. About one type code in fifteen has no entry
        in `Save.injury_types`, and `type_name` is empty for those: fmsave ships no injury
        names of its own.

        A row whose person the save no longer keeps as a player leaves `player_uid` and
        `player_name` empty, which is about one `HISTORY` row in twenty. A `HISTORY` row whose
        team no club lists, or which names no team at all, leaves `team_id` and the three club
        fields empty rather than guessing; that is about one row in five hundred. Two views
        this table has no field for::

            history = career_save.injuries()
            own = history.where(player_uid=player_uid)
            typed_date = next(row.date for row in own if row.kind == "typed")
            # The latest history row on or before a typed row's date, for the same player.
            before = [
                row.date
                for row in own
                if row.kind == "history" and row.date is not None and row.date <= typed_date
            ]
            days_between = (typed_date - max(before)).days if before else None

        `days_between` is the gap between two dates and never how long the player was out for,
        which no row of this table holds. Filtering by a player's club today is
        `where(player_uid=...)` against `Save.players`, since `club_uid` here is the club at
        the time.

        This reader joins through the player records, so **a cold call pays the player pass**
        over the game database; a warm one decompresses only this section. The table is read on
        the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The save's in-game date is unreadable, so an injury date cannot
                be judged against it; a count in the section runs past the end of it, the
                section's tail is not where it belongs, or bytes follow it; or no club or
                player record is accepted.

        Warns:
            ReaderCheckWarning: On a full-size section, the rows fall outside the checks'
                bounds. Every index whose data this reader hands out is read through the reader
                that enforces that index's own checks, so those checks are reported here as
                well. A save opened with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(INJURIES_TABLE_CACHE_KEY, self._read_injuries)

    def _read_injuries(self) -> Table[InjuryRecord]:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{save_info.file_name}: the save's in-game date is unreadable, so an injury's "
                "date cannot be judged against it"
            )
        gate_bounds = self._gate_bounds()
        layout = find_injury_manager_layout(
            save_info.section_schemas.get(INJURY_MANAGER_SECTION), save_info.build
        )
        # The names this reader hands out come from three tables, so each is read through the
        # reader that enforces its own checks rather than through a raw index: a player name,
        # a club name and an injury-type name all leave fmsave here, and none of them may come
        # from a table whose shape was never judged.
        injury_types = self.injury_types()
        with context.section(INJURY_MANAGER_SECTION) as injury_manager:
            walk = walk_injury_manager(injury_manager, layout, save_info.file_name)
            # One game_db borrow covers both indexes the joins go through, so a cold call
            # decompresses that section once rather than once per index.
            with context.section(GAME_DB_SECTION):
                players = self.players()
                self.clubs()
                player_records = context.player_records()
                club_index = context.club_index()
            injuries, injury_stats = build_injury_records(
                injury_manager,
                walk,
                player_records,
                players,
                club_index,
                injury_types,
                clock,
                layout,
            )
        injury_check = _checks.check_injuries(injury_stats, gate_bounds)
        self._enforce_checks((injury_check,))
        self._store_reader_checks((injury_check,))
        return Table(injuries, InjuryRecord)

    def affiliates(self) -> Table[AffiliateGroup]:
        """Every group of clubs the save stores together, in stored order.

        **What groups a set of clubs is not established.** These groups live in a section of
        their own and carry nothing that says what the grouping means, so every club field is
        `unconfirmed`.

        **They are not the affiliates a club's Affiliated Clubs screen lists.** The club whose
        screen listed 26 affiliates belongs to no group here, and the one group naming a club
        that screen also names pairs it with its own academy rather than with the viewing club.
        A multi-club ownership group is recognisable in the largest group of every save
        measured, which would suit an ownership reading, but no screen has said so. So a club's
        own affiliates, and the kind of each affiliation, are in no field fmsave reads.

        This is **not** the parent link `Club.parent_club_uid` carries, which comes from the
        team lists inside the club records; the two relations share no pair at all, although
        the parent link is what a club's B and C sides on that screen come through. A member
        whose stored club index no club record claims leaves that entry's uid and name empty
        rather than being guessed, which is about one member in sixty.

        The other members of the groups a club belongs to, without the club itself::

            groups = career_save.affiliates()
            own_groups = groups.filter(lambda group: club_uid in group.club_uids)
            others = tuple(
                member_uid
                for group in own_groups
                for member_uid in group.club_uids
                if member_uid is not None and member_uid != club_uid
            )

        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The group section is too short to hold its header, its search
                list does not fit or has an unsupported record, a group's member count is
                outside what a group may hold, a group runs past the end of the section,
                the groups do not end on the section's last byte, no club record is accepted,
                or a club uid, club index, or team id is duplicated.

        Warns:
            ReaderCheckWarning: On a full-size save whose groups hold a member, fewer members
                resolve to a club than the checks allow, or the club table falls outside its
                own bounds. A save opened with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(AFFILIATES_TABLE_CACHE_KEY, self._read_affiliates)

    def _read_affiliates(self) -> Table[AffiliateGroup]:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        layout = find_affiliate_layout(
            save_info.section_schemas.get(FEEDER_SECTION), save_info.build
        )
        with context.section(FEEDER_SECTION) as feeder:
            stored_groups = walk_affiliate_groups(feeder, layout, save_info.file_name)
        # The club index hands its names and uids straight out on every row, so it is read
        # through the reader that enforces the club checks rather than through the raw index.
        # It is the one index this reader needs, and it carries the section length the checks
        # want, so nothing here borrows game_db: the index's own borrow is the only one, and a
        # warm call decompresses nothing at all.
        self.clubs()
        club_index = context.club_index()
        groups, affiliate_stats = build_affiliate_groups(stored_groups, club_index)
        affiliate_check = _checks.check_affiliates(
            affiliate_stats, gate_bounds, club_index.game_db_bytes
        )
        self._enforce_checks((affiliate_check,))
        self._store_reader_checks((affiliate_check,))
        return Table(groups, AffiliateGroup)

    def job_vacancies(self) -> Table[JobVacancy]:
        """Every open job the save's job-centre feed holds, in stored order.

        **The feed keeps old rows.** The earliest advertised date on the saves measured is
        about ten years before the in-game date, and nothing in a row says whether the job has
        since been filled, so this is what the save still remembers rather than what the game
        would list today.

        A vacancy is stored against a team, so `team_id` is the save's own key and the club
        fields come from the club that fields that team; a team no club lists leaves them
        empty, and a record naming no team at all leaves `team_id` empty too.
        `league_position` is the team's current position in the competition the row
        names, which is empty on about a quarter of rows because the save stores none. The job
        title, the second date and two further numbers have no confirmed meaning and ship in
        `unknown` rather than under names they have not earned.

        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The feed section is too short to hold its header, or its size is
                not its header and its record size times the count it claims; the save's
                in-game date is unreadable, so an advertised date cannot be judged against it;
                no club record is accepted; a club uid or club index appears in two records; a
                team id is listed twice; or no stage table was found in the tail of the game
                database. With a competition name map the competition reader runs first and
                raises here too, so no row is named from a table that could not be read.

        Warns:
            ReaderCheckWarning: On a feed of at least twenty records, the records fall outside
                the checks' bounds. The club and stage tables' checks run here as well, and
                with a name map the competition table's. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(JOB_VACANCIES_TABLE_CACHE_KEY, self._read_job_vacancies)

    def _read_job_vacancies(self) -> Table[JobVacancy]:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        gate_bounds = self._gate_bounds()
        layout = find_job_centre_layout(
            save_info.section_schemas.get(JOB_CENTRE_SECTION), save_info.build
        )
        # One game_db borrow covers both indexes the joins go through, so a cold call
        # decompresses that section once rather than once per index. The feed section is a few
        # kilobytes, so holding it across that borrow costs nothing.
        with context.section(JOB_CENTRE_SECTION) as job_centre:
            with context.section(GAME_DB_SECTION):
                # The club index hands out a club name and a team slot on every row, so it is
                # read through the reader that enforces its own _checks. With a name map the
                # competitions are read the same way and for the same reason, since every
                # competition name a row carries comes out of that index; without one every
                # competition_name is None anyway, so the id-pair pass is never paid for.
                self.clubs()
                if context.competition_names:
                    self.competitions()
                club_index = context.club_index()
                competition_index = context.competition_index()
            vacancies, vacancy_stats = read_job_vacancies(
                job_centre,
                club_index,
                competition_index,
                clock,
                layout,
                save_info.file_name,
            )
        if clock is None:
            warnings.warn(
                f"{save_info.file_name}: the vacancy clock-dependent date check is unavailable; "
                "the save's in-game date is unreadable",
                ReaderCheckWarning,
                stacklevel=2,
                skip_file_prefixes=(os.path.dirname(__file__),),
            )
        vacancy_check = _checks.check_job_vacancies(vacancy_stats, gate_bounds)
        self._enforce_checks((vacancy_check,))
        self._store_reader_checks((vacancy_check,))
        return Table(vacancies, JobVacancy)

    def league_tables(self) -> Table[LeagueTable]:
        """Every live league table the save holds, in the order the save stores them.

        One table is one run of blocks the save stores together, told from the next by the
        index each block keeps of its own place in its table. The save stores each block
        several times over, the copies agreeing in every field fmsave decodes and differing
        only in undecoded head bytes, so repeated content is dropped before the tables are
        built; keeping it would break the tables apart. The save also keeps older states of a
        row, which break off into tables of one club; such a table is dropped where a row kept
        elsewhere holds every match it holds and more. Nothing in a table names its
        competition, so it is voted for from the fixture calendar and is empty on the few
        tables the vote cannot settle, which are still returned; one competition names
        several tables, since a cup's group stage holds a table per group. Rows are in the
        order the save stores, which is the table's own standings order, so `position` is the
        league position. Each match slot says whether it was played at home or away, from the
        parity the save alternates venue by; the same calendar checks that parity on every
        table whose results account for one season of it. The table is read on the first call;
        later calls return the same table.

        **A table is read only once its clubs have played in it.** Before a division's first
        match there is no table for it here, although the game shows one with every club on
        zero; `fixtures()` lists its clubs and matches. Rules blocks take their competition from
        these tables, so `competition_rules()` links fewer blocks before the season starts.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted; a club uid or club index appears in
                two records; a team id is listed twice; no stage table was found in the tail of
                the game database; a stage id appears in two rows; or the save's in-game date
                is unreadable.

        Warns:
            ReaderCheckWarning: On a full-size span, the blocks fall outside the checks'
                bounds. Every index whose data this reader hands out is read through the
                accessor that enforces that index's own checks, so the checks of the fixture
                calendar the vote runs on, and of the club, stage and competition tables this
                reader joins through, are reported here as well. A save opened with strict=True
                raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(LEAGUE_TABLES_TABLE_CACHE_KEY, self._read_league_tables)

    def _read_league_tables(self) -> Table[LeagueTable]:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        layout = find_layout(LeagueTableLayout, SPAN_REGION, None, save_info.build).layout
        # The vote runs on the calendar this reader asks the fixtures reader for, not on the
        # span's raw fixture records, so every row it counts comes from a table whose own
        # checks have passed: a calendar that had shattered into fragments, or swallowed the
        # block of template matches no save plays, would otherwise vote a competition onto
        # hundreds of tables and raise nothing at all.
        fixtures_table = self.fixtures()
        # Every index this reader borrows is taken through the accessor that enforces that
        # index's own checks, never through the raw context index, because this reader hands
        # the borrowed data straight out: club names and team slots on every row, competition
        # ids on every table, and the stage joins the calendar vote runs on. Forcing the club,
        # competition or stage bounds to something unmeetable must be reported on this call, not
        # leave it returning thousands of club names from an index whose checks never ran. On a
        # strict save that stops the call; on any other it warns here too. The calendar
        # above already built and cached all three indexes inside one game_db borrow, so these
        # are cache reads plus their checks, and this reader decompresses nothing of its own.
        self.clubs()
        self.stages()
        self.competitions()
        club_index = context.club_index()
        competition_index = context.competition_index()
        span_records = context.span_records()
        league_tables, table_stats = build_league_tables(
            span_records, fixtures_table, competition_index, club_index, layout
        )
        table_check = _checks.check_league_tables(table_stats, gate_bounds, span_records.span_bytes)
        self._enforce_checks((table_check,))
        self._store_reader_checks((table_check,))
        return Table(league_tables, LeagueTable)

    def competition_rules(self) -> Table[CompetitionRules]:
        """Every competition-rules block the save holds, in the order the save stores them.

        A block carries a competition's promotion, play-off and relegation places, its
        tie-break codes, its prize money by finishing position and its round calendar.

        **A row's competition comes from where the save keeps the block, not from a field it
        stores.** The span alternates rules blocks and league-table blocks, and the table
        stored right after a block is the one that block's rules govern. `competition_id` and
        `competition_name` are that table's, and are empty where the run of blocks after the
        preamble is not exactly one table `league_tables()` returned with a competition of its
        own, which on the saves measured is 32% to 45% of rows. It is a position in the file
        rather than a stored link, and the competition it hands over is itself a vote on the
        fixture calendar, so both fields are as strong as `LeagueTable.competition_id` and no
        stronger. A block's club count and its points deduction for administration are not read
        at all, because no fixed position in the block carries either; the linked table's own
        `club_count` is where a club count comes from.

        The squad and financial rules the save's rules database holds are not read: nothing
        readable ties one of those groups to a competition, and their content is database
        content, identical on every save of one installed database. So `kind` is PREAMBLE on
        every row. Transfer windows are their own table, `transfer_windows()`.

        **A cold call builds the league tables and the fixture calendar**, since that is where
        the competition comes from. A caller who has already read either pays nothing extra;
        one who has read neither pays for both here. The table is read on the first call; later
        calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted; a club uid or club index appears in
                two records; a team id is listed twice; no stage table was found in the tail of
                the game database; a stage id appears in two rows; no stadium table was found;
                or the save's in-game date is unreadable, so the span pass cannot run.

        Warns:
            ReaderCheckWarning: On a full-size span, the blocks or the link fall outside the
                checks' bounds. The checks of the league tables this reader links to, of the
                fixture calendar their vote runs on, and of the club, stage and competition
                tables those readers join through, are reported here as well. A save opened
                with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(COMPETITION_RULES_TABLE_CACHE_KEY, self._read_competition_rules)

    def _read_competition_rules(self) -> Table[CompetitionRules]:
        context = self._context
        gate_bounds = self._gate_bounds()
        # The link reads the tables this reader asks the league-table reader for, not the
        # span's raw table blocks, so every set of clubs it matches comes from a table whose
        # own checks have passed: a table decode that had shattered, or run two tables
        # together, would otherwise hand over sets that match nothing and leave every row
        # unlinked without raising at all. That call builds the calendar too, which is where
        # the round dates the link is checked by come from, and it takes the club, stage and
        # competition indexes through their own checked readers.
        league_tables = self.league_tables()
        fixtures_table = self.fixtures()
        competition_index = context.competition_index()
        span_records = context.span_records()
        rules, rules_stats = build_competition_rules(
            span_records, league_tables, fixtures_table, competition_index
        )
        rules_check = _checks.check_competition_rules(
            rules_stats, gate_bounds, span_records.span_bytes
        )
        self._enforce_checks((rules_check,))
        self._store_reader_checks((rules_check,))
        return Table(rules, CompetitionRules)

    def player_match_stats(self) -> Table[PlayerMatchStats]:
        """Every match one of the save's players played that it still holds a record of.

        Rows come in player order and, inside each player, in the order the save stores his
        matches. **This is never a whole season and never a career**: the save keeps about
        twenty matches per player per spell at a team, **counted across all competitions at once
        rather than per competition**, and drops the oldest as new ones arrive. A player who has
        played more than that in his current spell has only his latest matches here, so **a
        per-competition total summed from these rows is short without saying so**. Nothing in a
        row marks it as truncated. On FM26, rows also cover club friendlies, internationals and
        matches for a club's other teams, so filter on `competition_id` before adding rows up.

        Each row carries the competition id the record itself stores, which is in the stage id
        space, and joins to a club through the opponent's team id; a team id no club lists
        leaves the opponent fields empty rather than guessing them. A row with `has_stats`
        false carries its date, competition and opponent, and every field the statistics would
        fill is empty; on the saves measured it is a match of his team's he did not play in.

        On a full-size save, an empty table passes this reader's checks only when every
        accepted player has an independently located null or explicitly empty stored history.
        An unsupported or malformed predecessor remains unresolved; it is not treated as an
        empty history.

        This reader decodes the players to fill `player_name`, so a cold call pays for the
        player pass; a caller who has already called `players()` pays nothing extra for it. The
        table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted; a club uid or club index appears in
                two records; a team id is listed twice; no player records were found; two
                player records share a uid; no stage table was found in the tail of the game
                database; or the save's in-game date is unreadable, so the years a match may be
                dated in cannot be worked out.
            UnsupportedGameError: On FM27, a player's history declaration is unknown, or the
                histories declared nonempty are not exactly the lists decoded.

        Warns:
            ReaderCheckWarning: On a full-size save, the records decoded fall outside the
                checks' bounds. The checks of the club and player readers this one joins
                through are reported here as well. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(PLAYER_MATCH_STATS_TABLE_CACHE_KEY, self._read_player_match_stats)

    def _read_player_match_stats(self) -> Table[PlayerMatchStats]:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{save_info.file_name}: the save's in-game date is unreadable, so the years a "
                "match record may be dated in cannot be worked out"
            )
        gate_bounds = self._gate_bounds()
        layout = find_match_record_layout(
            save_info.section_schemas.get(GAME_DB_SECTION), save_info.build
        )
        # One game_db borrow covers the record search and every index the joins go through, so a
        # cold call decompresses that section once rather than once per index.
        with context.section(GAME_DB_SECTION) as game_db:
            # These two hand their data straight out: the player uid and name on every row, and
            # the opponent club's names and team slot. Each is therefore read through the reader
            # that enforces its own checks, never through the raw index behind it, so forcing
            # the player or club bounds to something unmeetable stops this call instead of
            # leaving it handing out names from an index whose checks never ran. Both run inside
            # this borrow, so they still share the one decompression.
            players = self.players()
            self.clubs()
            club_index = context.club_index()
            player_records = context.player_records()
            # The stage index is read straight from the cache, without the stage reader's
            # checks, because nothing of it reaches a caller: a record carries its own
            # competition id, and this index is used only to count how many of those ids the
            # stage table names, which is what one of this reader's own checks judges.
            stage_index = context.stage_index()
            records_by_position = locate_match_records(game_db, player_records, layout, clock)
            game_db_length = len(game_db)
        match_rows, match_stats = build_player_match_stats(
            records_by_position, player_records, players, club_index, stage_index, layout
        )
        match_check = _checks.check_player_match_stats(match_stats, gate_bounds, game_db_length)
        self._enforce_checks((match_check,))
        self._store_reader_checks((match_check,))
        return Table(match_rows, PlayerMatchStats)

    def team_match_stats(self) -> Table[TeamMatchStats]:
        """Each team's statistics in every match whose report the save keeps, two rows a match.

        These are the figures of the game's match stats screen: shots, expected goals,
        possession, passes, crosses, tackles, aerials, fouls, cards, corners and distance.
        The game keeps reports for some matches only, mostly recent ones, so a played fixture
        can have no rows. Join to `fixtures()` on `competition_id`, `home_team_id`,
        `away_team_id` and `date`; see `TeamMatchStats`.

        Reads FM26 and FM27 match report stores with a registered or borrowed layout. A report whose
        squads do not frame, or whose match key another report shares, gives no rows and is
        counted in the checks. A detailed report with two marked squads followed only by
        short, unmarked walks produces a warning. The default reader returns those squads'
        totals and strict mode skips the report.

        Raises:
            UnsupportedGameError: The save's game or build has no registered report layout.
            ReaderCheckError: The report index does not walk, or a check failed on a save
                opened with strict=True.
            SaveChangedError: The file changed on disk before the table was read.
            SaveClosedError: The save is closed.
        """
        return self._context.cached(TEAM_MATCH_STATS_TABLE_CACHE_KEY, self._read_team_match_stats)

    def _read_team_match_stats(self) -> Table[TeamMatchStats]:
        context = self._context
        info = context.info
        schema = info.section_schemas.get(MATCH_REPORTS_SECTION)
        if schema is None:
            raise UnsupportedGameError("this save has no team match stats section")
        match = find_layout(MatchReportLayout, MATCH_REPORTS_SECTION, schema, info.build)
        self._note_reader_layout(
            _checks.TEAM_MATCH_STATS_READER, MATCH_REPORTS_SECTION, schema, match
        )
        with context.section(MATCH_REPORTS_SECTION) as section:
            rows, stats = read_team_match_stats(
                section,
                match.layout,
                info.file_name,
                check_borrowed=not match.exact or not info.known_build,
                strict=self._strict,
            )
        check = _checks.check_team_match_stats(stats, self._gate_bounds())
        self._enforce_checks((check,))
        self._store_reader_checks((check,))
        return Table(rows, TeamMatchStats)

    def player_season_stats(self) -> Table[PlayerSeasonStats]:
        """Every player's stats for the current season, as the squad and player screens show them.

        One row per competition type (`SeasonStatsKind`) and team. `OVERALL` is the season
        total. A player also has rows for any other team they played for this season, such as a
        B team or a club they left. Rows carry the game's per-90 and percentage figures too; see
        `PlayerSeasonStats`.

        This reader decodes the players to fill `player_name`, so a first call also pays for
        `players()`. The table is read on the first call; later calls return the same table. A
        full save gives about 400,000 rows, which takes a few seconds and a few hundred
        megabytes.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The season statistics are missing or not laid out as expected,
                or the club or player reader this one joins through fails.

        Warns:
            ReaderCheckWarning: On a full-size save, the records decoded fall outside the
                checks' bounds. The checks of the club and player readers this one joins
                through are reported here as well. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(PLAYER_SEASON_STATS_TABLE_CACHE_KEY, self._read_player_season_stats)

    def _read_player_season_stats(self) -> Table[PlayerSeasonStats]:
        context = self._context
        gate_bounds = self._gate_bounds()
        layout = find_season_stats_layout(context.info.build)
        body, walk = read_season_stats_section(self._container_index, layout)
        players, club_index = self._season_players_and_clubs()
        player_records = context.player_records()
        pindexes = player_records.pindexes
        position_by_uid = player_records.position_by_uid
        players_by_pindex = {
            pindexes[position_by_uid[player.uid]]: SeasonPlayer(
                uid=player.uid,
                name=player.name,
                team_id=player.team_id,
                goalkeeper=GOALKEEPER_POSITION in player.natural_positions,
            )
            for player in players
        }
        rows, stats = build_season_stats(
            walk, body, players_by_pindex, club_index.team_to_club, club_index.club_by_uid, layout
        )
        season_check = _checks.check_season_stats(stats, gate_bounds, club_index.game_db_bytes)
        self._enforce_checks((season_check,))
        self._store_reader_checks((season_check,))
        return Table(rows, PlayerSeasonStats)

    def player_season_history(self) -> Table[PlayerSeasonHistory]:
        """Archived player statistics, including completed seasons retained by the save.

        Rows carry the same statistics and computed rates as `PlayerSeasonStats`, together
        with an unconfirmed candidate season year and competition reference. Stored order
        need not be chronological. Detailed counts may be sparse for imported history;
        zeros are returned as stored. Goalkeeper fields use current natural positions.
        FM27 archive rows leave pressures attempted, pressures completed, and their per-90
        rates empty. Goalkeeper clearances are empty in archived seasons.
        A club or nation export scope selects players by their current membership.

        The first call also reads players and clubs. Later calls return the cached table.
        Missing archive/index structures and malformed or ambiguous ownership raise
        `ReaderCheckError`. A valid empty history returns an empty table. Reader checks of
        players and clubs apply as usual. Closing the save releases its cached tables.
        """
        return self._context.cached(
            PLAYER_SEASON_HISTORY_TABLE_CACHE_KEY, self._read_player_season_history
        )

    def _read_player_season_history(self) -> Table[PlayerSeasonHistory]:
        context = self._context
        layout = find_history_layout(context.info.build)
        if ARCHIVE_SECTION not in self._container_index.sections:
            raise ReaderCheckError(
                f"{context.info.file_name}: historical season statistics archive is missing"
            )
        index = read_history_index(self._container_index, layout)
        players, club_index = self._season_players_and_clubs()
        selectors = cast(Mapping[int, int], context.cached_value(HISTORY_SELECTORS_CACHE_KEY))
        omitted_selectors = cast(
            frozenset[int], context.cached_value(OMITTED_HISTORY_SELECTORS_CACHE_KEY)
        )
        history_players = {
            player.uid: SeasonPlayer(
                player.uid,
                player.name,
                player.team_id,
                GOALKEEPER_POSITION in player.natural_positions,
            )
            for player in players
        }
        stat_layout = find_season_stats_layout(context.info.build)
        if context.info.game == "FM27":
            stat_layout = replace(
                stat_layout,
                goalkeeper_fields=tuple(
                    field for field in stat_layout.goalkeeper_fields if field[0] != "clearances"
                ),
                unsupported_fields=stat_layout.unsupported_fields
                + ("pressures_attempted", "pressures_completed"),
            )
        with context.section(ARCHIVE_SECTION) as archive:
            rows, stats = build_history(
                index,
                archive,
                selectors,
                history_players,
                club_index.team_to_club,
                club_index.club_by_uid,
                stat_layout,
                context.info.file_name,
                layout,
                omitted_selectors=omitted_selectors,
            )
        history_check = _checks.check_season_history(stats)
        self._enforce_checks((history_check,))
        self._store_reader_checks((history_check,))
        return Table(rows, PlayerSeasonHistory)

    def _season_players_and_clubs(self) -> tuple[Table[Player], ClubIndex]:
        context = self._context
        if context.cached_value(PLAYERS_TABLE_CACHE_KEY) is None:
            # A cold player pass shares one game_db borrow with its lookups.
            source = context.section(GAME_DB_SECTION)
        else:
            # The player pass cached both indexes. Recheck the file after reading the span.
            source = open_verified(self._container_index)
        with source:
            players = self.players()
            self.clubs()
            return players, context.club_index()

    def finances(self) -> Table[FinanceMonth]:
        """Every month of club money the save keeps, by club and then oldest month first.

        **Only some clubs have a series at all.** The save keeps one for the clubs of the one or
        two league nations it tracks, not for every club it holds, and which nations those are
        changes as a career moves on, so a club with no rows here is ordinary rather than a
        failure. On the saves measured 57 to 335 clubs of the 48,000 to 51,000 each save holds
        had one, of between 3 and 60 months each; 60 months is as many as a club keeps. A save
        whose clubs keep none at all returns an empty table, and on a save with no human manager
        that is also what a search finding nothing would return: the checks bound the rows that
        were decoded, and the one count they bound from below applies only where the save lists
        a managed club. `fmsave validate` reports the clubs with a series and the club records
        searched either way.

        `balance` is the balance at the **end** of the row's month, and `net_transfers` is
        positive for a net **spend**. **Money is a whole number in the save's base currency,
        which can differ from the currency the game displays**: on one FM26 save the balance,
        both budgets, the wage bill and the month's income and expenditure all display at
        about 1.157 times the stored value, one rate fitting every one of them, while one FM27
        career shown in pounds displays the stored figures unchanged. Nothing here is converted
        and no rate is applied. The weekly fields are weekly; every other money field is one
        month's amount.
        `transfer_budget_allocated` is **not** the budget the board allocated: that screen
        showed a budget well above it with almost none of it spent, so what the field is stays
        unnamed.

        `month` is worked out from the save clock. A save can show the last day of a month
        while its simulation is still on the previous day. In that case the last row covers
        the previous month. Several useful figures are arithmetic on these rows rather than
        fields: wage headroom is `wage_budget_weekly` less
        `wage_payroll_weekly`, a yearly figure is a weekly one times 52, a club's latest month
        is its last row, and a club summary is its rows grouped by `club_uid`.

        Both readers share one decode and cache their results. On FM27, the sponsorship
        reader enforces its own checks. On FM26, the checks are judged together.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted, a club uid or club index appears in
                two records, a team id is listed twice, or the save's in-game date is
                unreadable, so no month can be dated.

        Warns:
            ReaderCheckWarning: Monthly finance or club checks fail. On FM26, sponsorship
                checks can also warn here. Strict mode raises for failed blocking checks.
        """
        return self._finance_tables().finances

    def sponsorships(self) -> Table[Sponsorship]:
        """Every sponsorship contract the save lists for a club, in stored order.

        The clubs are the ones `finances()` keeps a series for, in the same order, and each
        club's contracts keep the order the save stores them in. **The list keeps contracts that
        have ended**, and an ended contract's `annual_value` can remain non-zero. Filtering by
        `end` alone may differ from the game's displayed sponsorship income. On FM27, unreadable
        rows in an identified list cause a warning. The reader can retain valid rows around a
        reversed date. Ended contracts with reversed dates are also returned when their dates
        match the financial term after reordering. When the anniversary check fails for an
        otherwise readable historical row, the default reader swaps the dates and warns that
        they were inferred. Both kinds of swap set `dates_reordered` to True. When the counted
        FM27 club table confirms the list boundary, the reader can also retain valid rows
        around an unsupported amount row. Strict mode raises `ReaderCheckError` if any row in
        an identified FM27 list is unreadable or has inferred dates.

        `kind` carries a label for codes recognized by the save's layout. Other
        codes read UNKNOWN and retain their raw number. Take a contract's length
        in years from `total_value / annual_value`, as the screen's Duration does, not from
        `start` and `end`. On one FM27 club the screen's total income was the sum of
        `annual_value` over its displayed running deals. An unexpired `OTHER_INCOME` deal
        appeared in the editor and was absent from that panel.
        Money is a whole number in the save's base currency, as in `finances()`.

        Both readers share one decode and cache their results. On FM27, the sponsorship
        reader enforces its own checks. On FM26, the checks are judged together.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted, a club uid or club index appears in
                two records, a team id is listed twice, or the save's in-game date is
                unreadable, so no month can be dated.

        Warns:
            ReaderCheckWarning: Finance, sponsorship, or club checks fail. Strict mode
                raises for failed blocking checks.
        """
        context = self._context
        return context.cached(SPONSORSHIPS_TABLE_CACHE_KEY, self._sponsorships_table_entry_point)

    def _finance_tables(self) -> _FinanceTables:
        return self._context.cached(FINANCE_TABLES_CACHE_KEY, self._decode_finance_tables)

    def _has_resolved_managed_club(self) -> bool:
        """Apply managed-club coverage floors only when a club can be established."""
        try:
            return bool(self.managed_clubs())
        except ManagedClubAmbiguityError:
            return False

    def _sponsorships_table_entry_point(self) -> Table[Sponsorship]:
        tables = self._finance_tables()
        if self._info.game == "FM27":
            checks = (tables.sponsorship_check,)
            self._enforce_checks(checks)
            self._store_reader_checks(checks)
        return tables.sponsorships

    def _finance_month_label_clock(self, clock: datetime.date) -> datetime.date:
        """Use the previous day's simulation clock when the displayed month-end is ahead."""
        day = datetime.timedelta(days=1)
        if (clock + day).day != 1:
            return clock
        previous_day = clock - day
        return previous_day if self._simulation_date == previous_day else clock

    def _decode_finance_tables(self) -> _FinanceTables:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{save_info.file_name}: the save's in-game date is unreadable, so the month "
                "each finance row covers cannot be worked out"
            )
        gate_bounds = self._gate_bounds()
        layouts = find_finance_layouts(
            save_info.section_schemas.get(GAME_DB_SECTION), save_info.build
        )
        month_label_clock = self._finance_month_label_clock(clock)
        # One game_db borrow covers the club records, the club index and the managed club, so a
        # cold call decompresses that section once rather than once per reader.
        with context.section(GAME_DB_SECTION) as game_db:
            # Every row carries a club name, so the club table is read through the reader that
            # enforces the club checks rather than through the index behind them: forcing
            # those bounds to something unmeetable must be reported on this call instead of
            # leaving it handing out names from an index whose checks never ran.
            self.clubs()
            # A resolved managed club enables the series floor. The lookup shares this borrow.
            has_managed_club = self._has_resolved_managed_club()
            club_index = context.club_index()
            months, sponsorships, finance_stats = read_club_finances(
                game_db,
                club_index,
                context.own_club_record_spans(),
                clock,
                layouts.for_clubs(club_index),
                has_managed_club,
                month_label_clock=month_label_clock,
            )
            game_db_length = len(game_db)
        # Sponsorships depend on locating the finance chains, so a finance failure stops the
        # shared pass and carries both sets of checks for validation. When finance checks pass
        # on FM27, only the sponsorship reader enforces its own checks.
        finance_check = _checks.check_finances(finance_stats, gate_bounds, game_db_length)
        sponsorship_check = _checks.check_sponsorships(finance_stats, gate_bounds, game_db_length)
        reader_checks = (finance_check, sponsorship_check)
        if save_info.game == "FM27" and (
            not self._strict or not _checks.checks_fail((finance_check,))
        ):
            reader_checks = (finance_check,)
        self._enforce_checks(reader_checks)
        self._store_reader_checks(reader_checks)
        return _FinanceTables(
            Table(months, FinanceMonth), Table(sponsorships, Sponsorship), sponsorship_check
        )

    def facilities(self) -> Table[ClubFacilities]:
        """Club facilities ratings in club index order.

        **The clubs are the ones `finances()` covers**, because the rating is stored behind a
        club's monthly finance chain and only the clubs of the one or two league nations a save
        tracks keep one. A club with no rows in `finances()` has no row here either, which is
        most clubs of a save and is ordinary rather than a failure; a save whose clubs keep no
        series returns an empty table, and `fmsave validate` reports the counts.

        `corporate_facilities` is the rating the game's Facilities screen shows as a word on
        its **Corporate** line, and the words rise with the stored number. Nineteen codes
        carry the word one club's own screen displayed against that exact number, from 0 None
        and 1 Basic to 20 Excellent; FM27 screens named 0, 3, 4 and 16 and FM26 screens the
        rest. Two more, 8 and 14, carry the word of the codes either side of them, each of
        which a screen displayed the same word for. A code above 20 reads UNKNOWN with the raw
        number kept. For FM27, this table also reads `academy_coaching` and `youth_recruitment`
        when a club record stores those ratings. Codes without a matched label retain their raw
        value as UNKNOWN. Missing ratings are None. `training_stadium_uid` joins the FM27
        Training Stadium to `stadiums()` and is None when the ground is unavailable.
        `training_facilities` and `youth_facilities` are editor scores from 0 to 20 on FM27
        27.1.1, 27.2.0, and 27.2.1 when the club's rating can be identified. Missing grades are None.

        The table is read on the first call; later calls return the same table.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: No club record is accepted, a club uid or club index appears in
                two records, or a team id is listed twice.

        Warns:
            ReaderCheckWarning: On a full-size save, the ratings decoded fall outside the
                checks' bounds, or the club table falls outside its own. A save opened with
                strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(FACILITIES_TABLE_CACHE_KEY, self._read_facilities)

    def _read_facilities(self) -> Table[ClubFacilities]:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        game_db_schema = save_info.section_schemas.get(GAME_DB_SECTION)
        finance_layouts = find_finance_layouts(game_db_schema, save_info.build)
        layout = find_facility_layout(game_db_schema, save_info.build)
        # One game_db borrow covers the club records, the club index and the managed club, so a
        # cold call decompresses that section once rather than once per lookup.
        with context.section(GAME_DB_SECTION) as game_db:
            # Every row carries a club name, so the club table is read through the reader that
            # enforces the club checks rather than through the index behind them.
            self.clubs()
            # A resolved managed club enables the count floor.
            has_managed_club = self._has_resolved_managed_club()
            club_index = context.club_index()
            record_spans = context.own_club_record_spans()
            stadium_uid_by_ordinal = None
            if any(span.training_stadium_ordinal is not None for span in record_spans):
                try:
                    stadium_index = context.stadium_index()
                except ReaderCheckError:
                    pass  # The stadium table is optional for the facilities reader.
                else:
                    if stadium_index.reached_table_end:
                        stadium_uid_by_ordinal = stadium_index.uid_by_ordinal
            facilities, facility_stats = read_club_facilities(
                game_db,
                club_index,
                record_spans,
                finance_layouts.for_clubs(club_index),
                layout,
                has_managed_club,
                stadium_uid_by_ordinal,
                read_fm27_grades=(
                    game_db_schema == 4000
                    and save_info.build in (FM27_27_1_1_BUILD, FM27_27_2_0_BUILD, FM27_27_2_1_BUILD)
                ),
                allow_calendar_variants=save_info.build in (FM27_27_2_0_BUILD, FM27_27_2_1_BUILD),
            )
            game_db_length = len(game_db)
        facility_check = _checks.check_facilities(facility_stats, gate_bounds, game_db_length)
        self._enforce_checks((facility_check,))
        self._store_reader_checks((facility_check,))
        return Table(facilities, ClubFacilities)

    def staff(self) -> Table[Staff]:
        """Everyone a club employs who is not a player, in the order their objects are stored.

        A row is one person at one club: the department lists the club keeps him in, what his
        contract pays and until when, his ability and the preferences a staff profile shows.
        **A person an affiliate side lists whose contract is with that side's parent is one row
        at the parent**, with the side that lists him in `listed_club_uid`, the same rule a
        player on a B team follows. A person a club lists but pays nothing has no contract to
        read, so his `wage` and both dates are empty rather than zero; about one listed person
        in seven of a save is like that.

        **The save's human manager is a row of his own**, with `is_human_manager` true. His
        object is laid out differently, so no ability, no preferences and none of the
        ability-block `unknown` keys read for him, while his name, birth date, personality and
        contract read as anyone's do.

        **The contract codes are not player squad statuses.** `unknown["contract_e36"]` comes
        from the byte a player's squad status is read from, but it takes different values on
        staff and no displayed label has named one, so it and the three codes beside it ship as
        raw numbers.

        **On FM27 every row carries its `job`, and `unknown["r4"]` is not it.** A club's staff
        screen ruled `r4` out: over 78 displayed rows, 8 of the 16 codes on show carried two or
        more different job titles. On FM27 a person who holds a club role with no contract, a
        board member for one, is a row with `has_contract` false and the role's team, and a
        contract a person has only been offered gives no row. On FM26 `job` is None, offers
        are read as contracts, and the board is not in this table: the president, the director
        and the managing director appear on a club's staff screen with no row here.

        Several useful figures are arithmetic on these rows rather than fields: a club's
        non-playing wage bill is the sum of `wage` over its rows, how many of its staff it
        lists is `where(in_club_lists=True)`, and who it pays without listing is
        `where(has_contract=True, in_club_lists=False)`.

        The table is read on the first call to `staff()` or `staff_lists()`, from one decode
        pass; later calls to either return the same tables. When a check of that pass fails,
        neither table is kept, so both raise.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written, a contract record runs
                past the end of the game database, or a name block's relation list runs past
                the window it was found in.
            ReaderCheckError: The club or player readers raised, or the save's in-game date is
                unreadable, so no contract can be dated.

        Warns:
            ReaderCheckWarning: On a full-size save, the staff decoded fall outside the checks'
                bounds, or the club or player checks this reader runs first do. A save opened
                with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(STAFF_TABLE_CACHE_KEY, self._staff_table_entry_point)

    def staff_lists(self) -> Table[StaffList]:
        """The three staff lists each club record holds, in club index order.

        A club that lists nobody has no row at all, and a club that lists somebody has all
        three rows, empty lists included. Only 733 to 1,957 of a save's 48,000 to 51,000 clubs
        list anybody, so most clubs are absent, which is ordinary rather than a failure.

        The lists split a club's staff into groups whose codes differ from list to list.
        **They look like the three departments a club's staff screen shows**: on one club the
        screen's medical, coaching and recruitment panels and that club's senior rows in lists
        0, 1 and 2 held the same people, person for person by name, save for the human manager
        and one contracted person no list holds. That is arithmetic on one club rather than a
        label on a list, so
        `list_index` stays a number. People a list names who turn out to be players are
        dropped, and `fmsave validate` reports how many; so are the few whose object cannot be
        told from another's, so a list's people are those `staff()` also has a row for. A
        list's size is `len(staff_uids)`.

        The table is read on the first call to `staff()` or `staff_lists()`, from one decode
        pass; later calls to either return the same tables. When a check of that pass fails,
        neither table is kept, so both raise.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written, a contract record runs
                past the end of the game database, or a name block's relation list runs past
                the window it was found in.
            ReaderCheckError: The club or player readers raised, or the save's in-game date is
                unreadable, so no contract can be dated.

        Warns:
            ReaderCheckWarning: On a full-size save, the staff decoded fall outside the checks'
                bounds, or the club or player checks this reader runs first do. A save opened
                with strict=True raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(STAFF_LISTS_TABLE_CACHE_KEY, self._staff_lists_table_entry_point)

    def staff_candidates(self) -> Table[StaffCandidate]:
        """Return staff profiles and appointments by unambiguous person UID.

        Staff search includes readable profiles independently of club lists and contracts.
        FM27 can infer free-agent status for some profiles and includes Preferred Jobs
        ratings when readable. On FM26, a readable contract
        can be an offer. FM26 profiles without a readable current contract have unknown
        employment. The table is decoded on demand and cached until the save closes.
        """
        return self._context.cached(STAFF_CANDIDATES_TABLE_CACHE_KEY, self._decode_staff_candidates)

    def _decode_staff_candidates(self) -> Table[StaffCandidate]:
        context = self._context
        info = context.info
        clock = info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{info.file_name}: the save's in-game date is unreadable, so staff "
                "appointments cannot be dated"
            )
        layouts = find_staff_layouts(info.section_schemas, info.build)
        with context.section(GAME_DB_SECTION) as game_db, context.section(HUMANS_SECTION) as humans:
            self.players()
            self.clubs()
            candidates = read_staff_candidates(
                game_db,
                humans,
                context.club_index(),
                context.player_records(),
                context.name_pools(),
                clock,
                layouts,
                info.file_name,
            )
        return Table(candidates, StaffCandidate)

    def _staff_table_entry_point(self) -> Table[Staff]:
        tables = self._decode_staff_tables()
        self._store_reader_checks(tables.reader_checks)
        self._context.cached(STAFF_LISTS_TABLE_CACHE_KEY, lambda: tables.staff_lists)
        return tables.staff

    def _staff_lists_table_entry_point(self) -> Table[StaffList]:
        tables = self._decode_staff_tables()
        self._store_reader_checks(tables.reader_checks)
        self._context.cached(STAFF_TABLE_CACHE_KEY, lambda: tables.staff)
        return tables.staff_lists

    def _decode_staff_tables(self) -> _StaffTables:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{save_info.file_name}: the save's in-game date is unreadable, so no staff "
                "contract can be dated"
            )
        gate_bounds = self._gate_bounds()
        layouts = find_staff_layouts(save_info.section_schemas, save_info.build)
        # One game_db borrow covers the club records, the player scan, the name pools and the
        # pass over the section, so a cold call decompresses that section once.
        with context.section(GAME_DB_SECTION) as game_db:
            # The player population decides which list values and which selectors belong to a
            # player, so a player pass whose own checks failed has to stop this reader too;
            # and every row carries a club name, so the clubs come through the reader that
            # enforces the club checks rather than through the index behind them.
            self.players()
            self.clubs()
            club_index = context.club_index()
            player_records = context.player_records()
            name_pools = context.name_pools()
            with context.section(HUMANS_SECTION) as humans:
                staff_rows, list_rows, staff_stats = read_staff(
                    game_db,
                    humans,
                    club_index,
                    player_records,
                    name_pools,
                    clock,
                    layouts,
                    save_info.file_name,
                )
            game_db_length = len(game_db)
        # Both checks run before either table is built: when one fails, nothing is cached and
        # the next call decodes and checks again.
        reader_checks = (
            _checks.check_staff(staff_stats, gate_bounds, game_db_length),
            _checks.check_staff_lists(staff_stats, gate_bounds, game_db_length),
        )
        self._enforce_checks(reader_checks)
        return _StaffTables(Table(staff_rows, Staff), Table(list_rows, StaffList), reader_checks)

    def squad_planner(self, *, team_id: int | None = None) -> Table[SquadPlannerSlot]:
        """The human manager's numbered slots for the current season and the next 2 seasons.

        The FM27 table has 27 slots per season, including empty slots, and preserves depth order.
        By default it reads a single human manager. A save with no human manager returns an empty
        table, as does a recognized planner-free save when the single human manager has no club.

        Args:
            team_id: Select a human manager by the team on their current contract. This option
                supports the recognized two-manager layout on FM27 27.1.1+2511875.

        Raises:
            UnsupportedGameError: No planner layout is available, or the manager count is unsupported.
            ValueError: The selected team has no human planner in the supported layout.
            ReaderCheckError: The planner or its owner could not be located unambiguously.
            CorruptSaveError: A record runs past the end of its section.
            SaveChangedError: The file changed on disk before the table was read.
            SaveClosedError: The save is closed.
        """
        if team_id is None:
            return self._context.cached(SQUAD_PLANNER_TABLE_CACHE_KEY, self._read_squad_planner)
        tables = self._context.cached(
            SQUAD_PLANNER_TEAM_TABLES_CACHE_KEY, self._read_multiplayer_squad_planners
        )
        if team_id not in tables:
            raise ValueError("the selected team has no human squad planner")
        return tables[team_id]

    def _read_multiplayer_squad_planners(self) -> dict[int, Table[SquadPlannerSlot]]:
        context = self._context
        info = self._info
        humans_schema = info.section_schemas.get(HUMANS_SECTION)
        layout = find_multiplayer_squad_planner_layout(
            info.game, info.build, humans_schema, info.section_schemas.get(GAME_DB_SECTION)
        )
        humans_layout = find_layout(HumansLayout, HUMANS_SECTION, humans_schema, info.build).layout
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, humans_layout, info.file_name)
            if owner is None or owner[0] != 2:
                raise UnsupportedGameError(
                    "the multiplayer squad planner requires two human managers"
                )
            selector = owner[1]
            if selector is None:
                raise layout_mismatch(
                    info.file_name, "the first planner owner has no person selector", HUMANS_SECTION
                )
            owners = read_multiplayer_planner_selectors(
                humans,
                selector,
                humans_layout.first_selector_offset + 4,
                layout,
                humans_layout.scouting_budget_marker,
                info.file_name,
            )
        clock = info.game_date
        if clock is None:
            raise layout_mismatch(info.file_name, "the planner owner's contract date is unreadable")
        layouts = find_staff_layouts(info.section_schemas, info.build)
        with context.section(GAME_DB_SECTION) as game_db:
            records = context.player_records()
            by_team = multiplayer_planners_by_team(
                game_db, owners, layouts, context.club_index(), records, clock, info.file_name
            )
        return {
            team_id: self._squad_planner_table(groups, records, track_reader_check=False)
            for team_id, groups in by_team.items()
        }

    def _read_squad_planner(self) -> Table[SquadPlannerSlot]:
        context = self._context
        info = self._info
        humans_schema = info.section_schemas.get(HUMANS_SECTION)
        match = find_squad_planner_layout(info.game, humans_schema, info.build)
        self._note_reader_layout(_checks.SQUAD_PLANNER_READER, HUMANS_SECTION, humans_schema, match)
        humans_layout = find_layout(HumansLayout, HUMANS_SECTION, humans_schema, info.build).layout
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, humans_layout, info.file_name)
            if owner is None:
                if match.source_schema != humans_schema:
                    raise layout_mismatch(
                        info.file_name,
                        "the planner owner could not be located",
                        HUMANS_SECTION,
                        share_detail=True,
                    )
                return Table((), SquadPlannerSlot)
            count, selector = owner
            if count != 1:
                raise UnsupportedGameError("squad planner requires a single human manager")
            if selector is None:
                raise layout_mismatch(
                    info.file_name, "the squad planner owner has no person selector", HUMANS_SECTION
                )
            groups = read_planner_selectors(
                humans,
                humans_layout.first_selector_offset + 4,
                match.layout,
                humans_layout.scouting_budget_marker,
                info.file_name,
                allow_absent=match.source_schema == humans_schema,
            )
        staff_layout = find_layout(
            StaffLayout, GAME_DB_SECTION, info.section_schemas.get(GAME_DB_SECTION), info.build
        ).layout
        with context.section(GAME_DB_SECTION) as game_db:
            if locate_human_header(game_db, selector, staff_layout, require_unique=True) is None:
                raise layout_mismatch(
                    info.file_name, "the squad planner owner has no unique human person record"
                )
            if not groups and self.managed_clubs():
                raise layout_mismatch(
                    info.file_name,
                    "no squad planner lead was found",
                    HUMANS_SECTION,
                    share_detail=True,
                )
            records = context.player_records() if any(any(slots) for slots in groups) else None
        return self._squad_planner_table(groups, records, track_reader_check=True)

    def _squad_planner_table(
        self, groups: PlannerSelectors, records: PlayerRecords | None, *, track_reader_check: bool
    ) -> Table[SquadPlannerSlot]:
        rows = build_squad_planner(groups, records)
        if records is not None and records.ambiguous_positions:
            omitted = len(records.ambiguous_positions)
            check = ReaderCheck(
                _checks.SQUAD_PLANNER_READER,
                len(rows),
                (_checks.player_uid_collision_gate(omitted),),
                FrozenMapping({_checks.PLAYER_UID_COLLISION_COUNT: omitted}),
            )
            self._enforce_checks((check,))
            if track_reader_check:
                self._store_reader_checks((check,))
        return Table(rows, SquadPlannerSlot)

    def captaincy(self) -> Table[Captaincy]:
        """The stored captain and vice-captain of the managed senior team.

        Available for single-manager saves with supported section schemas on FM26 26.1.0,
        26.3.1, and 26.3.2, and on FM27 27.0.0, 27.0.1, 27.1.0, 27.1.1, and 27.2.0.
        Returns no rows when the manager has no club or its senior team has no tactics block.
        An unset or unresolved player assignment is None.
        """
        return self._context.cached("table:captaincy", self._read_captaincy)

    def _captaincy_humans_layout(self) -> HumansLayout | None:
        info = self._info
        humans_schema = info.section_schemas.get(HUMANS_SECTION)
        tactics_schema = info.section_schemas.get(TACTICS_SECTION)
        if (humans_schema, tactics_schema) != CAPTAINCY_SCHEMAS_BY_BUILD.get(info.build):
            return None
        return find_layout(HumansLayout, HUMANS_SECTION, humans_schema, info.build).layout

    def _has_captaincy_scope(self) -> bool:
        return self._has_single_managed_scope(self._captaincy_humans_layout())

    def _read_captaincy(self) -> Table[Captaincy]:
        context = self._context
        info = self._info
        humans_layout = self._captaincy_humans_layout()
        schema = info.section_schemas.get(TACTICS_SECTION)
        if humans_layout is None:
            raise UnsupportedGameError(
                f"captaincy has no supported layout for {info.game} build {info.build} "
                f"with humans schema {info.section_schemas.get(HUMANS_SECTION)} "
                f"and tactics schema {schema}"
            )
        with context.section(HUMANS_SECTION) as humans:
            owner = first_human(humans, humans_layout, info.file_name)
            if owner is None:
                return Table((), Captaincy)
            if owner[0] != 1:
                raise UnsupportedGameError("captaincy requires one human manager")
            if owner[1] is None:
                return Table((), Captaincy)
            layout = find_tactics_layout(schema, info.build)
            with context.section(GAME_DB_SECTION), context.section(TACTICS_SECTION) as tactics:
                managed = self.managed_clubs()
                if not managed:
                    return Table((), Captaincy)
                uid = managed[0].club_uid
                teams = context.club_index().club_by_uid[uid].teams
                senior = next(
                    (team for team in teams if team.slot == 0 and not team.is_affiliate), None
                )
                if senior is None:
                    return Table((), Captaincy)
                row = read_captaincy(
                    tactics,
                    layout,
                    info.file_name,
                    uid,
                    senior.team_id,
                    owner[1],
                    context.player_records(),
                )
        return Table(() if row is None else (row,), Captaincy)

    def tactics(self) -> Table[Tactic]:
        """Every tactic the manager's teams store, by team and then in stored order.

        **A tactic belongs to a team, not to a club.** The save keeps each team's own copy of
        every tactic the manager has, so the same tactic name appears once per team and a row
        is one stored copy, keyed on `team_id` and `index`. The copies are not byte-identical.
        **Nothing stored says which tactic is selected**, so there is no such field: the word
        that might hold it is the same on every block that carries a tactic at all.

        Only the manager's own teams are here. No other club stores a tactic in this form, and
        the line-ups the section keeps for thousands of other clubs are a different structure
        that fmsave does not read.

        `mentality` carries the word the game shows: the seven codes are the seven mentalities
        it offers, from Very Defensive to Very Attacking, confirmed against a manager's own
        tactics. Labels from FM27 tactics screens cover 12 position bits, from goalkeeper to
        centre striker. The others read UNKNOWN and keep their bit number. In a complete tactic
        with valid indexes, each slot's `out_of_possession_position_index` points to the defending
        slot for its player.
        Each phase's role label is available for observed position and role combinations.
        A slot with an unrecognized role has `None` for that phase. The 19 team instructions
        and the slot settings are available in `unknown` and as `TacticSettingUnit` values.

        The table is read on the first call to `tactics()`, `set_pieces()` or `selections()`,
        from one walk; later calls to any of them return the same tables. When a tactic or
        set-piece check fails, no table is kept, so all three raise; a failed selection check
        stops only `selections()`. A cold call pays for the player pass, because the selectors the reader's checks judge resolve through the player records.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The tactics section is too short to hold its header, a constant a
                team block is built around is not where fmsave expects it, a count inside a
                block runs past the end of the section, a name does not decode, no club record
                is accepted, a club uid or club index appears in two records, or a team id is
                listed twice.

        Warns:
            ReaderCheckWarning: On a full-size save that lists a managed club, what the walk
                read falls outside the checks' bounds. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(TACTICS_TABLE_CACHE_KEY, self._tactics_table_entry_point)

    def set_pieces(self) -> Table[SetPieceRoutine]:
        """Every set-piece routine slot of the manager's teams, by team and then slot.

        Every default routine and every member of a counted user-routine group is a row.
        `slot` gives stored order within the team, and `name` is None for an unnamed routine.
        Groups can contain multiple routines, so a team can have more than twenty rows.
        A routine is recognised by its record structure, never by its name.

        The table is read on the first call to `tactics()`, `set_pieces()` or `selections()`,
        from one walk; later calls to any of them return the same tables. When a tactic or
        set-piece check fails, no table is kept, so all three raise; a failed selection check
        stops only `selections()`.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The tactics section is too short to hold its header, a constant a
                team block is built around is not where fmsave expects it, a count inside a
                block runs past the end of the section, a name does not decode, no club record
                is accepted, a club uid or club index appears in two records, or a team id is
                listed twice.

        Warns:
            ReaderCheckWarning: On a full-size save that lists a managed club, what the walk
                read falls outside the checks' bounds. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(SET_PIECES_TABLE_CACHE_KEY, self._set_pieces_table_entry_point)

    def selections(self) -> Table[Selection]:
        """Every stored pick of the manager's teams: starters, then substitutes, by team.

        A row is one starter or substitute place that holds a pick; an empty place has no row.
        A starter's `slot` is the in-possession slot in the team's selected tactic. In a complete
        tactic with valid indexes, follow its `out_of_possession_position_index` for the defending
        slot. The selected tactic is unknown. The stored substitute list can keep players beyond
        the next match's bench size. Only the manager's own teams are here.

        The table is read on the first call to `tactics()`, `set_pieces()` or `selections()`,
        from one walk; later calls to any of them return the same tables. When a tactic or
        set-piece check fails, no table is kept, so all three raise. A failed selection check
        stops only this reader on a strict save. A cold call pays for the player pass, because
        every pick resolves through the player records.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The tactics section is too short to hold its header, a constant a
                team block is built around is not where fmsave expects it, a count inside a
                block runs past the end of the section, a name does not decode, no club record
                is accepted, a club uid or club index appears in two records, or a team id is
                listed twice.

        Warns:
            ReaderCheckWarning: On a full-size save that lists a managed club, what the walk
                read falls outside the checks' bounds. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(SELECTIONS_TABLE_CACHE_KEY, self._selections_table_entry_point)

    def _keep_tactic_tables(self, tables: _TacticTables) -> None:
        """Keep the checks and all three tables of one walk, whichever reader ran it."""
        self._store_reader_checks(tables.reader_checks)
        context = self._context
        context.cached(TACTICS_TABLE_CACHE_KEY, lambda: tables.tactics)
        context.cached(SET_PIECES_TABLE_CACHE_KEY, lambda: tables.set_pieces)
        try:
            context.cached(SELECTIONS_TABLE_CACHE_KEY, lambda: _passed_selections(tables))
        except ReaderCheckError:
            # Remembered under the selections key, so `selections()` raises it again.
            pass

    def _tactics_table_entry_point(self) -> Table[Tactic]:
        tables = self._decode_tactics_tables()
        self._keep_tactic_tables(tables)
        return tables.tactics

    def _set_pieces_table_entry_point(self) -> Table[SetPieceRoutine]:
        tables = self._decode_tactics_tables()
        self._keep_tactic_tables(tables)
        return tables.set_pieces

    def _selections_table_entry_point(self) -> Table[Selection]:
        tables = self._decode_tactics_tables()
        context = self._context
        self._store_reader_checks(tables.reader_checks)
        context.cached(TACTICS_TABLE_CACHE_KEY, lambda: tables.tactics)
        context.cached(SET_PIECES_TABLE_CACHE_KEY, lambda: tables.set_pieces)
        return _passed_selections(tables)

    def _decode_tactics_tables(self) -> _TacticTables:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        layout = find_tactics_layout(
            save_info.section_schemas.get(TACTICS_SECTION), save_info.build
        )
        humans_layout = find_managed_club_layouts(save_info.section_schemas, save_info.build).humans
        # Every read of `game_db` sits inside one borrow, the managed club's own included, so a
        # cold call decompresses that section once. The managed-club reader needs it too, and
        # calling it before the borrow opened cost a second decompression of several hundred
        # megabytes. The two small sections are held across it, which costs a few megabytes.
        with (
            context.section(HUMANS_SECTION) as humans,
            context.section(TACTICS_SECTION) as tactics_section,
            context.section(GAME_DB_SECTION) as game_db,
        ):
            managed_clubs = self.managed_clubs()
            if not managed_clubs:
                return self._empty_tactic_tables(gate_bounds)
            managed_club_uid = managed_clubs[0].club_uid
            human = first_human(humans, humans_layout, save_info.file_name)
            human_count, human_selector = human if human is not None else (0, None)
            header_selector, _header_blocks = read_tactics_header(
                tactics_section, layout, save_info.file_name
            )
            # Every row hands out a club name and the selector counts go through the players, so
            # both are read through the readers that enforce their own checks rather than
            # through the indexes behind them.
            self.clubs()
            players = self.players()
            club_index = context.club_index()
            player_records = context.player_records()
            game_db_length = len(game_db)
            managed_club = club_index.club_by_uid.get(managed_club_uid)
            club_team_ids = (
                [] if managed_club is None else [team.team_id for team in managed_club.teams]
            )

            def is_human_selector(selector: int) -> bool:
                staff_layout = find_staff_layouts(save_info.section_schemas, save_info.build).staff
                return (
                    locate_human_header(game_db, selector, staff_layout, require_unique=True)
                    is not None
                )

            blocks, walk_counts = walk_tactic_blocks(
                tactics_section,
                club_team_ids,
                layout,
                save_info.file_name,
                human_count=human_count,
                is_human_selector=is_human_selector,
            )
        tactics, set_pieces, tactic_stats = build_tactic_tables(
            blocks,
            club_index,
            player_records,
            players,
            managed_club_uid,
            header_selector,
            human_selector,
            walk_counts,
        )
        selections, selection_stats = build_selection_table(
            blocks, club_index, player_records, players, managed_club_uid, layout.slot_count
        )
        # The tactic and set-piece checks run before any table is built: when one fails,
        # nothing is cached. A failed selection check on a strict save stops only
        # `selections()`, since stale picks of players who have left are expected.
        tactic_checks = (
            _checks.check_tactics(tactic_stats, gate_bounds, game_db_length),
            _checks.check_set_pieces(tactic_stats, gate_bounds, game_db_length),
        )
        selection_check = _checks.check_selections(selection_stats, gate_bounds, game_db_length)
        self._enforce_checks(tactic_checks)
        failed_selection_check = None
        if self._strict and _checks.checks_fail((selection_check,)):
            failed_selection_check = selection_check
        else:
            self._enforce_checks((selection_check,))
        return _TacticTables(
            Table(tactics, Tactic),
            Table(set_pieces, SetPieceRoutine),
            Table(selections, Selection),
            (*tactic_checks, selection_check),
            failed_selection_check,
        )

    def _empty_tactic_tables(self, gate_bounds: GateBounds) -> _TacticTables:
        """All three tables empty, for a manager with no club: nothing here is judged."""
        empty_stats = _EMPTY_TACTIC_STATS
        reader_checks = (
            _checks.check_tactics(empty_stats, gate_bounds, 0),
            _checks.check_set_pieces(empty_stats, gate_bounds, 0),
            _checks.check_selections(_EMPTY_SELECTION_STATS, gate_bounds, 0),
        )
        return _TacticTables(
            Table((), Tactic), Table((), SetPieceRoutine), Table((), Selection), reader_checks
        )

    def training(self) -> Table[TeamTraining]:
        """The training calendar of each team of the club the save's manager runs.

        One row per team, in the order the save stores them: the first team, the reserves, the
        youth side and each team the club fields at a club it controls, which maps back to the
        managed club with the slot it holds in that club's list. **No other club has a
        calendar at all**, and a save whose manager runs no club returns an empty table.

        **Which week runs which schedule is settled.** Each weekly record holds the week's
        start date and then a schedule name, and the name is the schedule of the week whose
        date came before it: a manager's Training screen showed exactly that schedule for four
        consecutive weeks, where pairing each name with the following week would have been a
        week out on all four. The dates themselves are solid too: consecutive weeks step
        exactly seven days on every pair of every calendar measured, and the calendar runs from
        well before the save's date to well after it.

        The active week of a team is the latest one that has started. A week whose stored date
        does not decode carries None, and a save whose date is unreadable has nothing to
        compare against, so both are stepped around::

            clock = career_save.info.game_date
            weeks = career_save.training()[0].weeks
            started = [
                week
                for week in weeks
                if week.week_start is not None and clock is not None and week.week_start <= clock
            ]
            active = max(started, default=None, key=lambda week: week.week_start)

        Each week carries its seven days and each day its three sessions. Each session
        keeps its raw code and uses the `TrainingSession` label confirmed for the save's
        edition, or UNKNOWN when the label is unknown. The save keeps the manager's
        `schedule_library` once per section, so every row carries the same tuple. The save may
        hold the same schedule under two IDs. FM27 rows also carry the team's coach
        assignments when their entries decode.

        The table is read on the first call to `training()` or `mentoring()`, from one walk;
        later calls to either return the same tables. When a check of that walk fails, neither
        table is kept, so both raise.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The training section is too short to hold its header list, a
                block the walk accepted holds a weekly record or a mentoring group it cannot
                read, no club record is accepted, a club uid or club index appears in two
                records, a team id is listed twice, or no player record is found.

        Warns:
            ReaderCheckWarning: On a full-size save whose manager runs a club, the blocks and
                weeks read fall outside the checks' bounds. A save opened with strict=True
                raises ReaderCheckError instead.
        """
        context = self._context
        return context.cached(TRAINING_TABLE_CACHE_KEY, self._training_table_entry_point)

    def mentoring(self) -> Table[MentoringGroup]:
        """Every mentoring group of every team of the club the save's manager runs.

        A group belongs to a **team**, not to the club: the rows come team by team in the
        order the save stores the teams, and within a team in stored order. Only the managed
        club has groups at all, and a team with none has no row here, which is ordinary -- on
        the saves measured only the first team and one other side mentor anybody.

        `label` is the stored text: the game's own default wording with the group's number, or
        the name the group was given in game. A member whose stored selector names no player
        record leaves that entry's uid and name empty rather than guessing.

        The table is read on the first call to `training()` or `mentoring()`, from one walk;
        later calls to either return the same tables. When a check of that walk fails, neither
        table is kept, so both raise.

        Raises:
            SaveClosedError: The save is closed.
            SaveChangedError: The file changed on disk after it was opened.
            CorruptSaveError: The save is damaged or was being written.
            ReaderCheckError: The training section is too short to hold its header list, a
                block the walk accepted holds a weekly record or a mentoring group it cannot
                read, no club record is accepted, a club uid or club index appears in two
                records, a team id is listed twice, or no player record is found.

        Warns:
            ReaderCheckWarning: On a full-size save whose manager runs a club, the members read
                fall outside the checks' bounds. A save opened with strict=True raises
                ReaderCheckError instead.
        """
        context = self._context
        return context.cached(MENTORING_TABLE_CACHE_KEY, self._mentoring_table_entry_point)

    def _training_table_entry_point(self) -> Table[TeamTraining]:
        tables = self._decode_training_tables()
        self._store_reader_checks(tables.reader_checks)
        self._context.cached(MENTORING_TABLE_CACHE_KEY, lambda: tables.mentoring)
        return tables.training

    def _mentoring_table_entry_point(self) -> Table[MentoringGroup]:
        tables = self._decode_training_tables()
        self._store_reader_checks(tables.reader_checks)
        self._context.cached(TRAINING_TABLE_CACHE_KEY, lambda: tables.training)
        return tables.mentoring

    def _decode_training_tables(self) -> _TrainingTables:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        team_rows: tuple[TeamTraining, ...] = ()
        group_rows: tuple[MentoringGroup, ...] = ()
        training_stats = unmanaged_training_stats()
        # One game_db borrow covers the managed club, the club records and the players, so a
        # cold call decompresses that section once rather than once per reader. The managed
        # club is read inside it and not before it, because that reader reads game_db too.
        with context.section(GAME_DB_SECTION) as game_db:
            game_db_length = len(game_db)
            # Whether the save lists a club for its manager decides whether there is anything
            # to read: the section holds one calendar per team of that club and nothing else.
            managed_clubs = self.managed_clubs()
            if len(managed_clubs) > 0:
                managed_club_uid = managed_clubs[0].club_uid
                # Every row carries a club name and every member a player name, so both tables
                # are read through the readers that enforce their own checks rather than through
                # the indexes behind them: forcing those bounds to something unmeetable must
                # stop this call instead of leaving it handing out names from indexes whose
                # checks never ran.
                self.clubs()
                players = self.players()
                club_index = context.club_index()
                player_records = context.player_records()
                managed_club = club_index.club_by_uid.get(managed_club_uid)
                club_team_ids = frozenset(
                    () if managed_club is None else (team.team_id for team in managed_club.teams)
                )
                layout = find_training_layout(
                    save_info.section_schemas.get(TRAINING_SECTION), save_info.build
                )
                with context.section(TRAINING_SECTION) as training:
                    blocks, walk_counts = walk_training_blocks(
                        training, club_team_ids, layout, save_info.file_name
                    )
                    library = (
                        None
                        if save_info.game == "FM27"
                        else locate_schedule_library(training, walk_counts.blocks_end, layout)
                    )
                selectors = {
                    selector for block in blocks for selector, _ in block.coach_entries or ()
                }
                coach_uids: dict[int, int] = {}
                if selectors:
                    human_selector = context.cached_value(MANAGED_HUMAN_SELECTOR_CACHE_KEY)
                    if isinstance(human_selector, int):
                        selectors.discard(human_selector)
                    staff_layout = find_layout(
                        StaffLayout,
                        GAME_DB_SECTION,
                        save_info.section_schemas.get(GAME_DB_SECTION),
                        save_info.build,
                    ).layout
                    coach_uids = resolve_staff_uids(
                        game_db, selectors, player_records, staff_layout
                    )
                    human_uid = managed_clubs[0].manager_staff_uid
                    if isinstance(human_selector, int) and human_uid is not None:
                        coach_uids[human_selector] = human_uid
                team_rows, group_rows, training_stats = build_training_tables(
                    blocks,
                    library,
                    club_index,
                    player_records,
                    players,
                    managed_club_uid,
                    walk_counts,
                    coach_uids=coach_uids,
                )
        # Both checks run before either table is built: when one fails, nothing is cached and
        # the next call walks and checks again.
        reader_checks = (
            _checks.check_training(training_stats, gate_bounds, game_db_length),
            _checks.check_mentoring(training_stats, gate_bounds, game_db_length),
        )
        self._enforce_checks(reader_checks)
        return _TrainingTables(
            Table(team_rows, TeamTraining), Table(group_rows, MentoringGroup), reader_checks
        )

    def _note_reader_layout[LayoutT: Layout](
        self, reader_name: str, region: str, schema: int | None, match: LayoutMatch[LayoutT]
    ) -> None:
        if match.exact and self._info.known_build:
            return
        self._context.cached(
            f"layout:{reader_name}",
            lambda: _checks.ReaderLayout(region, match.source_build, match.source_schema, schema),
        )

    def _reader_layout(self, reader_name: str) -> _checks.ReaderLayout | None:
        stored = self._context.cached_value(f"layout:{reader_name}")
        return stored if isinstance(stored, _checks.ReaderLayout) else None

    def _shared_pass_cached(self, pass_name: str) -> bool:
        """Whether the decode the readers of a pass share has finished and been kept.

        A failure raised before it finished is a failure of the pass: every other reader of
        that pass would run the same decode again only to raise the same error, which for the
        span means streaming it once per reader. A failure raised after it was kept is the
        reader's own, and the rest of the pass still has its own work to do.
        """
        cache_key = _SHARED_PASS_CACHE_KEYS.get(pass_name)
        if cache_key is None:
            return False
        return self._context.cached_value(cache_key) is not None

    def _gate_bounds(self) -> GateBounds:
        save_info = self._context.info
        return find_layout(
            GateBounds,
            GAME_DB_SECTION,
            save_info.section_schemas.get(GAME_DB_SECTION),
            save_info.build,
        ).layout

    def _enforce(self, reader_name: str, results: Sequence[GateResult]) -> None:
        """Report this reader's failed checks: raise on a strict save, else warn at most once.

        Raises:
            ReaderCheckError: An applied check failed and the save was opened strict.
        """
        if self._strict:
            _checks.enforce(reader_name, results, strict=True)
            return
        if reader_name in self._warned_readers:
            return
        if _checks.enforce(reader_name, results, strict=False):
            self._warned_readers.add(reader_name)

    def _enforce_checks(self, reader_checks: Sequence[ReaderCheck]) -> None:
        """Report these readers' failed checks: raise on a strict save, else warn at most once.

        A reader warned about once is not warned about again, so a table read a second time,
        and an index two readers both check, cost one warning between them rather than one
        each. The first failure a reader reports is therefore the one its caller hears about;
        `fmsave.validate_save` lists every check of every reader.

        Raises:
            ReaderCheckError: An applied check failed and the save was opened strict.
        """
        if self._strict:
            _checks.enforce_checks(reader_checks, strict=True)
            return
        unwarned = tuple(
            reader_check
            for reader_check in reader_checks
            if reader_check.reader not in self._warned_readers
        )
        if _checks.enforce_checks(unwarned, strict=False):
            self._warned_readers.update(reader_check.reader for reader_check in unwarned)

    def _store_reader_checks(self, reader_checks: Sequence[ReaderCheck]) -> None:
        """Keep each reader's checks next to its table, for the validation report."""
        context = self._context
        for reader_check in reader_checks:
            context.cached(_check_cache_key(reader_check.reader), _returning(reader_check))

    def _read_clubs(self) -> Table[Club]:
        gate_bounds = self._gate_bounds()
        club_index = self._context.club_index()
        club_check = _checks.check_clubs(club_index.stats, gate_bounds, club_index.game_db_bytes)
        self._enforce_checks((club_check,))
        self._store_reader_checks((club_check,))
        return Table(club_index.clubs, Club)

    def _read_managed_clubs(self) -> Table[ManagedClub]:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{save_info.file_name}: the save's in-game date is unreadable, so contract "
                "chain records cannot be decoded"
            )
        layouts = find_managed_club_layouts(save_info.section_schemas, save_info.build)
        gate_bounds = self._gate_bounds()
        with (
            context.section(HUMANS_SECTION) as humans,
            context.section(SAVE_SUMMARY_SECTION) as summary,
            context.section(GAME_DB_SECTION) as game_db,
        ):
            club_index = context.club_index()
            structured = None
            if save_info.game == "FM27" and club_index.table_layout is not None:
                summary_layout = find_layout(
                    SaveSummaryLayout,
                    SAVE_SUMMARY_SECTION,
                    save_info.section_schemas.get(SAVE_SUMMARY_SECTION),
                    save_info.build,
                ).layout
                structured = read_structured_summary(summary, summary_layout, save_info.build)
            managed_clubs, managed_stats, human_selector = resolve_managed_clubs(
                humans,
                game_db,
                summary,
                club_index,
                clock,
                layouts,
                save_info.file_name,
                context.own_club_record_spans,
                summary_profiles=() if structured is None else structured.profiles,
            )
            game_db_length = len(game_db)
        managed_check = _checks.check_managed(managed_stats, gate_bounds, game_db_length)
        self._enforce_checks((managed_check,))
        self._store_reader_checks((managed_check,))
        context.cached(MANAGED_HUMAN_SELECTOR_CACHE_KEY, lambda: human_selector)
        return Table(managed_clubs, ManagedClub)

    def _read_stages(self) -> Table[Stage]:
        context = self._context
        gate_bounds = self._gate_bounds()
        # With a name map the competitions are read first, checks and all. Every name a stage
        # row carries comes out of the competition index, so that index must have passed its
        # own checks before a name of its leaves this reader: a build that mis-paired entity
        # ids with database ids would otherwise put another competition's name on every stage
        # row and raise nothing at all. Reading the competition table runs those checks, and it
        # builds the stage index inside its own game_db borrow, so both indexes still come out
        # of a single decompression. Without a map every competition_name would be None anyway,
        # so the stage index is read on its own and the id-pair pass that names competitions is
        # never paid for. Either way this reader needs no part of game_db beyond the cached
        # indexes, so a warm call decompresses nothing.
        name_for: Callable[[int | None], str | None] | None = None
        if context.competition_names:
            self.competitions()
            name_for = context.competition_index().name_for
        stage_index = context.stage_index()
        stage_check = _checks.check_stages(
            stage_index.stats, gate_bounds, stage_index.game_db_bytes
        )
        self._enforce_checks((stage_check,))
        self._store_reader_checks((stage_check,))
        stages = stage_index.stages
        return Table(stages if name_for is None else named_stages(stages, name_for), Stage)

    def _read_competitions(self) -> Table[Competition]:
        context = self._context
        gate_bounds = self._gate_bounds()
        competition_index = context.competition_index()
        # The stage index the competitions were built from is cached by the call above and
        # already carries the section length the checks want, so game_db is read once in all.
        game_db_length = context.stage_index().game_db_bytes
        competition_check = _checks.check_competitions(
            competition_index.stats, gate_bounds, game_db_length
        )
        self._enforce_checks((competition_check,))
        self._store_reader_checks((competition_check,))
        return Table(competition_index.competitions, Competition)

    def _read_nations(self) -> Table[Nation]:
        context = self._context
        info = context.info
        layout = find_nation_table_layout(info.section_schemas.get(GAME_DB_SECTION), info.build)
        with context.section(GAME_DB_SECTION) as game_db:
            nations, stats = read_nations(game_db, layout)
            game_db_length = len(game_db)
        bounds = self._gate_bounds()
        # Experimental nation reads always authenticate the complete counted table,
        # including fragments; the other readers retain their full-save thresholds.
        check_bytes = (
            max(game_db_length, bounds.minimum_applies_from_bytes)
            if info.game == "FM27"
            else game_db_length
        )
        check = _checks.check_nations(stats, bounds, check_bytes)
        if info.game == "FM27":
            # Without a unique authenticated table, the empty result is a failed decode.
            _checks.enforce_checks((check,), strict=True)
        else:
            self._enforce_checks((check,))
        self._store_reader_checks((check,))
        return Table(nations, Nation)

    def _read_transfer_windows(self) -> Table[TransferWindow]:
        context = self._context
        save_info = context.info
        gate_bounds = self._gate_bounds()
        tagged_layout, window_layout = find_transfer_window_layouts(
            save_info.section_schemas.get(GAME_DB_SECTION), save_info.build
        )
        with context.section(GAME_DB_SECTION) as game_db:
            windows, window_stats = read_transfer_windows(game_db, tagged_layout, window_layout)
            game_db_length = len(game_db)
        window_check = _checks.check_transfer_windows(window_stats, gate_bounds, game_db_length)
        self._enforce_checks((window_check,))
        self._store_reader_checks((window_check,))
        return Table(windows, TransferWindow)

    def _players_table_entry_point(self) -> Table[Player]:
        tables = self._decode_player_tables()
        context = self._context
        self._store_reader_checks(tables.reader_checks)
        context.cached(CONTRACTS_TABLE_CACHE_KEY, lambda: tables.contracts)
        self._cache_suspensions(tables)
        return tables.players

    def _contracts_table_entry_point(self) -> Table[Contract]:
        tables = self._decode_player_tables()
        context = self._context
        self._store_reader_checks(tables.reader_checks)
        context.cached(PLAYERS_TABLE_CACHE_KEY, lambda: tables.players)
        self._cache_suspensions(tables)
        return tables.contracts

    def _suspensions_table_entry_point(self) -> Table[Suspension]:
        tables = self._decode_player_tables()
        context = self._context
        self._store_reader_checks(tables.reader_checks)
        context.cached(PLAYERS_TABLE_CACHE_KEY, lambda: tables.players)
        context.cached(CONTRACTS_TABLE_CACHE_KEY, lambda: tables.contracts)
        return _passed_suspensions(tables)

    def _cache_suspensions(self, tables: _PlayerTables) -> None:
        """Keep the suspension table, or its failure, without failing the reader that asked."""
        try:
            self._context.cached(SUSPENSIONS_TABLE_CACHE_KEY, lambda: _passed_suspensions(tables))
        except ReaderCheckError:
            # Remembered under the suspension key, so `suspensions()` raises it again.
            pass

    def _read_player_retirement_dates(
        self, clock: datetime.date
    ) -> tuple[dict[int, tuple[datetime.date, datetime.date]], dict[str, int]]:
        info = self._info
        if info.game != "FM27" or info.section_schemas.get(RETIREMENT_SECTION) != RETIREMENT_SCHEMA:
            return {}, {}
        try:
            with self._context.section(RETIREMENT_SECTION) as section:
                return read_announced_retirements(section, clock, info.file_name)
        except CorruptSaveError as error:
            warnings.warn(
                f"{info.file_name}: could not read player retirement dates ({error})",
                ReaderCheckWarning,
                stacklevel=2,
                skip_file_prefixes=(os.path.dirname(__file__),),
            )
            return {}, {"unreadable_retirement_section": 1}

    def _decode_player_tables(self) -> _PlayerTables:
        context = self._context
        save_info = context.info
        clock = save_info.game_date
        if clock is None:
            raise ReaderCheckError(
                f"{save_info.file_name}: the save's in-game date is unreadable, so person "
                "blocks and ages cannot be decoded"
            )
        game_db_schema = save_info.section_schemas.get(GAME_DB_SECTION)
        gate_bounds = self._gate_bounds()
        retirement_dates, retirement_anomalies = self._read_player_retirement_dates(clock)
        retirement_dates_for = retirement_dates.get
        with context.section(GAME_DB_SECTION) as game_db:
            club_index = context.club_index()
            player_records = context.player_records()
            name_pools = context.name_pools()
            person_layout = find_layout(
                PersonBlockLayout, GAME_DB_SECTION, game_db_schema, save_info.build
            ).layout
            contract_layout = find_layout(
                ContractLayout, GAME_DB_SECTION, game_db_schema, save_info.build
            ).layout
            decoder = build_player_decoder(
                player_records.layout,
                club_index,
                name_pools,
                clock,
                person_layout,
                contract_layout,
                save_info.file_name,
                has_individual_training=save_info.game == "FM27" and game_db_schema == 4000,
                has_verified_training_intensity=(
                    save_info.build in (FM27_27_1_1_BUILD, FM27_27_2_0_BUILD, FM27_27_2_1_BUILD)
                ),
            )
            suspension_layout = find_layout(
                SuspensionLayout, GAME_DB_SECTION, game_db_schema, save_info.build
            ).layout
            suspension_entries_by_position: Mapping[int, tuple[SuspensionEntry, ...]] = (
                locate_suspensions(game_db, player_records, suspension_layout)
            )
            # Judge FM27 bans separately in strict mode so a failed suspension check can
            # leave the players and contracts available with unknown bans.
            separate_suspension_check: ReaderCheck | None = None
            omit_suspensions = False
            if self._strict and save_info.game == "FM27":
                separate_suspension_check = _checks.check_suspensions(
                    suspension_stats(
                        suspension_entries_by_position, len(player_records.record_offsets), clock
                    ),
                    gate_bounds,
                    len(game_db),
                )
                omit_suspensions = _checks.checks_fail((separate_suspension_check,))
                if omit_suspensions:
                    suspension_entries_by_position = {}
            # With a name map the competitions are read first, checks and all. Every
            # competition name a ban carries comes out of the competition index, so that index
            # must have passed its own checks before a name of its leaves this reader: a build
            # that mis-paired entity ids with database ids would otherwise name every ban
            # after another competition and raise nothing at all. Reading the competition
            # table runs those checks inside this same borrow, so game_db is still
            # decompressed once. Without a map every competition_name is None anyway, so
            # nothing is read on its account.
            if context.competition_names:
                self.competitions()
                suspension_entries_by_position = named_entries(
                    suspension_entries_by_position, context.competition_index().name_for
                )
            no_suspension_entries: tuple[SuspensionEntry, ...] = ()
            suspension_entries_for = suspension_entries_by_position.get
            history_layout = find_history_layout(save_info.build)
            history_selectors: dict[int, int] = {}
            omitted_history_selectors: set[int] = set()
            decoded_players: list[Player] = []
            decoded_contracts: list[Contract] = []
            decoded_suspensions: list[Suspension] = []
            append_player = decoded_players.append
            append_contract = decoded_contracts.append
            extend_suspensions = decoded_suspensions.extend
            record_offsets = player_records.record_offsets
            game_db_length = len(game_db)
            last_position = len(record_offsets) - 1
            for position, record_offset in enumerate(record_offsets):
                record_window_end = window_end(player_records, position, game_db_length)
                next_record_ambiguous = position + 1 in player_records.ambiguous_positions
                if position in player_records.ambiguous_positions:
                    # Its personal fields are never exported, but its archive claim can
                    # make a retained player's history ambiguous.
                    closing = decoder.closing_header(
                        game_db,
                        record_offset,
                        record_window_end,
                        player_records.pindexes[position],
                        player_records.uids[position],
                        is_last_record=position == last_position,
                        next_record_ambiguous=next_record_ambiguous,
                    )
                    try:
                        decoder.decode_person(
                            game_db,
                            record_offset,
                            record_window_end,
                            closing,
                            pindex=player_records.pindexes[position],
                            uid=player_records.uids[position],
                        )
                    except CorruptSaveError:
                        continue
                    omitted_history_selectors.add(
                        history_selector(
                            game_db,
                            decoder.person_decoder.last_block_start,
                            record_offset,
                            record_window_end,
                            history_layout,
                        )
                    )
                    continue
                suspension_entries = suspension_entries_for(position, no_suspension_entries)
                player, contract = decoder.decode(
                    game_db,
                    record_offset,
                    record_window_end,
                    is_last_record=position == last_position,
                    next_record_ambiguous=next_record_ambiguous,
                    suspension_entries=None if omit_suspensions else suspension_entries,
                    retirement_dates=retirement_dates_for(
                        player_records.pindexes[position], (None, None)
                    ),
                )
                history_selectors[player.uid] = history_selector(
                    game_db,
                    decoder.person_decoder.last_block_start,
                    record_offset,
                    record_window_end,
                    history_layout,
                )
                append_player(player)
                if contract is not None:
                    append_contract(contract)
                if suspension_entries:
                    extend_suspensions(suspension_rows(player, suspension_entries))
        # The usable records are decoded above. Every check runs here, before any table is
        # built: when one fails, nothing is cached and the next call decodes and checks again.
        player_count = len(decoded_players)
        reader_checks = (
            _checks.check_players(
                collect_player_stats(
                    decoded_players, decoder, player_records.markerless_count, gate_bounds
                ),
                gate_bounds,
                game_db_length,
                omitted=len(player_records.ambiguous_positions),
                retirement_anomalies=retirement_anomalies,
            ),
            _checks.check_contracts(
                decoder.contract_decoder.stats(player_count, len(decoded_contracts)),
                gate_bounds,
                game_db_length,
            ),
        )
        if separate_suspension_check is None:
            reader_checks += (
                _checks.check_suspensions(
                    suspension_stats(suspension_entries_by_position, player_count, clock),
                    gate_bounds,
                    game_db_length,
                ),
            )
        elif not omit_suspensions:
            reader_checks += (separate_suspension_check,)
        self._enforce_checks(reader_checks)
        context.cached(HISTORY_SELECTORS_CACHE_KEY, lambda: FrozenMapping(history_selectors))
        context.cached(
            OMITTED_HISTORY_SELECTORS_CACHE_KEY, lambda: frozenset(omitted_history_selectors)
        )
        return _PlayerTables(
            Table(tuple(decoded_players), Player),
            Table(tuple(decoded_contracts), Contract),
            Table(tuple(decoded_suspensions), Suspension),
            reader_checks,
            separate_suspension_check if omit_suspensions else None,
        )

    def close(self) -> None:
        """Close the save and release its cached results.

        Calling a reader afterwards raises SaveClosedError; tables already returned keep working.
        """
        self._context.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __repr__(self) -> str:
        state = "closed" if self.closed else "open"
        return f"<fmsave.Save {self._info.game} {self._info.build} {state}>"

    def _require_open(self) -> ContainerIndex:
        if self.closed:
            raise closed_save_error()
        return self._container_index

    def _read_section(self, name: str) -> bytes:
        """Read one whole section; readers borrow sections through SaveContext.section instead.

        Meant for the small sections read when the save is opened.
        """
        return read_section(self._require_open(), name)


def open_save(
    path: str | os.PathLike[str],
    *,
    strict: bool = False,
    competition_names: Mapping[int, str] | str | os.PathLike[str] | None = None,
) -> Save:
    """Open a Football Manager 26 or 27 save file for reading.

    Args:
        path: The save file to read.
        strict: Whether a failed blocking check stops the reader. The default warns and
            returns decoded data. Advisory checks also warn in strict mode. Structural
            failures raise in either mode.
        competition_names: Names for competitions, keyed on `Competition.database_id`, either
            as a mapping or as the path of a two-column CSV that
            `fmsave.read_competition_names` reads. No save stores a competition name and fmsave
            ships none, so without this every `Competition.name` and every denormalised
            `competition_name` is None. Tables are read once and then kept, so the map cannot be
            changed afterwards: open the save again to read it under a different one.

    Raises:
        FileNotFoundError: The file does not exist.
        NotAFmSaveError: The file is not a Football Manager save.
        CorruptSaveError: The save is damaged or was being written.
        UnsupportedGameError: The save is from another Football Manager edition, or no
            unambiguous candidate layout is available for required metadata.
        ReaderCheckError: The save metadata does not match the expected layout.
        OSError: A competition name CSV cannot be opened or read.
        TypeError: A competition name mapping holds a key that is not an int, or a name that is
            not a str.
        ValueError: A competition name CSV is malformed, or a supplied name is empty.

    Warns:
        UnknownBuildWarning: An FM26 or FM27 build lacks a full set of layout tables, or
            FM27 coverage is incomplete.
    """
    # The map is checked before the file is touched, so a mistake in it costs none of the work
    # of opening a save.
    names = _normalized_competition_names(competition_names)
    container_index = read_index(path)
    info, simulation_date = read_save_metadata(container_index)
    return Save(
        container_index,
        info,
        strict=strict,
        competition_names=names,
        _simulation_date=simulation_date,
    )
