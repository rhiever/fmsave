---
myst:
  html_meta:
    description: "Reference for every record type fmsave reads from a Football Manager 26 and 27 save and its fields."
---

# Records

The dataclass each reader's `Table` holds, grouped by the reader family that produces it.
`Table` itself, and the value-wrapper and metadata types shared across every reader, live on
their own pages: see {doc}`table` and {doc}`enums`.

## People

`players()`, `contracts()`, `suspensions()`, `staff()`, `staff_lists()`, and `staff_candidates()`.

On supported FM27 saves, `Player.retirement_announcement_date` and `Player.retirement_date`
give the dates of an announced, upcoming retirement. Both fields are empty when the save
provides no readable announcement for that player.

```{eval-rst}
.. autoclass:: fmsave.Player
.. autoclass:: fmsave.ScoutedPlayer
.. autoclass:: fmsave.Attributes
.. autoclass:: fmsave.Ability
.. autoclass:: fmsave.Reputation
.. autoclass:: fmsave.Positions
.. autoclass:: fmsave.Personality
.. autoclass:: fmsave.Contract
.. autoclass:: fmsave.Clause
.. autoclass:: fmsave.ContractBonus
.. autoclass:: fmsave.ContractChainEntry
.. autoclass:: fmsave.PlayerSuspension
.. autoclass:: fmsave.Suspension
.. autoclass:: fmsave.Staff
.. autoclass:: fmsave.StaffCandidate
.. autoclass:: fmsave.StaffAppointment
.. autoclass:: fmsave.StaffAttributes
   :members: to_display_scale
.. autoclass:: fmsave.StaffJobRatings
.. autoclass:: fmsave.StaffPreferences
.. autoclass:: fmsave.StaffList
.. autoclass:: fmsave.StaffScoutingKnowledge
```

## Clubs

`clubs()`, `facilities()`, `stadiums()`, `finances()`, `sponsorships()`, `affiliates()` and
`job_vacancies()`.

```{eval-rst}
.. autoclass:: fmsave.Club
.. autoclass:: fmsave.Team
.. autoclass:: fmsave.ClubFacilities
.. autoclass:: fmsave.Stadium
.. autoclass:: fmsave.FinanceMonth
.. autoclass:: fmsave.Sponsorship
.. autoclass:: fmsave.AffiliateGroup
.. autoclass:: fmsave.JobVacancy
```

## Nations

`nations()` pairs each save-local `nation_id` with its game `database_id`. Join other
tables' nation fields to `nation_id`, then use `database_id` with an external name map.

```{eval-rst}
.. autoclass:: fmsave.Nation
```

## Competitions

`stages()`, `competitions()`, `fixtures()`, `officials()`, `league_tables()`, `transfer_windows()`,
`transfer_offers()`, `loan_offers()`, `competition_rules()`, `player_match_stats()` and
`team_match_stats()`.

For player match histories, `position_code` keeps the full stored mask. See
[MatchPosition](enums.md) for the position labels available on each layout.

```{eval-rst}
.. autoclass:: fmsave.Stage
.. autoclass:: fmsave.Competition
.. autoclass:: fmsave.Fixture
.. autoclass:: fmsave.Official
.. autoclass:: fmsave.LeagueTable
.. autoclass:: fmsave.LeagueTableSplit
.. autoclass:: fmsave.LeagueTableMatch
.. autoclass:: fmsave.LeagueTableRow
.. autoclass:: fmsave.TransferWindow
.. autoclass:: fmsave.TransferOffer
.. autoclass:: fmsave.LoanOffer
.. autoclass:: fmsave.TransferAppearanceFee
.. autoclass:: fmsave.TransferInstallmentFee
.. autoclass:: fmsave.CompetitionRules
.. autoclass:: fmsave.RulesRound
.. autoclass:: fmsave.PlayerMatchStats
.. autoclass:: fmsave.TeamMatchStats
```

## Season statistics

`player_season_stats()`: each player's current season, one row per competition type and team.

The `cup` row combines domestic cup competitions that the player screen may list separately.
In FM27, fmsave returns the saved xG and xA and calculates average rating from the saved rating
total and rated appearances. The player screen can show slightly different overall xG and xA
totals.

For current-season goalkeepers on FM27 27.2.1, fmsave subtracts goals allowed from the xG
used by the Performance screen. An xG of 0 still counts when the row shows other xG detail.
If all xG indicators for the goalkeeper are 0, fmsave leaves
`expected_goals_prevented` and `expected_goals_prevented_per_90` blank. This can happen
when the goalkeeper faces no shots or the competition lacks detailed stats. Other builds
and archived rows use the saved value, which can give a different rate.

FM27 current-season rows include goalkeeper clearances and pressures attempted (`Pres A`) and
completed (`Pres C`). Goalkeeper clearances and average ratings matched the Performance screen
on 27.2.1. Validation marks the clearance count and average rating verified on that build
when the player database schema matches and the season statistics reader returns rows.
`goals_outside_box` is empty on FM26 and FM27. In an FM26 comparison, the stored count advanced
with full match detail and stayed flat when match detail was off. Other saves contain values
higher than the player's total goals, so a season count cannot be trusted as-is.

