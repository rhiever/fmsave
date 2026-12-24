"""Public record types."""

from fmsave.models.affiliates import AffiliateGroup
from fmsave.models.agent_contract_discussions import AgentContractDiscussion
from fmsave.models.board_requests import BoardRequest, BoardRequestKind, BoardRequestStatus
from fmsave.models.captaincy import Captaincy
from fmsave.models.clubs import Club, ClubGender, Team
from fmsave.models.common import CodedValue, ContractEndSource, TransferValueState
from fmsave.models.competition_objectives import CompetitionObjective, CompetitionObjectiveKind
from fmsave.models.competitions import Competition, CompetitionRound, Stage
from fmsave.models.contracts import (
    Clause,
    ClauseKind,
    Contract,
    ContractBonus,
    ContractChainEntry,
    ContractOfferStatus,
    ContractType,
    SquadStatus,
)
from fmsave.models.facilities import (
    AcademyCoaching,
    ClubFacilities,
    CorporateFacilities,
    YouthRecruitment,
)
from fmsave.models.finances import FinanceMonth, Sponsorship, SponsorType
from fmsave.models.fixtures import Fixture
from fmsave.models.injuries import (
    InjuryCause,
    InjuryRecord,
    InjuryRecordKind,
    InjurySeverity,
    InjuryType,
)
from fmsave.models.jobs import JobVacancy
from fmsave.models.league_tables import (
    LeagueTable,
    LeagueTableMatch,
    LeagueTableRow,
    LeagueTableSplit,
    MatchOutcome,
    MatchSide,
)
from fmsave.models.managed import ManagedClub
from fmsave.models.matches import MatchPosition, PlayerMatchStats
from fmsave.models.meta import SaveInfo, SectionInfo
from fmsave.models.nations import Nation
from fmsave.models.officials import Official
from fmsave.models.pending_contract_renewals import PendingContractRenewal
from fmsave.models.players import (
    Ability,
    Attributes,
    Personality,
    Player,
    Positions,
    Reputation,
    Trait,
)
from fmsave.models.promises import PlayerPromise, PromiseKind
from fmsave.models.rules import (
    CompetitionRules,
    RulesBlockKind,
    RulesRound,
    TransferWindow,
)
from fmsave.models.season_history import PlayerSeasonHistory
from fmsave.models.season_stats import PlayerSeasonStats, SeasonStatsKind
from fmsave.models.squad_planner import SquadPlannerSlot
from fmsave.models.stadiums import Stadium
from fmsave.models.staff import (
    Staff,
    StaffAppointment,
    StaffAttributes,
    StaffCandidate,
    StaffEmployment,
    StaffJob,
    StaffJobRatings,
    StaffList,
    StaffPreferences,
    StaffScoutingKnowledge,
)
from fmsave.models.suspensions import PlayerSuspension, Suspension, SuspensionScope
from fmsave.models.tactics import (
    Mentality,
    Selection,
    SetPieceRoutine,
    Tactic,
    TacticPosition,
    TacticSettingUnit,
    TacticSlot,
)
from fmsave.models.team_match_stats import TeamMatchStats
from fmsave.models.training import (
    CoachAssignment,
    CoachingCategory,
    MentoringGroup,
    TeamTraining,
    TrainingDay,
    TrainingSchedule,
    TrainingSession,
    TrainingWeek,
)
from fmsave.models.transfer_offers import (
    LoanOffer,
    TransferAppearanceFee,
    TransferInstallmentFee,
    TransferOffer,
    TransferOfferStatus,
)

__all__ = [
    "Ability",
    "AcademyCoaching",
    "AffiliateGroup",
    "AgentContractDiscussion",
    "Attributes",
    "BoardRequest",
    "BoardRequestKind",
    "BoardRequestStatus",
    "Captaincy",
    "Clause",
    "ClauseKind",
    "Club",
    "ClubFacilities",
    "ClubGender",
    "CoachAssignment",
    "CoachingCategory",
    "CodedValue",
    "Competition",
    "CompetitionObjective",
    "CompetitionObjectiveKind",
    "CompetitionRound",
    "CompetitionRules",
    "Contract",
    "ContractBonus",
    "ContractChainEntry",
    "ContractEndSource",
    "ContractOfferStatus",
    "ContractType",
    "CorporateFacilities",
    "FinanceMonth",
    "Fixture",
    "InjuryCause",
    "InjuryRecord",
    "InjuryRecordKind",
    "InjurySeverity",
    "InjuryType",
    "JobVacancy",
    "LeagueTable",
    "LeagueTableMatch",
    "LeagueTableRow",
    "LeagueTableSplit",
    "LoanOffer",
    "ManagedClub",
    "MatchOutcome",
    "MatchPosition",
    "MatchSide",
    "Mentality",
    "MentoringGroup",
    "Nation",
    "Official",
    "PendingContractRenewal",
    "Personality",
    "Player",
    "PlayerMatchStats",
    "PlayerPromise",
    "PlayerSeasonHistory",
    "PlayerSeasonStats",
    "PlayerSuspension",
    "Positions",
    "PromiseKind",
    "Reputation",
    "RulesBlockKind",
    "RulesRound",
    "SaveInfo",
    "SeasonStatsKind",
    "SectionInfo",
    "Selection",
    "SetPieceRoutine",
    "SponsorType",
    "Sponsorship",
    "SquadPlannerSlot",
    "SquadStatus",
    "Stadium",
    "Staff",
    "StaffAppointment",
    "StaffAttributes",
    "StaffCandidate",
    "StaffEmployment",
    "StaffJob",
    "StaffJobRatings",
    "StaffList",
    "StaffPreferences",
    "StaffScoutingKnowledge",
    "Stage",
    "Suspension",
    "SuspensionScope",
    "Tactic",
    "TacticPosition",
    "TacticSettingUnit",
    "TacticSlot",
    "Team",
    "TeamMatchStats",
    "TeamTraining",
    "TrainingDay",
    "TrainingSchedule",
    "TrainingSession",
    "TrainingWeek",
    "Trait",
    "TransferAppearanceFee",
    "TransferInstallmentFee",
    "TransferOffer",
    "TransferOfferStatus",
    "TransferValueState",
    "TransferWindow",
    "YouthRecruitment",
]
