---
myst:
  html_meta:
    description: "How to tell whether an fmsave field is verified or unconfirmed, how often it is present, and whether its reader passed its checks."
---

# Trusting a number

Check a field's status, coverage and reader checks before relying on it. These answer different
questions: what a value means, how often it is present, and whether the reader passed its checks.

## Verified or unconfirmed

Verified means the value was checked against what the game shows. Unconfirmed means its
meaning has not been confirmed on a game screen.

```python
import fmsave

fmsave.field_status(fmsave.Player, "attributes.finishing")  # "verified"
fmsave.field_status(fmsave.Player, "contract.wage")  # "unconfirmed"
```

These are FM26 baseline statuses. For a particular save, use the validation report, which
accounts for FM27 layout and coverage. Both methods accept dotted field paths and raise
`KeyError` for a field with no registered status. An unconfirmed field needs independent
evidence before you treat its meaning as established.

## Coverage measures presence

`coverage` gives the share of records whose value is not `None`, per flat column.

```python
with fmsave.open("career.fm") as career_save:
    squad = career_save.players().where(club_uid=career_save.managed_clubs()[0].club_uid)

squad.coverage["contract_wage"]
squad.coverage["loan_parent_club_name"]
```

Missing values can mean the save omitted data, a join could not resolve, or fmsave could not decode
it. Coverage alone cannot distinguish these. See [What a save holds](what-a-save-holds.md).
A missing match score does not mean a 0-0 result.

## Reader checks

Checks test completeness, joins, and expected ranges. Population sizes, typical ranges, parser
coverage, and comparisons between historical and current career state are advisory. They warn
and return the table even in strict mode. This includes age and height distributions, suspension
rates, missing optional data, and match-minute expectations.

Strict mode enforces checks backed by record integrity, such as conflicting identities,
incomplete declared lists, and inconsistent finance arithmetic. These checks warn by default
in FM26 and FM27 and raise when you opt into strict mode. Passing them does not prove that
every decoded value is correct.

```python
with fmsave.open("career.fm", strict=True) as career_save:
    squad = career_save.players()  # raises ReaderCheckError on a failed blocking check
```

When player records share a UID, fmsave warns and returns the players whose UIDs are unique.
References to omitted players stay unresolved. In strict mode the duplicate UID check raises.

A structural failure that prevents a table from being decoded raises `ReaderCheckError` in either
mode. Empty output can be valid: `player_match_stats()` accepts it when every player explicitly
has no stored history. Missing or incomplete histories still fail checks.

An empty optional population has no records to compare. Its integrity checks are marked
unapplied; population warnings remain visible. Job vacancies can be read without a save clock.
They warn that clock validation is unavailable and still check the dates within each record.

## Validation reports

`validate_save` runs the standard readers and collects their outcomes without emitting reader
warnings or raising reader errors.

```python
with fmsave.open("career.fm") as career_save:
    report = fmsave.validate_save(career_save)

for reader in report.readers:
    print(reader.reader, reader.status, reader.record_count)
    # "players" "ok" 124310

status = report.field_status(fmsave.Player, "contract.wage")
```

Weekly contract wages are verified for matching FM27 player layouts. The same field's
baseline status is unconfirmed.

Club uid 0 is valid. A club reference is missing when it is `None`, so use `is not None`
to keep valid references in filters.

A reader's status is `ok` when it returns a table without blocking failures, `failed` when a
blocking check fails, or `error` when another reader error occurs. Advisory failures appear
as warnings in text reports and carry `"advisory": true` in JSON. They leave coverage visible.
Each `ReaderValidation` also carries `gates`, `coverage`, and `anomalies`.

The same report is available from the command line:

```console
fmsave validate career.fm
fmsave validate career.fm --json
```

```text
players: ok (124310 records)
injuries: failed (630 records)
  injury_log_dates = 0.71 expected 0.9..1
game FM26, build 26.1.0+1234567
```

For FM26 and FM27, `ReaderValidation.anomalies` counts rejected sponsorship lists by reason.
The same counts appear under the `sponsorships` reader in the JSON report. A single list can
count under multiple reasons when the reader skips rows for different reasons.
For FM27, `sponsor_lists_with_inferred_dates` counts lists where the default reader swapped
historical dates without an anniversary match. `fmsave validate` flags these lists, and strict
sponsorship exports fail when a list contains inferred dates.
For rows the reader skips, the report says which recovery check failed.