Starts, substitute appearances, minutes, goals, assists, clean sheets, and goals allowed
matched the game on FM27 27.1.1. The same fields matched when the career was saved again
on 27.2.0. Validation marks these fields verified on those builds when the player database
schema matches and the season statistics reader passes its checks and returns rows.

```{eval-rst}
.. autoclass:: fmsave.PlayerSeasonStats
   :members:
```

`player_season_history()`: archived rows use the same statistics model. FM27 archive rows leave
pressure counts and rates empty. The candidate year and competition reference are unconfirmed,
and rows may appear out of chronological order.
See [exporting](../guides/exporting.md) for sparsity and scope details.

```{eval-rst}
.. autoclass:: fmsave.PlayerSeasonHistory
   :members:
   :inherited-members:
```

## Injuries

`injury_types()` and `injuries()`.

```{eval-rst}
.. autoclass:: fmsave.InjuryType
.. autoclass:: fmsave.InjuryRecord
```

## Managed-club-only

`managed_clubs()`, `tactics()`, `set_pieces()`, `selections()`, `training()` and
`mentoring()`: rows here exist
only for the club the save's human manager runs.

```{eval-rst}
.. autoclass:: fmsave.ManagedClub
.. autoclass:: fmsave.Tactic
.. autoclass:: fmsave.TacticSlot
   :members: out_of_possession_position_index
.. autoclass:: fmsave.TacticSettingUnit
.. autoclass:: fmsave.SetPieceRoutine
.. autoclass:: fmsave.Selection
.. autoclass:: fmsave.TeamTraining
.. autoclass:: fmsave.CoachAssignment
.. autoclass:: fmsave.TrainingSchedule
.. autoclass:: fmsave.TrainingWeek
.. autoclass:: fmsave.TrainingDay
.. autoclass:: fmsave.MentoringGroup
```


## Squad planner

`squad_planner()` reads 27 numbered slots per season for the current season and the
next 2 seasons. It supports FM27 build `27.0.0+2486695` with a single human manager.
An empty slot has no player UIDs. Unresolved references keep their place as `None`.
The field meanings are unconfirmed.

```{eval-rst}
.. autoclass:: fmsave.SquadPlannerSlot
```

## Player promises

`player_promises()` returns the stored promises made by the human manager at the
club returned by `managed_clubs()`. The FM27 reader returns the player UID, promise kind,
creation date, and deadline. On FM27 build `27.1.1+2511875`, preferred position and role
promises also return their stored codes and any verified labels. The progress label
remains unavailable.

```{eval-rst}
.. autoclass:: fmsave.PlayerPromise
```

## Contract renewal discussions

`agent_contract_discussions()` returns saved renewal discussions with agents for the human
manager's current club on the supported single-manager FM27 layout.

```{eval-rst}
.. autoclass:: fmsave.AgentContractDiscussion
```

`pending_contract_renewals()` returns submitted renewal offers for the current managed club.

```{eval-rst}
.. autoclass:: fmsave.PendingContractRenewal
```

## Board requests

`board_requests()` returns pending requests and scheduled work for the managed club in FM27.
Pending rows carry the request date. In-progress rows carry a start date and expected completion
date. Training and youth facility work drops out when its scheduled completion time arrives.
Other scheduled work can still appear through its expected completion date. On FM27 build
27.1.1+2511875, fmsave drops a pending training facilities request when it can match the
manager's rejection message. The export omits completed history. Coaches Allowed requests can
also identify the team they concern.

```{eval-rst}
.. autoclass:: fmsave.BoardRequest
```

## Captaincy

`captaincy()` returns the captain and vice-captain of the managed senior team.
It supports single-manager saves with compatible section schemas on FM26 26.1.0, 26.3.1,
and 26.3.2, and on FM27 27.0.0, 27.0.1, 27.1.0, 27.1.1, and 27.2.0. Either player UID
can be `None` when the assignment is unset or unresolved. Check `players()` to resolve
the UIDs to player names.

```{eval-rst}
.. autoclass:: fmsave.Captaincy
```

## Competition objectives

`competition_objectives()` returns saved competition objectives for the managed club in
single-manager saves from FM27 builds `27.1.1+2511875`, `27.2.0+2531741`, and `27.2.1+2536568`.
When a competition ID resolves, the row includes that ID and the raw audience code. Kinds matched
to Club Vision have labels. Other kinds appear as `unknown` with their original `kind_code`. Use
`competitions()` to look up the ID.
The same competition can appear in multiple stored rows, including rows for different
seasons. The export gives no active status or season assignment. Club Vision also displays
additional objectives, importance, judgments, and board and supporter confidence.

```{eval-rst}
.. autoclass:: fmsave.CompetitionObjective
```
