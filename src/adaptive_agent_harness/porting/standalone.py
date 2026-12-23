"""Generate the actual simulation Harness package and a fresh, non-authorizing review."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest
from adaptive_agent_harness.contracts.px4 import PX4TelemetryState
from adaptive_agent_harness.contracts.px4_simulation import (
    PX4SimulationSession,
    SimulationResourcePolicy,
)
from adaptive_agent_harness.contracts.simulation_incubation import SimulationAgentContract
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.bootstrap import local_profile
from adaptive_agent_harness.orchestration.simulation_incubation import (
    checkpoint_simulation,
    inspect_simulation,
    prepare_simulation_incubation,
    read_bound_json,
)
from adaptive_agent_harness.orchestration.user_incubation import _artifact, _mutate, verify_agent
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.px4 import px4_environment, px4_specification
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def generate_standalone(path: Path, runtime_state: Path, *, host=None):
    def apply(state):
        if state.agent is None or state.hardware is None or state.harness is not None:
            raise ValueError("STANDALONE_REQUIRES_FRESH_REGISTERED_PROJECT")
        a = state.agent
        template = inspect_simulation(runtime_state.absolute()).plan.request
        verify_agent(a)
        if (
            a.origin != "FIXTURE"
            or a.kind != "ROS2"
            or a.entrypoint != "app.py"
            or a.argv != template.agent.argv
            or a.image.reference != template.runtime.image_reference
            or a.input_topics != template.agent.input_topics
            or a.network_required.value is not False
            or template.world_kind != "VERIFIED_DEFAULT"
        ):
            raise ValueError("STANDALONE_VERIFIED_FIXTURE_ONLY")
        prior = read_bound_json(Path(template.phase13_report_path), template.phase13_report_sha256)
        old = PX4SimulationSession.model_validate_json(
            (
                Path(prior["evidence_paths"]["successful_live_receipt"]).parent.parent
                / "session-scope.json"
            ).read_bytes()
        )
        base = (
            Path(state.project_root) / "tests/fixtures/px4_simulation/supervisor.py"
        ).read_bytes()
        tool, _ = read_regular(Path(old.support_root), "gz", 65536, reject_hardlinks=True)
        if (
            hashlib.sha256(base).hexdigest() != old.support_sha256["simulation_supervisor.py"]
            or hashlib.sha256(tool).hexdigest() != old.support_sha256["gz"]
            or a.analysis.source.file_hashes["app.py"] != old.support_sha256["telemetry_reader.py"]
        ):
            raise ValueError("STANDALONE_QUALIFIED_INPUT_CHANGED")
        runtime_source = Path(__file__).parents[1] / "runtime"
        overlay = (runtime_source / "standalone_supervisor.py").read_bytes()
        actual_host = host or local_profile()
        spec, support = px4_specification(
            a.analysis,
            actual_host,
            state.hardware.target,
            template.runtime,
            Path(a.source_root),
            simulation_supervisor=overlay,
        )
        policy = SimulationResourcePolicy()
        binding = {
            "argv": list(a.argv),
            "source_files": a.analysis.source.file_hashes,
            "profile_sha256": content_hash(template.runtime.model_dump(mode="json")),
            "timeout_seconds": 60,
        }
        from adaptive_agent_harness.runtime.standalone_agent_entry import verify_binding

        verify_binding(binding, Path(a.source_root))
        support.update(
            {
                "simulation_supervisor_base.py": base,
                "standalone_agent.py": (runtime_source / "standalone_agent_entry.py").read_bytes(),
                "agent-binding.json": json.dumps(binding, sort_keys=True).encode(),
                "simulation-resource-policy.json": policy.model_dump_json().encode(),
            }
        )
        values = {
            k: v
            for k, v in spec.model_dump().items()
            if k in ContainerHarnessRequest.model_fields
            and k not in ("schema_version", "created_at")
        }
        values.update(
            support_files={k: hashlib.sha256(v).hexdigest() for k, v in support.items()},
            argv=(*spec.argv, "--resource-policy", "/opt/harness/simulation-resource-policy.json"),
        )
        request = ContainerHarnessRequest.model_validate(values)
        root = Path(state.workspace_root)
        packages = root / "packages"
        packages.mkdir(mode=0o700)
        record = PortingManager().onboard_agent(
            Path(a.source_root),
            host=actual_host,
            target=state.hardware.target,
            request=request,
            requirements=a.analysis.requirements,
            output_root=packages,
            agent_id=a.analysis.agent_id,
            support_files=support,
        )
        package = Path(record.package_directory)
        tools = root / "tools"
        tools.mkdir(mode=0o700)
        (tools / "gz").write_bytes(tool)
        (tools / "gz").chmod(0o555)
        tools.chmod(0o555)
        agent = SimulationAgentContract(
            **{
                **template.agent.model_dump(),
                "source_root": a.source_root,
                "agent_id": a.analysis.agent_id,
                "argv": a.argv,
                "requirements": a.analysis.requirements,
                "input_topics": a.input_topics,
                "output_schema": a.output_schema,
            }
        )
        simulation_request = template.model_copy(
            update={
                "project_root": state.project_root,
                "objective": state.objective,
                "agent": agent,
                "host": actual_host,
                "target": state.hardware.target,
                "harness_request": request,
                "standalone_harness": True,
                "benchmark_requested": False,
                "baseline": template.baseline.model_copy(update={"warmups": 0, "repetitions": 1}),
            }
        )
        simulation = prepare_simulation_incubation(simulation_request)
        if content_hash(simulation.plan.specification.model_dump(mode="json")) != content_hash(
            record.specification.model_dump(mode="json")
        ):
            raise ValueError("STANDALONE_GENERATED_SPECIFICATION_CHANGED")
        # Semantic re-analysis must agree; execution uses the exact serialized
        # package specification, retaining its original provenance timestamps.
        simulation = simulation.model_copy(
            update={
                "plan": simulation.plan.model_copy(update={"specification": record.specification})
            }
        )
        if simulation.plan.blockers:
            raise ValueError("STANDALONE_PLAN_BLOCKED")
        output = root / "simulation"
        output.mkdir(mode=0o700)
        checkpoint_simulation(simulation, output / "state.sqlite")
        scope = PX4SimulationSession(
            session_id=uuid4(),
            run_id=uuid4(),
            project_root=state.project_root,
            execution_root=str(output / "execution"),
            support_root=str(package / "harness"),
            profile=template.runtime,
            specification=record.specification,
            support_sha256=request.support_files,
            implementation_sha256=implementation_hash(),
            acceptance_receipt_path=template.acceptance_receipt_path,
            acceptance_receipt_sha256=template.acceptance_receipt_sha256,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
            minimum_available_bytes=2 * 1024**3,
            resource_policy=policy,
            px4_tmpfs=True,
            standalone_support=True,
        )
        publish_private_json(output / "session-scope.json", scope.model_dump(mode="json"))
        with SQLiteHarnessStateStore(output / "session.sqlite") as store:
            store.save(
                PX4TelemetryState(
                    session_id=scope.session_id,
                    profile=scope.profile,
                    source_sha256=record.agent.source.content_sha256,
                ),
                operation="CHECKPOINT",
            )
        state = _artifact(
            state.model_copy(update={"harness": record}),
            "harness-binding.json",
            record.model_dump(mode="json"),
        )
        from adaptive_agent_harness.runtime.standalone import StandaloneDockerCLI

        record_data = {
            "status": "REQUESTED",
            "operation": "STANDALONE_GENERATED_HARNESS_LIVE",
            "execution_authority": False,
            "created_at": datetime.now(UTC).isoformat(),
            "expires_at": scope.expires_at.isoformat(),
            "project_root": state.project_root,
            "output_root": str(root),
            "implementation_sha256": implementation_hash(),
            "registration_path": str(root / "harness-binding.json"),
            "registration_sha256": state.artifacts["harness-binding.json"],
            "scope_path": str(output / "session-scope.json"),
            "scope_sha256": content_hash(scope.model_dump(mode="json")),
            "simulation_state": str(output / "state.sqlite"),
            "project_state": str(root / "state.sqlite"),
            "tools_root": str(tools),
            "tool_sha256": hashlib.sha256(tool).hexdigest(),
            "budget": {
                "max_runs": 1,
                "max_session_seconds": 900,
                "max_concurrent": 1,
                "container_seconds": 150,
                "cpu_cores": 2,
                "ram_bytes": 3 * 1024**3,
                "pids": 128,
                "network": "none",
                "cleanup_seconds": 5,
            },
            "required_actions": ["SESSION_OPEN", "EXECUTE_AGENT", "TERMINATE_AGENT"],
            "image_id": scope.profile.local_runtime.image_id,
            "same_generated_harness_required": True,
            "scope_note": "Generated Harness container orchestrates simulation and packaged Agent; quota shared, not a separate Agent cgroup",
            "first_unexpected_failure": "STOP_AND_SETTLE_NO_RETRY",
            "image_builds": 0,
            "external_downloads": False,
            "api_cost_usd": 0,
            "hardware_control": False,
            "Phase6A": "BLOCKED / INCONCLUSIVE",
        }
        cli = StandaloneDockerCLI(scope, record_data)
        record_data["exact_create_argv"] = cli.create_arguments(
            cli.name,
            scope.profile.local_runtime.image_id,
            scope.specification,
            px4_environment(scope.profile),
        )
        review_path = output / "execution-approval-request.json"
        publish_private_json(review_path, record_data)
        state = state.model_copy(
            update={
                "simulation_state_path": str(output / "state.sqlite"),
                "simulation_review_path": str(review_path),
                "world": simulation.plan.world,
                "world_origin": "VERIFIED_DEFAULT",
            }
        )
        return _artifact(
            state,
            "standalone-generation.json",
            {
                "same_specification": True,
                "harness_id": str(record.context.harness_id),
                "review_sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
                "package_sha256": record.context.package_sha256,
                "tool_sha256": record_data["tool_sha256"],
                "actual_runs": 0,
                "resources_enforced": False,
            },
        )

    return _mutate(path, "GENERATE_STANDALONE_HARNESS", apply)
