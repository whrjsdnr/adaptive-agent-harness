"""Synthetic approval/receipt boundaries; never dispatch Docker or a real Agent."""

import hashlib
import json
from pathlib import Path

import pytest
from tests.unit.test_px4_local_runtime_image import local_case as local_case
from tests.unit.test_simulation_incubation import historical_live_case as historical_live_case
from tests.unit.test_simulation_incubation import simulation_request as simulation_request

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.px4_simulation import (
    PX4SimulationSession,
    SimulationResourcePolicy,
)
from adaptive_agent_harness.porting.px4 import px4_specification
from adaptive_agent_harness.porting.simulation_benchmark import prepare_benchmark_review
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.simulation_benchmark_replay import SimulationReplayDockerCLI
from adaptive_agent_harness.runtime.simulation_benchmark_session import SimulationBenchmarkAuthority


@pytest.fixture
def reviewed(historical_live_case, simulation_request):
    _, state, scope_path, receipt_path, receipt = historical_live_case
    q = simulation_request
    old = PX4SimulationSession.model_validate_json(scope_path.read_bytes())
    base = b"synthetic fixture only"
    supervisor_root = Path(q.agent.source_root).parent / "px4_simulation"
    supervisor_root.mkdir()
    (supervisor_root / "supervisor.py").write_bytes(base)
    spec, support = px4_specification(
        state.plan.agent,
        q.host,
        q.target,
        q.runtime,
        Path(q.agent.source_root),
        simulation_supervisor=base,
    )
    policy = SimulationResourcePolicy()
    support.update(
        {
            "gz": b"synthetic unused CLI",
            "telemetry_reader.py": b"synthetic unused reader",
            "simulation-resource-policy.json": policy.model_dump_json().encode(),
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
    support_root = Path(old.support_root)
    support_root.mkdir()
    for n, raw in support.items():
        (support_root / n).write_bytes(raw)
    scope = PX4SimulationSession.model_validate(
        {
            **old.model_dump(mode="json"),
            "specification": spec.model_dump(mode="json"),
            "support_sha256": hashes,
            "resource_policy": policy.model_dump(mode="json"),
            "minimum_available_bytes": 2 * 1024**3,
            "implementation_sha256": implementation_hash(),
        }
    )
    scope_path.write_text(scope.model_dump_json())
    receipt["scope_sha256"] = content_hash(scope.model_dump(mode="json"))
    receipt_path.write_text(json.dumps(receipt))
    ref = state.live_runs[0].model_copy(
        update={
            "scope_sha256": hashlib.sha256(scope_path.read_bytes()).hexdigest(),
            "receipt_sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        }
    )
    accepted = scope_path.parent / "qualified.json"
    accepted.write_bytes(Path(q.acceptance_receipt_path).read_bytes())
    request = q.model_copy(update={"acceptance_receipt_path": str(accepted)})
    state = state.model_copy(
        update={
            "live_runs": (ref,),
            "plan": state.plan.model_copy(
                update={
                    "request": request,
                    "request_sha256": content_hash(request.model_dump(mode="json")),
                }
            ),
        }
    )
    output = scope_path.parent / "r1"
    output.mkdir(mode=0o700)
    review = prepare_benchmark_review(state, output)
    path = output / "execution-approval-request.json"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    grants = tuple(
        IntegrationApproval(
            action=a,
            subject_sha256=content_hash(review),
            review_sha256=digest,
            status="APPROVED",
            approved_by="SYNTHETIC_UNIT_TEST_ONLY",
            expires_at=scope.expires_at,
        )
        for a in ("SESSION_OPEN", "EXECUTE_AGENT", "TERMINATE_AGENT")
    )
    return output, review, path, grants


def test_preparation_is_non_authorizing_and_changes_ram_only(reviewed):
    root, review, _, _ = reviewed
    assert review["status"] == "REQUESTED" and not review["execution_authority"]
    assert not (root / "authority.sqlite").exists()
    assert len(review["replay_attempts"]) == 22
    a, b = review["baseline_harness"], review["adapted_harness"]
    assert a["resource_limits"]["ram_bytes"] == 3 * 1024**3
    assert b["resource_limits"]["ram_bytes"] == 2 * 1024**3
    assert (
        a["argv"] == b["argv"]
        and content_hash(a["placement"]) == content_hash(b["placement"])
        and a["security"] == b["security"]
    )
    assert a["compatibility"]["verdict"] == b["compatibility"]["verdict"] == "FIT"
    assert not list(root.rglob("execution-marker.json"))


def test_fresh_authority_preserves_pending_across_restart(reviewed):
    root, review, path, grants = reviewed
    authority = SimulationBenchmarkAuthority(root / "authority.sqlite", path, grants, create=True)
    issued = authority.reserve_index(0)
    assert len(issued) == 3 and authority.snapshot()["used"] == 1
    authority.close()
    restored = SimulationBenchmarkAuthority(root / "authority.sqlite", path, grants)
    assert restored.snapshot()["pending"]
    with pytest.raises(ValueError, match="PENDING"):
        restored.reserve_index(1)
    restored.close()


@pytest.mark.parametrize("fault", ["missing", "subject", "review", "expired"])
def test_invalid_approvals_cannot_open_authority(reviewed, fault):
    from datetime import UTC, datetime, timedelta

    root, _, path, grants = reviewed
    values = list(grants)
    if fault == "missing":
        values.pop()
    else:
        update = (
            {"subject_sha256": "f" * 64}
            if fault == "subject"
            else {"review_sha256": "f" * 64}
            if fault == "review"
            else {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
        values[0] = values[0].model_copy(update=update)
    with pytest.raises(ValueError):
        SimulationBenchmarkAuthority(root / "authority.sqlite", path, tuple(values), create=True)
    assert not (root / "authority.sqlite").exists()


def test_no_replay_grants_until_capture_hash_bound(reviewed):
    root, _, path, grants = reviewed
    authority = SimulationBenchmarkAuthority(root / "authority.sqlite", path, grants, create=True)
    authority.reserve_index(0)
    run_id = authority.snapshot()["events"][-1]["run_id"]
    authority.settle(run_id, receipt_sha256="f" * 64)
    with pytest.raises(ValueError, match="NOT_BOUND"):
        authority.reserve_index(1)
    assert authority.snapshot()["used"] == 1
    authority.close()


def test_replay_mounts_are_fixed_and_input_tampering_rejected(reviewed):
    root, review, _, _ = reviewed
    data = {"fixture_sha256": review["plan"]["fixture_sha256"], "records": []}
    raw = json.dumps(data).encode()
    (root / "input/input.json").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    config = {**review["deferred_input_binding"]["config_recipes"]["A"], "input_sha256": digest}
    (root / "replay-A/benchmark-config.json").write_text(json.dumps(config))
    runtime = SimulationReplayDockerCLI(review, review["replay_attempts"][0], digest)
    args = runtime.create_arguments(
        runtime.name,
        review["plan"]["image_id"],
        runtime.scope.specification,
        review["replay_environment"],
    )
    assert "never" in args and "--read-only" in args and "--memory-swap" in args
    (root / "input/input.json").write_text("changed")
    with pytest.raises(ValueError, match="INPUT_CHANGED"):
        runtime.verify_inputs()


@pytest.mark.parametrize("fail_replay", [False, True])
def test_complete_batch_or_first_failure_preserves_durable_budget_with_injected_backend(
    reviewed, monkeypatch, fail_replay
):
    from adaptive_agent_harness.benchmark.px4 import validate_telemetry
    from adaptive_agent_harness.orchestration import simulation_benchmark as batch
    from adaptive_agent_harness.orchestration.simulation_incubation import inspect_simulation
    from adaptive_agent_harness.storage.baseline import publish_private_json

    root, review, path, grants = reviewed
    initial = inspect_simulation(root / "state.sqlite")
    old = json.loads(Path(initial.live_runs[0].receipt_path).read_text())

    def fake_capture(scope, **kwargs):
        receipt = json.loads(json.dumps(old))
        telemetry = receipt["component_evidence"]["telemetry"]
        telemetry["workload_id"] = str(scope.profile.workload_id)
        telemetry["profile_sha256"] = content_hash(scope.profile.model_dump(mode="json"))
        result = validate_telemetry(json.dumps(telemetry).encode(), scope.profile)
        receipt["result"] = {
            **result.model_dump(mode="json"),
            "status": "LIVE_VALIDATED",
            "error_code": None,
        }
        receipt["scope_sha256"] = content_hash(scope.model_dump(mode="json"))
        fields = {
            "vehicle_status": {"arming_state": 1, "nav_state": 2},
            "vehicle_local_position": {
                "x": 0.0,
                "y": 0.0,
                "z": 0.0,
                "xy_valid": True,
                "z_valid": True,
            },
            "vehicle_attitude": {"q": [1.0, 0.0, 0.0, 0.0]},
            "battery_status": {"connected": True, "voltage_v": 1.0},
        }
        captured = {
            "fixture_sha256": review["plan"]["fixture_sha256"],
            "records": [
                {"key": k, "fields": v, "expected": [True, "a" * 64, "b" * 64]}
                for k, v in fields.items()
            ],
        }
        digest = hashlib.sha256(
            json.dumps(captured, allow_nan=False, sort_keys=True).encode()
        ).hexdigest()
        receipt["component_evidence"].update(
            benchmark_input=captured, benchmark_measurement={"capture_sha256": digest}
        )
        out = Path(scope.execution_root)
        out.mkdir(mode=0o700)
        publish_private_json(out / "receipt.json", receipt)
        return receipt

    def fake_replay(review, attempt, input_sha256, grants):
        out = Path(attempt["output"])
        out.mkdir(mode=0o700)
        measurement = {
            "processing_mean_seconds": 0.001,
            "processing_p95_seconds": 0.002,
            "processing_wall_seconds": 1.0,
            "processed": 4 * 256,
            "output_sha256": "e" * 64,
            "final_cpu_seconds": 0.1,
            "lifetime_rss_bytes": 1024,
            "sampled_rss_swap_bytes": 1024,
            "lifetime_rss_swap_bytes": 1024,
            "swap_disabled_kernel_verified": True,
            "queue_capacity": 1,
            "queue_peak": 1,
            "queue_drops": 0,
            "invalid_outputs": 0,
            "exit_code": 0,
            "timeout": False,
            "cleanup_verified": True,
        }
        receipt = {
            "status": "BLOCKED" if fail_replay else "MEASURED",
            "evidence": "SIMULATED",
            "measurement": measurement,
            "host_observation": {"verified": True},
            "policy_verified": True,
            "samples": [],
            "started_monotonic": attempt["order"] * 3,
            "finished_monotonic": attempt["order"] * 3 + 2,
        }
        publish_private_json(out / "receipt.json", receipt)
        return receipt

    monkeypatch.setattr(batch, "run_simulation", fake_capture)
    monkeypatch.setattr(batch, "run_replay", fake_replay)
    if fail_replay:
        with pytest.raises(RuntimeError):
            batch.run_benchmark_session(path, grants)
    else:
        result = batch.run_benchmark_session(path, grants)
        assert result["authority"]["used"] == 23 and result["authority"]["completed"]
        assert result["analysis"]["benchmark_live_verified"] is False
        assert result["analysis"]["optimization_verified"] is False
    authority = SimulationBenchmarkAuthority(root / "authority.sqlite", path, grants)
    snapshot = authority.snapshot()
    authority.close()
    assert snapshot["used"] == (2 if fail_replay else 23)
    assert snapshot["halted"] == fail_replay and not snapshot["pending"]
    before = (root / "authority.sqlite").read_bytes()
    with pytest.raises(ValueError, match="ALREADY_USED"):
        batch.run_benchmark_session(path, grants)
    assert (root / "authority.sqlite").read_bytes() == before
