from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

import fmsave
from fmsave import _checks
from fmsave._checks import GateResult, ReaderValidation
from fmsave.models.suspensions import SuspensionScope
from tests.corpus import test_corpus_readers as corpus_checks

TEAM_READER = "team_match_stats"
TRAILING_WALKS = "match_reports_with_trailing_walks"


@pytest.mark.parametrize(
    ("observed", "recorded", "advisory", "passes"),
    [
        pytest.param(None, None, True, True, id="no-trailing-walks"),
        pytest.param(2, 2, True, True, id="recorded-advisory"),
        pytest.param(2, None, True, False, id="unrecorded-advisory"),
        pytest.param(None, 2, True, False, id="missing-advisory"),
        pytest.param(2, 4, True, False, id="wrong-count"),
        pytest.param(2, 2, False, False, id="blocking-gate"),
    ],
)
def test_the_corpus_requires_the_exact_recorded_trailing_walk_advisory(
    monkeypatch: pytest.MonkeyPatch,
    observed: int | None,
    recorded: int | None,
    advisory: bool,
    passes: bool,
) -> None:
    gates = () if observed is None else (GateResult(TRAILING_WALKS, observed, 0, 0, False, True),)
    if not advisory:
        monkeypatch.setattr(_checks, "_ADVISORY_GATES", frozenset())
    readers = tuple(
        ReaderValidation(reader, "ok", 0, gates, {}, {"reports_with_trailing_walks": observed or 0})
        if reader == TEAM_READER
        else ReaderValidation(reader, "ok", 0, (), {}, {})
        for reader in corpus_checks.EXPECTED_READERS
    )
    baseline = (
        None
        if recorded is None
        else {"readers": {TEAM_READER: {"gates": {TRAILING_WALKS: {"observed": recorded}}}}}
    )
    monkeypatch.setattr(
        corpus_checks.fmsave, "validate_save", lambda _: SimpleNamespace(readers=readers)
    )
    monkeypatch.setattr(corpus_checks, "baseline_for", lambda _: baseline)
    saves = {"example.fm": cast("fmsave.Save", object())}

    if passes:
        corpus_checks.test_validation_reports_every_reader_ok(saves)
    else:
        with pytest.raises(pytest.fail.Exception, match="team match report trailing walks"):
            corpus_checks.test_validation_reports_every_reader_ok(saves)


@pytest.mark.parametrize(
    ("competition_id", "nation_id"),
    [
        pytest.param(None, None, id="no-references"),
        pytest.param(4, None, id="competition-reference"),
        pytest.param(None, 8, id="nation-reference"),
    ],
)
def test_the_corpus_recognizes_a_europe_ban_without_reference_ids(
    competition_id: int | None, nation_id: int | None
) -> None:
    ban = SimpleNamespace(
        scope=SuspensionScope.EUROPE, competition_id=competition_id, nation_id=nation_id
    )
    fake_save = SimpleNamespace(competitions=lambda: (), suspensions=lambda: (ban,))
    saves = {"example.fm": cast("fmsave.Save", fake_save)}

    if competition_id is None and nation_id is None:
        corpus_checks.test_a_ban_on_one_competition_names_a_competition_the_save_holds(saves)
    else:
        with pytest.raises(
            pytest.fail.Exception, match="Europe bans carry no competition or nation"
        ):
            corpus_checks.test_a_ban_on_one_competition_names_a_competition_the_save_holds(saves)
