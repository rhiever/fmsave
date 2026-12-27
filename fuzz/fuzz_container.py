"""Fuzz fmsave's container, metadata and record readers with atheris.

Each input is written to a temporary file, which is opened and then read by every Save
reader. fmsave's own errors are expected on damaged input; any other exception is a crash.
`run_one_input` and `seed_inputs` work without atheris, so tests can call them. See
fuzz/README.md for how to run the fuzzer.
"""

from __future__ import annotations

import sys
import tempfile
import warnings
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TOTAL_DECOMPRESSED_CAP = 16 * 1024 * 1024
FRAME_DECOMPRESSED_CAP = 4 * 1024 * 1024
READER_NAMES = (
    "reader_availability",
    "clubs",
    "players",
    "contracts",
    "suspensions",
    "managed_clubs",
    "board_requests",
    "competition_objectives",
    "player_promises",
    "agent_contract_discussions",
    "pending_contract_renewals",
    "stages",
    "competitions",
    "nations",
    "fixtures",
    "officials",
    "stadiums",
    "transfer_windows",
    "transfer_offers",
    "loan_offers",
    "injury_types",
    "injuries",
    "affiliates",
    "job_vacancies",
    "league_tables",
    "competition_rules",
    "player_match_stats",
    "team_match_stats",
    "player_season_stats",
    "player_season_history",
    "finances",
    "sponsorships",
    "facilities",
    "staff",
    "staff_lists",
    "staff_candidates",
    "tactics",
    "captaincy",
    "squad_planner",
    "set_pieces",
    "selections",
    "training",
    "mentoring",
    "experimental_span",
)


def seed_inputs() -> list[bytes]:
    """Starting inputs, built only by the test fixture builders."""
    from tests.fixtures.career import career_fragment
    from tests.fixtures.container import build_container_fragment

    seeds = [
        build_container_fragment().content,
        career_fragment().content,
        career_fragment(duplicate_club_name=True).content,
        career_fragment(manager_between_jobs=True).content,
    ]
    from tests.test_agent_contract_discussions import career as discussion_path
    from tests.test_agent_contract_discussions import discussion_record
    from tests.test_board_requests import (
        OBJECTIVE_BUILD,
        club_block,
        competition_goal,
        request,
        requests_path,
    )
    from tests.test_captaincy import CAPTAIN, VICE, captaincy_path
    from tests.test_fm27_span_integration import span_fragment
    from tests.test_pending_contract_renewals import career as pending_renewal_path
    from tests.test_pending_contract_renewals import marker as pending_renewal_marker
    from tests.test_pending_contract_renewals import terms as pending_renewal_terms
    from tests.test_player_promises import interaction_body, promise_row, promises_path
    from tests.test_player_retirements import career as retirement_path
    from tests.test_player_retirements import counted, row

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        seeds.append(span_fragment(root).read_bytes())
        seeds.append(captaincy_path(root, (CAPTAIN, VICE)).read_bytes())
        board = club_block(request(3014), goals=(competition_goal(2565, extended=True),))
        seeds.append(requests_path(root, board, build=OBJECTIVE_BUILD).read_bytes())
        seeds.append(promises_path(root, interaction_body(promise_row())).read_bytes())
        seeds.append(discussion_path(root, discussion_record()).read_bytes())
        seeds.append(
            pending_renewal_path(
                root, (pending_renewal_marker(),), (pending_renewal_terms(),) * 3
            ).read_bytes()
        )
        seeds.append(retirement_path(root, bytes(12) + counted(row()) + counted()).read_bytes())
    return seeds


def run_one_input(data: bytes) -> None:
    """Read `data` as a save with every reader; only fmsave.FmsaveError is swallowed.

    fmsave is imported here, not at module level, so the fuzzer can instrument it first.
    """
    import fmsave
    from fmsave._container import ContainerLimits, read_index
    from fmsave._version import read_save_metadata

    limits = ContainerLimits(
        total_decompressed_cap=TOTAL_DECOMPRESSED_CAP, frame_decompressed_cap=FRAME_DECOMPRESSED_CAP
    )
    with tempfile.TemporaryDirectory() as temporary_folder:
        input_path = Path(temporary_folder) / "input.bin"
        input_path.write_bytes(data)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", fmsave.UnknownBuildWarning)
            try:
                container_index = read_index(input_path, limits)
                save_info, simulation_date = read_save_metadata(container_index)
            except fmsave.FmsaveError:
                return
            with fmsave.Save(
                container_index,
                save_info,
                strict=save_info.game == "FM27",
                _simulation_date=simulation_date,
            ) as career_save:
                repr(career_save.info)
                for reader_name in READER_NAMES:
                    try:
                        result = getattr(career_save, reader_name)()
                        if reader_name == "experimental_span":
                            len(result.fixtures)
                            len(result.rules)
                        else:
                            len(result)
                    except fmsave.FmsaveError:
                        pass
                    career_save.reader_check(reader_name)
                career_save.reader_checks()


def main() -> None:
    import atheris  # pyright: ignore[reportMissingImports]

    sys.path.insert(0, str(REPOSITORY_ROOT))
    with atheris.instrument_imports():  # pyright: ignore[reportUnknownMemberType]
        import fmsave  # noqa: F401  # pyright: ignore[reportUnusedImport]

    arguments = list(sys.argv)
    inputs = [argument for argument in arguments[1:] if not argument.startswith("-")]
    if all(Path(argument).is_dir() for argument in inputs):
        # libFuzzer writes new inputs to the first folder given, so the seeds go last.
        # Individual input files (such as a crash to replay) run on their own.
        seed_folder = Path(tempfile.mkdtemp(prefix="fmsave-fuzz-seeds-"))
        for seed_number, seed in enumerate(seed_inputs()):
            (seed_folder / f"seed-{seed_number}").write_bytes(seed)
        arguments.append(str(seed_folder))
    atheris.Setup(arguments, run_one_input)  # pyright: ignore[reportUnknownMemberType]
    atheris.Fuzz()  # pyright: ignore[reportUnknownMemberType]


if __name__ == "__main__":
    main()
