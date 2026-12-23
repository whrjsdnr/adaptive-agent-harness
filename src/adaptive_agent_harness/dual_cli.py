"""Unified local front door. State-changing execution remains explicitly reviewed."""

import json
import re
import sys
from pathlib import Path

from adaptive_agent_harness.cli import _Parser
from adaptive_agent_harness.contracts.harness import reject_credentials
from adaptive_agent_harness.contracts.operating import AgentPreparation
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.orchestration.bootstrap import (
    analyze,
    doctor,
    generate,
    initialize,
    load_profile,
)
from adaptive_agent_harness.platform_cli import _load


def main(values: list[str]) -> int:
    parser = _Parser(prog="aah")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in (
        "init",
        "doctor",
        "agent",
        "harness",
        "incubate",
        "results",
        "incubation",
        "preflight",
    ):
        p = sub.add_parser(command)
        p.add_argument("--root", default=".aah")
        p.add_argument("--json", action="store_true")
        if command == "init":
            p.add_argument("--mode", choices=("personal", "server"), required=True)
            p.add_argument("--cpu", type=float, default=1)
            p.add_argument("--ram-mib", type=int, default=128)
            p.add_argument("--max-concurrent", type=int, default=1)
            p.add_argument("--configuration", help="Explicit core policy JSON; no execution grant")
        elif command == "doctor":
            p.add_argument("--probe-docker", action="store_true")
            p.add_argument("--probe-tools", action="store_true")
            p.add_argument("--project", help="Optional source/lock static verification")
        elif command == "preflight":
            p.add_argument("--probe-tools", action="store_true")
            p.add_argument("--project", default=".")
            p.add_argument("--review")
            p.add_argument("--approved-sha256")
        elif command == "agent":
            p.add_argument("operation", choices=("analyze",))
            p.add_argument("source")
        elif command == "harness":
            p.add_argument("operation", choices=("generate",))
            p.add_argument("--agent", required=True)
            p.add_argument("--target", choices=("local",), default="local")
            p.add_argument(
                "--input",
                required=True,
                help="AgentPreparation JSON: exact image/entrypoint/resources",
            )
        elif command == "incubation":
            p.add_argument("operation", choices=("results", "candidates"))
            p.add_argument("--registration")
            p.add_argument("--run-id", action="append", default=[])
            p.add_argument("--latency-threshold", type=float)
            p.add_argument("--docker-sha256")
            p.add_argument("--image-id")
        elif command == "incubate":
            p.add_argument("--agent")
            p.add_argument("--target", choices=("local",), default="local")
            p.add_argument("--input")
            p.add_argument("--review")
            p.add_argument("--baseline-plan")
            p.add_argument("--docker-sha256")
            p.add_argument("--image-id")
            p.add_argument("--approved-sha256")
            p.add_argument("--execute-approved", action="store_true")
    try:
        args = parser.parse_args(values)
        root = Path(args.root).absolute()
        if args.command == "init":
            from adaptive_agent_harness.contracts.integration import PlatformConfiguration

            result = initialize(
                root,
                args.mode.upper(),
                ResourceLimits(cpu_cores=args.cpu, ram_bytes=args.ram_mib * 1024**2),
                max_concurrent=args.max_concurrent,
                configuration=_load(args.configuration, PlatformConfiguration)
                if args.configuration
                else None,
            )
            output = {
                "status": "INITIALIZED",
                "profile": result.model_dump(mode="json"),
                "execution": "NOT_STARTED",
                "next": "aah doctor",
            }
        elif args.command == "doctor":
            output = doctor(root, probe_docker=args.probe_docker)
            from adaptive_agent_harness.orchestration.readiness import (
                deployment_audit,
                runtime_capability,
                tooling_status,
            )

            output["tooling"] = tooling_status(query_uv=args.probe_tools)
            output["runtime_capability"] = runtime_capability(
                query_daemon=args.probe_docker
            ).model_dump(mode="json")
            if args.project:
                output["deployment"] = deployment_audit(Path(args.project))
                if output["deployment"]["errors"]:
                    output["status"] = "BLOCKED"
                    output["blockers"].extend(output["deployment"]["errors"])
        elif args.command == "preflight":
            from adaptive_agent_harness.orchestration.readiness import personal_preflight

            output = personal_preflight(
                root,
                Path(args.project),
                Path(args.review) if args.review else None,
                args.approved_sha256,
                probe_tools=args.probe_tools,
            ).model_dump(mode="json")
        elif args.command == "agent":
            agent = analyze(Path(args.source))
            output = {
                "agent": agent.model_dump(mode="json"),
                "verification": "STATIC_VERIFIED",
                "execution": "NOT_STARTED",
            }
        elif args.command == "incubation" and args.operation == "candidates":
            from uuid import UUID

            from adaptive_agent_harness.contracts.integration import OnboardedAgent
            from adaptive_agent_harness.contracts.optimization import (
                ComparisonPolicy,
                ExperimentBudget,
            )
            from adaptive_agent_harness.orchestration.personal_incubation import (
                prepare_candidate_review,
            )

            if not all(
                (
                    args.registration,
                    args.run_id,
                    args.latency_threshold,
                    args.docker_sha256,
                    args.image_id,
                )
            ):
                raise ValueError("MEASURED_BASELINE_AND_CANDIDATE_POLICY_REQUIRED")
            path, review = prepare_candidate_review(
                root,
                _load(args.registration, OnboardedAgent),
                tuple(UUID(value) for value in args.run_id),
                docker_sha256=args.docker_sha256,
                image_id=args.image_id,
                policy=ComparisonPolicy(),
                budget=ExperimentBudget(max_runs=4, max_total_seconds=360),
                max_latency_seconds=args.latency_threshold,
            )
            output = {
                "review": str(path),
                "status": review["status"],
                "blockers": review["blockers"],
                "execution": "NOT_STARTED",
            }
        elif args.command in ("results", "incubation", "preflight"):
            load_profile(root)
            from adaptive_agent_harness.cli import main as query

            return query(
                [
                    "benchmark",
                    "list",
                    "--db",
                    str(root / "state.sqlite"),
                    *(["--json"] if args.json else []),
                ]
            )
        elif args.command == "incubate" and args.execute_approved:
            if not args.review or not args.approved_sha256:
                raise ValueError("EXACT_REVIEW_REQUIRED")
            from adaptive_agent_harness.orchestration.personal_incubation import execute_review

            output = execute_review(root, Path(args.review), args.approved_sha256)
        else:
            if not args.agent or not args.input:
                raise ValueError("AGENT_PREPARATION_REQUIRED")
            preparation = _load(args.input, AgentPreparation)
            record, portable = generate(root, Path(args.agent), preparation)
            review_result = None
            if args.command == "incubate" and args.baseline_plan:
                from adaptive_agent_harness.contracts.runtime import BaselinePlan
                from adaptive_agent_harness.orchestration.personal_incubation import prepare_review

                if not args.docker_sha256 or not args.image_id:
                    raise ValueError("EXACT_TOOL_IMAGE_REQUIRED")
                path, review = prepare_review(
                    root,
                    record,
                    _load(args.baseline_plan, BaselinePlan),
                    docker_sha256=args.docker_sha256,
                    image_id=args.image_id,
                )
                review_result = {
                    "path": str(path),
                    "status": review["status"],
                    "blockers": review["blockers"],
                }
            output = {
                "review": review_result,
                "harness_id": str(record.context.harness_id),
                "package": record.package_directory,
                "verification": "STATIC_VERIFIED",
                "environment": record.environment.model_dump(mode="json"),
                "portable": portable.model_dump(mode="json"),
                "blockers": record.blockers,
                "next": "prepare_review with a functional BaselinePlan and exact local image/tool hashes",
                "execution": "NOT_STARTED",
            }
        payload = json.dumps(output, ensure_ascii=False, indent=2)
        reject_credentials(payload)
        print(payload)
        return 2 if output.get("status") == "BLOCKED" else 0
    except (ValueError, OSError, KeyError, RuntimeError) as error:
        # Never echo arbitrary source, config values or credentials in exception text.
        print(
            json.dumps(
                {
                    "error": "OPERATION_BLOCKED",
                    "code": str(error)
                    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,80}", str(error))
                    else "INVALID_INPUT_PATH_PERMISSION_OR_SCHEMA",
                    "action": "Check private root, exact preparation, policy and approvals; no automatic retry.",
                }
            ),
            file=sys.stderr,
        )
        return 2
