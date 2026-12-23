"""Offline simulation incubation preparation and existing read-only checkpoint views."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from adaptive_agent_harness.contracts.simulation_incubation import SimulationIncubationRequest
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.simulation_incubation import (
    SIMULATION_COMMANDS,
    checkpoint_simulation,
    inspect_simulation,
    prepare_simulation_incubation,
    simulation_view,
)
from adaptive_agent_harness.porting.simulation_incubation import prepare_incubation_execution_review


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aah simulation")
    sub = parser.add_subparsers(dest="action", required=True)
    prepare = sub.add_parser(
        "prepare",
        help="Inspect explicit inputs and write a fresh private checkpoint/review; never execute",
    )
    prepare.add_argument("--request", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    view = sub.add_parser(
        "show", help="Read an existing checkpoint without creating or resuming it"
    )
    view.add_argument("--state", type=Path, required=True)
    view.add_argument("--command", choices=SIMULATION_COMMANDS, default="/simulation")
    benchmark = sub.add_parser(
        "prepare-benchmark", help="Prepare one fresh capture/ABBA session review without executing"
    )
    benchmark.add_argument("--state", type=Path, required=True)
    benchmark.add_argument("--output", type=Path, required=True)
    run = sub.add_parser(
        "run-benchmark", help="Execute only with three fresh exact-review approvals"
    )
    run.add_argument("--review", type=Path, required=True)
    run.add_argument("--approvals", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "show":
            result = simulation_view(inspect_simulation(args.state.absolute()), args.command)
        elif args.action == "prepare-benchmark":
            from adaptive_agent_harness.harness._utils import no_symlink_ancestors
            from adaptive_agent_harness.porting.simulation_benchmark import prepare_benchmark_review

            state = inspect_simulation(args.state.absolute())
            output = args.output.absolute()
            if not output.is_relative_to(Path(state.plan.request.project_root) / "artifacts"):
                raise ValueError("SIMULATION_BENCHMARK_OUTPUT_OUTSIDE_ARTIFACTS")
            no_symlink_ancestors(output)
            output.mkdir(mode=0o700)
            review = prepare_benchmark_review(state, output)
            result = {
                "status": review["status"],
                "review": str(output / "execution-approval-request.json"),
                "execution_authority": False,
            }
        elif args.action == "run-benchmark":
            from adaptive_agent_harness.contracts.integration import IntegrationApproval
            from adaptive_agent_harness.orchestration.simulation_benchmark import (
                run_benchmark_session,
            )

            raw, _ = read_regular(
                args.approvals.absolute().parent, args.approvals.name, 65536, reject_hardlinks=True
            )
            approvals = tuple(IntegrationApproval.model_validate(a) for a in json.loads(raw))
            result = run_benchmark_session(args.review.absolute(), approvals)
        else:
            path = args.request.absolute()
            raw, _ = read_regular(path.parent, path.name, 4 * 1024**2, reject_hardlinks=True)
            request = SimulationIncubationRequest.model_validate_json(raw)
            state = prepare_simulation_incubation(request)
            output = args.output.absolute()
            if output.is_relative_to(Path(request.agent.source_root)) or output.is_relative_to(
                Path(request.world_resource_root)
            ):
                raise ValueError("SIMULATION_OUTPUT_MUST_NOT_CHANGE_AGENT_OR_MAP")
            from adaptive_agent_harness.harness._utils import no_symlink_ancestors

            no_symlink_ancestors(output)
            output.mkdir(mode=0o700)
            checkpoint_simulation(state, output / "state.sqlite")
            prepare_incubation_execution_review(state, output / "execution-approval-request.json")
            result = {
                "state": str(output / "state.sqlite"),
                "review": str(output / "execution-approval-request.json"),
                **simulation_view(state, "/simulation"),
            }
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        # Source/credentials are not printed as exception details.
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "error_type": type(error).__name__,
                    "execution_authority": False,
                }
            )
        )
        return 2
