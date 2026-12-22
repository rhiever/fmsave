from __future__ import annotations

import os
import struct
from pathlib import Path
from unittest.mock import patch

import pytest

import fmsave
from fmsave._container import read_section_heads
from fmsave._context import SaveContext
from tests.fixtures.container import SectionFrame, section_body
from tests.test_captaincy import CAPTAIN, VICE, captaincy_path
from tests.test_fm27_experimental import fm27_fragment
from tests.test_player_promises import open_fm27

BUILD = "27.1.1+2511875"
SCHEMAS = {
    "humans": 24,
    "tactics_man": 26,
    "manager_manager": 35,
    "transfer_man": 36,
    "contract_man": 14,
    "edit_session_man": 176,
}
MANAGER_READERS = {
    "captaincy",
    "agent_contract_discussions",
    "pending_contract_renewals",
    "competition_objectives",
}


def _path(
    tmp_path: Path,
    *,
    build: str = BUILD,
    human_count: int | None = 1,
    selector: int = 120,
    tactic_schema: int = 26,
    skip: frozenset[str] = frozenset(),
) -> Path:
    schemas = {**SCHEMAS, "tactics_man": tactic_schema}
    # The payloads are unusable for most actual readers. Availability is preflight only.
    humans = b"" if human_count is None else struct.pack("<HI", human_count, selector)
    sections = tuple(
        SectionFrame(name, section_body(".dat", schema, humans if name == "humans" else b""))
        for name, schema in schemas.items()
        if name not in skip
    )
    return fm27_fragment(tmp_path, build=build, extra_sections=sections)


@pytest.mark.parametrize(
    ("human_count", "status"),
    [(0, "supported"), (1, "supported"), (2, "unsupported_manager_count")],
)
def test_preflight_checks_only_the_manager_prefix(
    tmp_path: Path, human_count: int, status: fmsave.ReaderAvailability
) -> None:
    with open_fm27(_path(tmp_path, human_count=human_count)) as save:
        with (
            patch.object(SaveContext, "section", side_effect=AssertionError("section decoded")),
            patch("fmsave._save.read_section_heads", wraps=read_section_heads) as heads,
        ):
            availability = save.reader_availability()
        assert not save.reader_checks()
    assert heads.call_count == 1
    assert heads.call_args.args[1:] == (("humans",), 14)
    assert availability == {
        "board_requests": "supported",
        "transfer_offers": "supported",
        "loan_offers": "supported",
        **dict.fromkeys(MANAGER_READERS, status),
    }
    assert availability.get("players") is None
    with pytest.raises(TypeError):
        availability["captaincy"] = "supported"  # type: ignore[index]


def test_missing_sections_are_classified_independently(tmp_path: Path) -> None:
    path = _path(tmp_path, skip=frozenset({"contract_man", "transfer_man"}))
    with open_fm27(path) as save:
        availability = save.reader_availability()
    assert availability["pending_contract_renewals"] == "unsupported_layout"
    assert availability["transfer_offers"] == "unsupported_layout"
    assert availability["loan_offers"] == "unsupported_layout"
    assert availability["agent_contract_discussions"] == "supported"


def test_invalid_manager_header_leaves_only_manager_scope_unknown(tmp_path: Path) -> None:
    with open_fm27(_path(tmp_path, human_count=None)) as save:
        availability = save.reader_availability()
    assert all(availability[name] == "unknown_manager_count" for name in MANAGER_READERS)
    assert availability["board_requests"] == availability["transfer_offers"] == "supported"


def test_a_missing_manager_selector_can_produce_an_empty_table(tmp_path: Path) -> None:
    with open_fm27(_path(tmp_path, selector=0xFFFFFFFF)) as save:
        assert save.reader_availability()["captaincy"] == "supported"
        assert not save.captaincy()


def test_hotfix_can_support_objectives_without_supporting_renewals(tmp_path: Path) -> None:
    path = _path(tmp_path, build="27.2.1+2536568", tactic_schema=27, human_count=0)
    with open_fm27(path) as save:
        availability = save.reader_availability()
        assert not save.competition_objectives()
        with pytest.raises(fmsave.UnsupportedGameError):
            save.pending_contract_renewals()
        with pytest.raises(fmsave.UnsupportedGameError):
            save.agent_contract_discussions()
    assert availability["competition_objectives"] == "supported"
    assert availability["captaincy"] == "unsupported_layout"
    assert availability["agent_contract_discussions"] == "unsupported_layout"
    assert availability["pending_contract_renewals"] == "unsupported_layout"


def test_fm26_supports_captaincy_but_has_no_fm27_only_readers(tmp_path: Path) -> None:
    path = captaincy_path(tmp_path, (CAPTAIN, VICE), build="26.3.2+2329565")
    with fmsave.open(path) as save:
        availability = save.reader_availability()
    assert availability["captaincy"] == "supported"
    assert all(
        value == "unsupported_layout" for name, value in availability.items() if name != "captaincy"
    )


def test_changed_file_error_is_preserved_when_checking_manager_scope(tmp_path: Path) -> None:
    path = _path(tmp_path / "first")
    replacement = _path(tmp_path / "second", human_count=2, skip=frozenset({"transfer_man"}))
    assert replacement.stat().st_size != path.stat().st_size
    with open_fm27(path) as save:
        os.replace(replacement, path)
        with pytest.raises(fmsave.SaveChangedError):
            save.reader_availability()


def test_availability_requires_an_open_save(tmp_path: Path) -> None:
    save = open_fm27(_path(tmp_path))
    save.close()
    with pytest.raises(fmsave.SaveClosedError):
        save.reader_availability()