The report contains checks, counts and rates, without names, uids or text from your save. Paste it
into a [GitHub issue](https://github.com/rhiever/fmsave/issues) when a reader misbehaves. Never
post the save itself or a link to one. To share it privately, which is the fastest route to a fix,
email a link to the address on [the maintainer's GitHub profile](https://github.com/rhiever).

The JSON report includes schema numbers for section names fmsave recognizes. For local debugging,
`fmsave info --json` and `Save.info.section_schemas` show the full section inventory.

To diagnose the web app's Staff tab, run `fmsave validate career.fm --staff-candidates --json`,
or pass `include_staff_candidates=True` to `validate_save` in Python. This adds a separate scan
for `Save.staff_candidates()` and reports its status, record count, and column coverage.

## Money and game builds

Money uses the save's stored unit. Wages, values and balances are not converted to the currency
the game displays. Check that unit before interpreting a difference.

`UnknownBuildWarning` means fmsave does not recognize that FM26 build. Readers still run; inspect
their checks before relying on the output. fmsave also issues it for every FM27 save, because
FM27 coverage is partial, and for an FM27 build with no registered layouts it also says that
fmsave tries layouts from registered FM27 builds and warns when it uses a different schema.

When a warning reports a specific layout fallback, its `region`, `source_build`,
`source_schema`, and `save_schema` attributes describe the selection. `fallback_checked`
is true if the reported fallback passed structural checks and false if fmsave is about
to try it. General build and coverage warnings have none of these details.


## FM27 coverage

FM27 build `27.0.0+2486695` reports `known_build` true because it is registered for full
layout coverage. Individual readers can still require a specific schema or manager scope.

Other FM27 builds report `known_build` false and may have layouts for individual readers.
Readers prefer the build's own layout and a matching section schema. If the schema differs,
they try an unambiguous FM27 layout and warn that the fields are unverified. A reader whose
structure does not fit reports the decode failure. The save summary and `game_info` must
still pass their metadata checks for the save to open. Schema-free regions such as the fixture
calendar use their stored markers. An unregistered FM27 hotfix can borrow a stadium layout
from an earlier build in the same minor version when the section schema matches and the
reader confirms the end of the stadium table. Validation shows the source of the borrowed
stadium layout. FM27 readers use FM27 layouts. Other game editions need
their own layouts.

FM27 returns decoded rows with warnings by default. A sponsorship list with an unreadable row
still fails strict validation. When the counted club table confirms the list boundary, the reader
can keep valid sponsorships around a row with unsupported amounts. The validation report lists
failed readers and shows FM27 field statuses. For borrowed match
report layouts it also records the layout build and schema. When a reader can report a failure
reason without including save data, the report includes that reason. On registered builds, it marks the fixture and official
`referee_id` fields verified. Staff age, birth date,
and contract end date are verified. The 21 staff ratings added in 0.10.0 are also
verified against the in-game rating labels. With a matching player database schema, the report marks
player names, club names, ages, birth dates, heights, contract start and end dates, and 7 player
attributes verified. It also verifies weekly contract wages, clause kinds and amounts, and
competition and award bonus amounts. On matching FM27 schemas, the report marks `Player.raw_morale`
and `Player.morale` verified based on comparisons with the Morale indicator in FM27 27.1.1. Codes
without an in-game comparison have the label `unknown`. When the squad planner reader uses a
matching `humans` schema and resolves a ranked player, the report
marks the planner's season and slot verified. It also marks the player UIDs in depth order
verified when the player database schema matches. Global field-status labels describe FM26.

On FM27 27.1.1+2511875, `save.squad_planner(team_id=...)` can select a human manager's
planner in the recognized two-manager layout. It checks both planner owners against
their current contracts. Look up the save's team IDs in `Club.teams`. Validation and the
CLI export use the default planner reader for single-manager careers.

When the loan reader returns rows from a schema-36 transfer section, the validation report
marks submitted loan status and both wage percentages verified on FM27 builds
`27.1.1+2511875`, `27.2.0+2531741`, and `27.2.1+2536568`. It marks both monthly fees verified
on 27.1.1 and 27.2.0. Other layouts may return loan rows with unconfirmed fields.

For FM27 builds `27.1.1+2511875` and `27.2.0+2531741` with a supported club database,
the report marks Corporate Facilities verified when the reader succeeds and returns corporate ratings.

The FM27 report marks monthly income, expenditure, net transfers, and wage bills verified
when the club database schema matches the finance layout. It marks player of the match awards
and saves held, parried, and tipped verified when the player database schema matches and the
season statistics reader validates its section.
With those same checks, the report marks current-season pressures attempted, pressures completed,
and their per-90 rates verified on FM27 builds `27.1.1+2511875` and `27.2.0+2531741`. The report
marks those fields unconfirmed on other FM27 builds. FM27 archived rows leave these counts and rates empty.

The FM27 validation report marks team coach assignments and their checked categories verified
when the training schema matches a layout that supports coach assignments. The report marks
staff UIDs for those coaches verified when the staff schema also matches.

fmsave sets no fixed size limit on a save, for FM26 or FM27, so a large database opens however
big it grows. To refuse a damaged or crafted file before memory is spent, a part of a save
past 64 MiB may decompress to at most 64 times its compressed size, and a whole save to at
most 32 times its file size. Real saves stay far below both: no part over 1 MiB expands more
than about 41 times, and no save more than about 5 times. A save past either bound raises
`CorruptSaveError`, whose message gives the ratio and asks for a report if the game opens it.
Finance rows describe historical snapshots, not current-month live totals; stored money is
not converted to the game's display currency. Match the period and units before comparing.
