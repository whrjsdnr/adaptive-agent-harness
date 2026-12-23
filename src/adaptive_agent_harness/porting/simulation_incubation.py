"""Prepare one non-authorizing integration review from a revalidated Phase14 plan."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.px4 import PX4TelemetryState
from adaptive_agent_harness.contracts.px4_simulation import (
    PX4SimulationSession,
    SimulationResourcePolicy,
)
from adaptive_agent_harness.contracts.simulation_incubation import SimulationIncubationState
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.simulation_incubation import (
    prepare_simulation_incubation,
    read_bound_json,
)
from adaptive_agent_harness.porting.px4 import px4_environment, px4_specification
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.px4_simulation import (
    PX4SimulationDockerCLI,
    simulation_requests,
)
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def prepare_fixture_scopes(
    state: SimulationIncubationState, output: Path
) -> tuple[list[dict], list[str]]:
    """Materialize exact existing Fixture runtime overlays; never manufacture user support."""
    request = state.plan.request
    if request.standalone_harness:
        return [], ["STANDALONE_GENERATED_HARNESS_REVIEW_REQUIRED"]
    if request.agent.origin != "FIXTURE" or request.world_kind != "VERIFIED_DEFAULT":
        return [], ["USER_AGENT_OR_WORLD_EXECUTOR_BINDING_REQUIRED"]
    prior = read_bound_json(Path(request.phase13_report_path), request.phase13_report_sha256)
    receipt_path = prior.get("evidence_paths", {}).get("successful_live_receipt")
    if not receipt_path:
        return [], ["PHASE13_SUPPORT_BINDING_REQUIRED"]
    old_root = Path(receipt_path).parent.parent
    old_scope = PX4SimulationSession.model_validate_json(
        (old_root / "session-scope.json").read_bytes()
    )
    old_support = Path(old_scope.support_root)
    helper, _ = read_regular(old_support, "gz", 65536, reject_hardlinks=True)
    reader, _ = read_regular(
        Path(request.agent.source_root), request.agent.entrypoint, 65536, reject_hardlinks=True
    )
    if hashlib.sha256(helper).hexdigest() != old_scope.support_sha256.get("gz") or hashlib.sha256(
        reader
    ).hexdigest() != old_scope.support_sha256.get("telemetry_reader.py"):
        return [], ["VALIDATED_FIXTURE_OVERLAY_CHANGED"]
    supervisor = (
        Path(request.project_root) / "tests/fixtures/px4_simulation/supervisor.py"
    ).read_bytes()
    if (
        hashlib.sha256(supervisor).hexdigest()
        != old_scope.support_sha256["simulation_supervisor.py"]
    ):
        return [], ["SIMULATION_SUPERVISOR_REVIEW_REQUIRED"]
    attempts = []
    for index in range(request.baseline.warmups + request.baseline.repetitions):
        root = output / f"baseline-{index + 1:02d}"
        root.mkdir(mode=0o700)
        profile = request.runtime.model_copy(update={"workload_id": uuid4()})
        spec, support = px4_specification(
            state.plan.agent,
            request.host,
            request.target,
            profile,
            Path(request.agent.source_root),
            simulation_supervisor=supervisor,
        )
        resource = SimulationResourcePolicy()
        support.update(
            {
                "gz": helper,
                "telemetry_reader.py": reader,
                "simulation-resource-policy.json": resource.model_dump_json().encode(),
            }
        )
        hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in support.items()}
        spec = spec.model_copy(
            update={
                "support_files": hashes,
                "argv": (
                    *spec.argv,
                    "--resource-policy",
                    "/opt/harness/simulation-resource-policy.json",
                ),
            }
        )
        support_root = root / "support"
        support_root.mkdir(mode=0o700)
        for name, raw in support.items():
            (support_root / name).write_bytes(raw)
            (support_root / name).chmod(0o555 if name == "gz" else 0o444)
        support_root.chmod(0o555)
        scope = PX4SimulationSession(
            session_id=uuid4(),
            run_id=uuid4(),
            project_root=request.project_root,
            execution_root=str(root / "execution"),
            support_root=str(support_root),
            profile=profile,
            specification=spec,
            support_sha256=hashes,
            implementation_sha256=implementation_hash(),
            acceptance_receipt_path=request.acceptance_receipt_path,
            acceptance_receipt_sha256=request.acceptance_receipt_sha256,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            minimum_available_bytes=2 * 1024**3,
            resource_policy=resource,
            px4_tmpfs=True,
        )
        with SQLiteHarnessStateStore(root / "session.sqlite") as store:
            store.save(
                PX4TelemetryState(
                    session_id=scope.session_id,
                    profile=profile,
                    source_sha256=spec.agent_source_sha256,
                ),
                operation="CHECKPOINT",
            )
        publish_private_json(root / "session-scope.json", scope.model_dump(mode="json"))
        cli = PX4SimulationDockerCLI(scope)
        execute, cleanup = simulation_requests(scope)
        attempts.append(
            {
                "run_id": str(scope.run_id),
                "scope_path": str(root / "session-scope.json"),
                "scope_sha256": content_hash(scope.model_dump(mode="json")),
                "exact_create_argv": cli.create_arguments(
                    cli.name, profile.local_runtime.image_id, spec, px4_environment(profile)
                ),
                "environment": px4_environment(profile),
                "execute_request": execute,
                "cleanup_request": cleanup,
                "warmup": index < request.baseline.warmups,
                "input_origin": "EXISTING_VERIFIED_TELEMETRY_FIXTURE",
                "agent_source_sha256": state.plan.agent.source.content_sha256,
                "scenario_world_sha256": state.plan.world_sha256,
                "benchmark_verdict": "REQUIRES_AGENT_PROCESSING_AND_FINAL_RESOURCE_EVIDENCE; telemetry alone is insufficient",
            }
        )
    return attempts, []


def prepare_incubation_execution_review(state: SimulationIncubationState, output: Path) -> dict:
    """No Authority, grants, Docker or active-run markers are created."""
    fresh = prepare_simulation_incubation(state.plan.request)
    if (
        fresh.plan.world_sha256 != state.plan.world_sha256
        or fresh.plan.agent.source.content_sha256 != state.plan.agent.source.content_sha256
        or fresh.plan.agent.source.file_hashes != state.plan.agent.source.file_hashes
    ):
        raise ValueError("SIMULATION_INPUT_CHANGED_SINCE_PREPARATION")
    plan = state.plan
    attempts, execution_blockers = prepare_fixture_scopes(state, output.parent)
    blockers = [*plan.blockers, *execution_blockers]
    review = {
        "schema": "simulation-agent-incubation-review-v1",
        "status": "BLOCKED" if blockers else "REQUESTED",
        "created_at": datetime.now(UTC).isoformat(),
        "expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
        "execution_authority": False,
        "actual_runs": 0,
        "existing_phase13_session_reused": False,
        "plan": plan.model_dump(mode="json"),
        "plan_sha256": content_hash(plan.model_dump(mode="json")),
        "implementation_sha256": implementation_hash(),
        "required_actions": ["SESSION_OPEN", "EXECUTE_AGENT", "TERMINATE_AGENT"],
        "budget": {
            "max_runs": len(attempts),
            "max_session_seconds": 900,
            "max_concurrent": 1,
            "container_seconds": 150,
            "cpu_cores": 2,
            "ram_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
            "external_downloads": False,
            "api_cost_usd": 0,
            "image_builds": 0,
            "cleanup_seconds": 5,
        },
        "baseline": plan.request.baseline.model_dump(mode="json"),
        "conditional_adaptation": {
            "execution_granted_by_this_review": False,
            "allowed_only_after": "Existing measured-baseline planner and strict evaluator",
            "agent_code_changes": False,
            "cpu_affinity_workers_ram_queue_batch_schedule": "Harness-level only, within budget and declared interface",
            "unknown_final_cpu_or_lifetime_memory": "HOLD; do not dispatch candidates without comparable measured evidence",
            "automatic_operational_adoption": False,
        },
        "read_only_agent_topics": plan.request.agent.input_topics,
        "input_origin": {"agent": plan.request.agent.origin, "world": plan.request.world_kind},
        "forbidden": [
            "arming",
            "offboard",
            "motor control",
            "physical hardware",
            "Agent code modification",
            "map synthesis/edit",
            "foreign Docker resources",
            "APT/download/build/image mutation",
            "Git stage/commit/push",
        ],
        "blockers": blockers,
        "fixture_baseline_attempts": attempts,
        "candidate_attempts": [],
        "execution_requirements": [
            "New explicit review/session authorization before dispatch",
            "Bind every command, mount, input, resource policy and output to fresh per-attempt grants",
            "Revalidate image digest, host pressure, source/world hashes and owned-resource identity",
            "Use existing Simulation Adapter, Host Runner, Collector and SQLite boundaries; no TUI dispatch",
            "Record final Agent CPU and lifetime RSS+Swap, fixed-input provenance and functional equivalence before adopting any candidate",
        ],
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    publish_private_json(output, review)
    return review
