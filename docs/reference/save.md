---
myst:
  html_meta:
    description: "Reference for fmsave.open, the Save object and its readers, and validate_save."
---

# Save

`fmsave.open` returns a `Save` with reader methods that return tables. `validate_save` checks
the standard readers and reports their results without raising or warning.

## Opening a save

```{eval-rst}
.. autofunction:: fmsave.open
```

## Save

```{eval-rst}
.. autoclass:: fmsave.Save
   :members: info, closed, reader_check, reader_checks, reader_availability, clubs, players, contracts, suspensions, managed_clubs, board_requests, captaincy, competition_objectives, stages,
       competitions, nations, fixtures, officials, stadiums, transfer_windows, transfer_offers, loan_offers, injury_types, injuries, affiliates,
       job_vacancies, league_tables, competition_rules, player_match_stats, team_match_stats,
       player_season_stats, player_season_history, finances, sponsorships, facilities, staff, staff_lists, staff_candidates, tactics,
       set_pieces, selections, squad_planner, player_promises, agent_contract_discussions,
       pending_contract_renewals, training, mentoring, experimental_span, close
```

## Checking reader availability

Use `Save.reader_availability()` before enabling features for the current save. The result
lists the readers this lookup covers and the checks it can perform before reading their tables.

```python
availability = save.reader_availability()
if availability.get("captaincy") == "supported":
    captains = save.captaincy()
```

A missing key means the lookup has no result for that reader. A supported reader can still
return an empty table or fail a check when it reads the save.

```{eval-rst}
.. autodata:: fmsave.ReaderAvailability
```

## Experimental raw span

`Save.experimental_span()` is available for supported FM27 builds. It returns
partially decoded raw fixture cores and counted rules, with unsupported fields explicitly
identified. It is **not** the authoritative fixture calendar or semantic competition-rules
table. The validation report includes only its numeric coverage counts, never raw identities.

## FM27 finance interpretation

FM27 finance snapshots cover closed months. On a month's last day, the display can get
ahead of the simulation. fmsave uses the simulation date to recognize when the save still
ends with the prior month. Money is returned in the save's stored units and wages are weekly
amounts. Match the period and units when comparing the export with the game's finance overview.

## Save metadata

```{eval-rst}
.. autoclass:: fmsave.SaveInfo
.. autoclass:: fmsave.SectionInfo
```

## Competition names

`Competition.database_id` joins the id a name source keyed outside a save uses; this reads such
a source into the map `fmsave.open` takes.

```{eval-rst}
.. autofunction:: fmsave.read_competition_names
```

## Validation

```{eval-rst}
.. autofunction:: fmsave.validate_save
.. autoclass:: fmsave.ValidationReport
   :members: field_status
.. autoclass:: fmsave.ReaderValidation
.. autoclass:: fmsave.ReaderCheck
.. autoclass:: fmsave.GateResult
```

## Package metadata

```{eval-rst}
.. autodata:: fmsave.__version__
.. autodata:: fmsave.OUTPUT_SCHEMA_VERSION
```
