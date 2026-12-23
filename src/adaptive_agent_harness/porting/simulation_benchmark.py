"""Materialize one exact conditional capture/replay review; never issue grants."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.benchmark.paired import schedule
from adaptive_agent_harness.benchmark.simulation_paired import simulation_measurement_hash
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest, ContainerPlacement
from adaptive_agent_harness.contracts.px4 import PX4TelemetryState
from adaptive_agent_harness.contracts.px4_simulation import (
    PX4SimulationSession,
    SimulationResourcePolicy,
)
from adaptive_agent_harness.contracts.simulation_benchmark import (
    SimulationBenchmarkPlan,
    SimulationBenchmarkTrial,
)
from adaptive_agent_harness.contracts.simulation_incubation import SimulationIncubationState
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.simulation_incubation import checkpoint_simulation
from adaptive_agent_harness.orchestration.simulation_live import inspect_fixture_live
from adaptive_agent_harness.porting.px4 import px4_environment, px4_specification
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.px4_simulation import PX4SimulationDockerCLI
from adaptive_agent_harness.runtime.simulation_benchmark_replay import replay_arguments
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def prepare_benchmark_review(state: SimulationIncubationState, output: Path) -> dict:
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    if (
        not output.is_absolute()
        or not output.is_relative_to(Path(state.plan.request.project_root) / "artifacts")
        or any(output.iterdir())
    ):
        raise ValueError("SIMULATION_BENCHMARK_FRESH_PRIVATE_OUTPUT_REQUIRED")
    no_symlink_ancestors(output)
    if (
        not state.live_runs
        or state.plan.request.agent.origin != "FIXTURE"
        or state.plan.request.world_kind != "VERIFIED_DEFAULT"
    ):
        raise ValueError("SIMULATION_BENCHMARK_REQUIRES_VERIFIED_FIXTURE_DEFAULT")
    for ref in state.live_runs:
        inspect_fixture_live(state, ref)
    q = state.plan.request
    fixture = Path(q.agent.source_root)
    root_source = Path(__file__).parents[1]
    worker = (root_source / "runtime/simulation_benchmark_entry.py").read_bytes()
    overlay = (root_source / "runtime/simulation_benchmark_supervisor.py").read_bytes()
    fixture_sha = hashlib.sha256((fixture / "app.py").read_bytes()).hexdigest()
    plan = SimulationBenchmarkPlan(
        fixture_sha256=fixture_sha,
        image_id=q.runtime.local_runtime.image_id,
        measurement_sha256=simulation_measurement_hash(),
    )
    capture = output / "capture"
    capture.mkdir(mode=0o700)
    support_root = capture / "support"
    support_root.mkdir(mode=0o700)
    old = PX4SimulationSession.model_validate_json(
        Path(state.live_runs[-1].scope_path).read_bytes()
    )
    from adaptive_agent_harness.harness._utils import read_regular
    from adaptive_agent_harness.runtime.px4_simulation import verify_support

    verify_support(old)
    for name, digest in old.specification.source_files.items():
        raw, _ = read_regular(fixture, name, 65536, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("SIMULATION_BENCHMARK_FIXTURE_CHANGED")
    original_supervisor = (fixture.parent / "px4_simulation/supervisor.py").read_bytes()
    if (
        hashlib.sha256(original_supervisor).hexdigest()
        != old.support_sha256["simulation_supervisor.py"]
    ):
        raise ValueError("SIMULATION_BENCHMARK_SUPERVISOR_CHANGED")
    profile = q.runtime.model_copy(update={"workload_id": uuid4()})
    spec, support = px4_specification(
        state.plan.agent, q.host, q.target, profile, fixture, simulation_supervisor=overlay
    )
    resource = SimulationResourcePolicy()
    support.update(
        {
            "gz": (Path(old.support_root) / "gz").read_bytes(),
            "telemetry_reader.py": worker,
            "original_agent.py": (fixture / "app.py").read_bytes(),
            "simulation_supervisor_base.py": (
                fixture.parent / "px4_simulation/supervisor.py"
            ).read_bytes(),
            "simulation-resource-policy.json": resource.model_dump_json().encode(),
            "benchmark-config.json": json.dumps(
                {
                    "mode": "capture",
                    "fixture_sha256": fixture_sha,
                    "affinity": [0, 1],
                    "input_sha256": None,
                },
                sort_keys=True,
            ).encode(),
        }
    )
    hashes = {n: hashlib.sha256(raw).hexdigest() for n, raw in support.items()}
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
    for n, raw in support.items():
        (support_root / n).write_bytes(raw)
        (support_root / n).chmod(0o555 if n == "gz" else 0o444)
    support_root.chmod(0o555)
    scope = PX4SimulationSession(
        benchmark_support=True,
        session_id=uuid4(),
        run_id=uuid4(),
        project_root=q.project_root,
        execution_root=str(capture / "execution"),
        support_root=str(support_root),
        profile=profile,
        specification=spec,
        support_sha256=hashes,
        implementation_sha256=implementation_hash(),
        acceptance_receipt_path=q.acceptance_receipt_path,
        acceptance_receipt_sha256=q.acceptance_receipt_sha256,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
        minimum_available_bytes=2 * 1024**3,
        resource_policy=resource,
        px4_tmpfs=True,
    )
    publish_private_json(capture / "session-scope.json", scope.model_dump(mode="json"))
    with SQLiteHarnessStateStore(capture / "session.sqlite") as store:
        store.save(
            PX4TelemetryState(
                session_id=scope.session_id, profile=profile, source_sha256=spec.agent_source_sha256
            ),
            operation="CHECKPOINT",
        )
    (output / "input").mkdir(mode=0o700)
    configs = {}
    specs = {}
    for arm, ram in (("A", plan.baseline_ram_bytes), ("B", plan.adapted_ram_bytes)):
        arm_root = output / f"replay-{arm}"
        arm_root.mkdir(mode=0o700)
        (arm_root / "telemetry_reader.py").write_bytes(worker)
        (arm_root / "telemetry_reader.py").chmod(0o444)
        (arm_root / "original_agent.py").write_bytes((fixture / "app.py").read_bytes())
        (arm_root / "original_agent.py").chmod(0o444)
        recipe = {
            "mode": "replay",
            "fixture_sha256": fixture_sha,
            "affinity": [0, 1],
            "input_sha256": "SHA256_OF_VALIDATED_CAPTURE_OUTPUT_ONLY",
        }
        publish_private_json(arm_root / "benchmark-config.recipe.json", recipe)
        request = ContainerHarnessRequest.model_validate(
            {
                **q.harness_request.model_dump(mode="json"),
                "argv": ["/usr/bin/python3", "-B", "-u", "/opt/harness/telemetry_reader.py"],
                "placement": ContainerPlacement(
                    cpu_affinity=(0, 1), scratch_bytes=64 * 1024**2
                ).model_dump(mode="json"),
                "working_directory": known("/work", "Fixed private replay scratch").model_dump(
                    mode="json"
                ),
                "resource_limits": {
                    **q.harness_request.resource_limits.model_dump(mode="json"),
                    "ram_bytes": ram,
                },
                "support_files": {
                    k: hashes[k] for k in ("telemetry_reader.py", "original_agent.py")
                },
                "version": "r1-" + arm,
                "parent_harness_id": str(specs["A"].harness_id) if arm == "B" else None,
            }
        )
        generated = HarnessSpecificationGenerator().generate(
            state.plan.agent, q.target, q.host, state.plan.specification.compatibility, request
        )
        if generated.compatibility.verdict.value != "FIT":
            raise ValueError("SIMULATION_BENCHMARK_CORE_NOT_FIT")
        specs[arm] = generated
        publish_private_json(arm_root / "harness.json", generated.model_dump(mode="json"))
        configs[arm] = recipe
    attempts = []
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "HOME": "/work",
        "TMPDIR": "/work",
        "PYTHONHASHSEED": "0",
    }
    for order, (arm, block, warmup) in enumerate(schedule(5)):
        run_id = uuid4()
        name = "aah-r1-" + str(run_id)
        args = replay_arguments(
            name,
            plan.image_id,
            specs[arm],
            env,
            fixture_root=fixture,
            support_root=output / f"replay-{arm}",
            input_root=output / "input",
            session_id=str(plan.plan_id),
        )
        attempts.append(
            {
                "order": order,
                "run_id": str(run_id),
                "arm": arm,
                "block": block,
                "warmup": warmup,
                "exact_create_argv": args,
                "timeout_seconds": 30,
                "cleanup_seconds": 5,
                "output": str(output / f"run-{order:02d}"),
                "harness_sha256": content_hash(specs[arm].model_dump(mode="json")),
            }
        )
    checkpoint_simulation(
        state.model_copy(update={"benchmark_trial": SimulationBenchmarkTrial(plan=plan)}),
        output / "state.sqlite",
    )
    review = {
        "status": "REQUESTED",
        "execution_authority": False,
        "operation": "SIMULATION_CAPTURE_FIXED_REPLAY_ABBA",
        "created_at": datetime.now(UTC).isoformat(),
        "expires_at": scope.expires_at.isoformat(),
        "project_root": q.project_root,
        "output_root": str(output),
        "fixture_source_root": str(fixture),
        "review_path": str(output / "execution-approval-request.json"),
        "implementation_sha256": implementation_hash(),
        "plan": plan.model_dump(mode="json"),
        "plan_sha256": plan.digest,
        "required_actions": ["SESSION_OPEN", "EXECUTE_AGENT", "TERMINATE_AGENT"],
        "budget": {
            "containers": 23,
            "capture": 1,
            "replays": 22,
            "seconds": 1800,
            "concurrent": 1,
            "cpu": 2,
            "ram_max_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
            "cost_usd": 0,
            "external_downloads": False,
        },
        "capture": {
            "scope_path": str(capture / "session-scope.json"),
            "scope_sha256": content_hash(scope.model_dump(mode="json")),
            "exact_create_argv": PX4SimulationDockerCLI(scope).create_arguments(
                "aah-sim-" + str(scope.run_id), plan.image_id, spec, px4_environment(profile)
            ),
            "new_overlay_hashes": hashes,
        },
        "baseline_harness": specs["A"].model_dump(mode="json"),
        "adapted_harness": specs["B"].model_dump(mode="json"),
        "replay_attempts": attempts,
        "replay_environment": env,
        "deferred_input_binding": {
            "source": "Only successful capture receipt component_evidence.benchmark_input",
            "required_before_replay": "Validate all four topics, Fixture hash, original summarize output oracle, full cleanup/Audit; exclusively export input/input.json; append SHA to new session Ledger before dispatch",
            "config_recipes": configs,
            "allowed_new_files": [str(output / f"replay-{a}/benchmark-config.json") for a in "AB"],
            "only_substitution": "input_sha256; no commands, source, image or other config changes",
            "capture_failure": "STOP; no fallback to synthetic or historical hash-only records",
        },
        "measurement_policy": {
            "clock": "Same-process monotonic processing spans; absolute ROS latency UNKNOWN",
            "cpu": "wait4 final child user+system CPU; simulator/container sampled resources separate",
            "memory": "wait4 lifetime RSS; RSS+Swap known only with kernel memory.swap.max=0; otherwise HOLD",
            "queue": "Synchronous replay slot only; online DDS/ROS loss UNKNOWN",
            "bootstrap": "Existing Phase11 5 whole ABBA blocks, 2000 seed-0 samples, 95% percentile interval",
            "improvement": "Positive CI, >=5% median mean-processing improvement, CV<=0.10, equivalent output, safe complete measured evidence; no auto adoption",
        },
        "stop_conditions": [
            "first unexpected failure",
            "OOM/pressure/resource violation",
            "cleanup or descendant failure",
            "source/image/input integrity failure",
            "Audit/Receipt failure",
            "expiry or cumulative budget exhausted",
            "outside-scope command/download/hardware",
        ],
        "old_authority_reused": False,
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    publish_private_json(output / "execution-approval-request.json", review)
    return review
