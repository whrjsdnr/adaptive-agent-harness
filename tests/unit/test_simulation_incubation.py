"""Offline fixture/default and user-input boundaries; no new simulation evidence."""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from tests.unit.test_adaptation import adaptation_case as adaptation_case
from tests.unit.test_px4_local_runtime_image import local_case as local_case

from adaptive_agent_harness.benchmark.simulation_agent import collect_agent_processing
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.incubation import Metric
from adaptive_agent_harness.contracts.integration import hashlib_specification
from adaptive_agent_harness.contracts.px4 import PX4LocalRuntimeImage, PX4TelemetryProfile
from adaptive_agent_harness.contracts.runtime import BaselinePlan, BaselineResult
from adaptive_agent_harness.contracts.simulation_incubation import (
    AgentProcessingEvent,
    SimulationAgentContract,
    SimulationIncubationRequest,
)
from adaptive_agent_harness.contracts.user_world import GazeboWorldCapabilities
from adaptive_agent_harness.orchestration.simulation_incubation import (
    SIMULATION_COMMANDS,
    checkpoint_simulation,
    evaluate_simulation_adaptation,
    inspect_simulation,
    prepare_simulation_incubation,
    record_agent_processing,
    simulation_view,
)
from adaptive_agent_harness.porting.simulation_incubation import prepare_incubation_execution_review
from adaptive_agent_harness.simulation_cli import main


def write_json(path, value):
    path.write_text(json.dumps(value))
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def simulation_request(container_inputs, local_case, tmp_path):
    agent, target, host, _, harness = container_inputs
    _, original, proof, _ = local_case
    project = tmp_path / "simulation-project"
    project.mkdir()
    context = project / "context"
    (context / "worlds").mkdir(parents=True)
    world = context / "worlds/default.sdf"
    world.write_text('<sdf version="1.9"><world name="default"/></sdf>')
    inventory = {
        "runtime/worlds/default.sdf": {
            "kind": "regular",
            "sha256": hashlib.sha256(world.read_bytes()).hexdigest(),
        }
    }
    inventory_path = project / "inventory.json"
    inventory_hash = write_json(inventory_path, inventory)
    image = "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"
    proof = PX4LocalRuntimeImage.model_validate(
        {
            **proof.model_dump(mode="json"),
            "image_id": image,
            "manifest_digest": image,
            "context_sha256": content_hash(inventory),
        }
    )
    profile = PX4TelemetryProfile.model_validate(
        {
            **original.model_dump(mode="json"),
            "local_runtime": proof.model_dump(mode="json"),
            "image_reference": proof.reference,
        }
    )
    harness = harness.model_copy(
        update={
            "image": harness.image.model_copy(update={"reference": proof.reference}),
            "security": harness.security.model_copy(
                update={
                    "user_id": 65532,
                    "group_id": 65532,
                    "pids_limit": 128,
                    "read_only_rootfs_compatible": known(True, "synthetic readonly request"),
                }
            ),
        }
    )
    prior = project / "phase13-report.json"
    prior_hash = write_json(
        prior,
        {
            "status": "AAH_TELEMETRY_E2E_VERIFIED",
            "preservation": {"image_id": image},
            "cleanup": {"owned_container_residuals": 0},
        },
    )
    accepted = project / "image-acceptance.json"
    accepted_hash = write_json(
        accepted,
        {
            "status": "RUNTIME_OCI_IMAGE_VERIFIED",
            "image_id": image,
            "source_manifest_sha256": proof.bundle_manifest_sha256,
        },
    )
    contract = SimulationAgentContract(
        origin="FIXTURE",
        source_root=agent.source.root,
        entrypoint="app.py",
        execution_kind="ROS2",
        argv=harness.argv,
        input_topics={t.topic: t.ros_type for t in profile.topics},
        input_transport="ROS2_READ_ONLY",
        output_schema=DataSchema(fields={"status": DataField(type="string")}),
        requirements=agent.requirements,
        health_contract="one bounded output per input",
        shutdown_contract="SIGTERM then owned child drain",
    )
    return SimulationIncubationRequest(
        project_root=str(project),
        objective="Fixture incubation without user success promotion",
        agent=contract,
        host=host,
        target=target,
        harness_request=harness,
        runtime=profile,
        phase13_report_path=str(prior),
        phase13_report_sha256=prior_hash,
        acceptance_receipt_path=str(accepted),
        acceptance_receipt_sha256=accepted_hash,
        world_kind="VERIFIED_DEFAULT",
        world_resource_root=str(context),
        selected_world="worlds/default.sdf",
        runtime_inventory_path=str(inventory_path),
        runtime_inventory_sha256=inventory_hash,
        capabilities=GazeboWorldCapabilities(
            sdf_versions=("1.9",), runtime_manifest_sha256=proof.bundle_manifest_sha256
        ),
        baseline=BaselinePlan(input_sha256="a" * 64, repetitions=3, warmups=1, timeout_seconds=150),
    )


def test_prepare_reuses_core_porting_default_world_without_executing_agent(simulation_request):
    state = prepare_simulation_incubation(simulation_request)
    assert state.plan.specification.compatibility.verdict.value == "FIT"
    assert state.plan.porting_plan.harness_plan_sha256 == content_hash(
        state.plan.hardware_plan.model_dump(mode="json")
    )
    assert state.plan.execution_readiness == "REVIEW_REQUIRED"
    assert "USER_MAP_NOT_PROVIDED_USING_VERIFIED_DEFAULT" in state.plan.limitations
    assert not (Path(simulation_request.project_root) / "maps").exists()
    assert state.plan.current_resource_enforcement == "NOT_OBSERVED"
    assert state.plan.execution_authority is False


@pytest.mark.parametrize("fault", ["world", "receipt", "entrypoint", "inventory", "symlink"])
def test_changed_or_unsafe_inputs_fail_closed(simulation_request, tmp_path, fault):
    r = simulation_request
    if fault == "world":
        (Path(r.world_resource_root) / r.selected_world).write_text(
            '<sdf version="1.9"><world name="changed"/></sdf>'
        )
    if fault == "receipt":
        Path(r.acceptance_receipt_path).write_text("{}")
    if fault == "inventory":
        Path(r.runtime_inventory_path).write_text("{}")
    if fault == "entrypoint":
        (Path(r.agent.source_root) / "app.py").unlink()
    if fault == "symlink":
        root = Path(r.world_resource_root)
        world = root / r.selected_world
        copy = tmp_path / "outside.sdf"
        copy.write_bytes(world.read_bytes())
        world.unlink()
        world.symlink_to(copy)
    with pytest.raises((ValueError, OSError)):
        prepare_simulation_incubation(r)


def test_user_world_is_inspected_but_never_inherits_default_live_success(simulation_request):
    data = simulation_request.model_dump(mode="json")
    maps = Path(data["project_root"]) / "maps"
    maps.mkdir()
    (maps / "mine.sdf").write_text('<sdf version="1.9"><world name="mine"/></sdf>')
    data.update(world_kind="USER", world_resource_root=str(maps), selected_world="mine.sdf")
    state = prepare_simulation_incubation(SimulationIncubationRequest.model_validate(data))
    assert state.plan.execution_readiness == "BLOCKED"
    assert "USER_WORLD_RUNTIME_MOUNT_AND_DISCOVERY_REVIEW_REQUIRED" in state.plan.blockers
    assert simulation_view(state, "/maps")["data"]["user_map_live"] == "NOT_VERIFIED"


@pytest.mark.parametrize(
    "change",
    [
        dict(entrypoint="../outside.py"),
        dict(input_topics={"/fmu/in/vehicle_command": "px4_msgs/msg/VehicleStatus"}),
        dict(input_topics={"/fmu/out/vehicle_status_v1": "px4_msgs/msg/BatteryStatus"}),
        dict(external_network=True),
        dict(flight_control=True),
    ],
)
def test_agent_contract_rejects_escape_control_and_type_confusion(simulation_request, change):
    with pytest.raises(ValidationError):
        SimulationAgentContract.model_validate(
            {**simulation_request.agent.model_dump(mode="json"), **change}
        )


def test_existing_store_restores_and_all_eight_tui_views_are_readonly(simulation_request, tmp_path):
    state = prepare_simulation_incubation(simulation_request)
    db = tmp_path / "state.sqlite"
    checkpoint_simulation(state, db)
    before = db.read_bytes()
    restored = inspect_simulation(db)
    for cmd in SIMULATION_COMMANDS:
        view = simulation_view(restored, cmd)
        assert view["execution_authority"] is False and view["current_liveness"] == "UNKNOWN"
    assert db.read_bytes() == before
    assert restored == state
    other = state.model_copy(update={"session_id": uuid4()})
    with pytest.raises(ValueError, match="SESSION_CHANGE"):
        checkpoint_simulation(other, db)


def test_missing_checkpoint_query_never_creates_database(tmp_path):
    db = tmp_path / "absent.sqlite"
    with pytest.raises((ValueError, RuntimeError)):
        inspect_simulation(db)
    assert not db.exists()


@pytest.fixture
def historical_live_case(simulation_request):
    """Synthetic observer Receipt for projection boundaries, never Live evidence."""
    from datetime import UTC, datetime, timedelta

    from tests.unit.test_px4_telemetry import report

    from adaptive_agent_harness.benchmark.px4 import validate_telemetry
    from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
    from adaptive_agent_harness.orchestration.simulation_live import attach_fixture_live
    from adaptive_agent_harness.porting.px4 import px4_specification

    state = prepare_simulation_incubation(simulation_request)
    q = simulation_request
    root = Path(q.project_root) / "artifacts"
    root.mkdir()
    probe_root = Path(q.agent.source_root).parent / "ros2_topic_agent"
    probe_root.mkdir()
    (probe_root / "app.py").write_text("# synthetic policy probe, never executed\n")
    spec, support = px4_specification(
        state.plan.agent,
        q.host,
        q.target,
        q.runtime,
        Path(q.agent.source_root),
        simulation_supervisor=b"synthetic fixture only",
    )
    scope = PX4SimulationSession(
        session_id=uuid4(),
        run_id=uuid4(),
        project_root=q.project_root,
        execution_root=str(root / "execution"),
        support_root=str(root / "support"),
        profile=q.runtime,
        specification=spec,
        support_sha256={k: hashlib.sha256(v).hexdigest() for k, v in support.items()},
        implementation_sha256="a" * 64,
        acceptance_receipt_path=str(root / "accepted.json"),
        acceptance_receipt_sha256="b" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    telemetry = {**report(q.runtime), "evidence": "MEASURED", "dropped_after_capture_limit": 0}
    checked = validate_telemetry(json.dumps(telemetry).encode(), q.runtime)
    receipt = {
        "status": "LIVE_VALIDATED",
        "scope_sha256": content_hash(scope.model_dump(mode="json")),
        "first_failure": None,
        "cleanup_failure": None,
        "host_observation": {"verified": True},
        "adapter": {"observe": "OK"},
        "elapsed_seconds": 2.0,
        "samples": [],
        "result": {
            **checked.model_dump(mode="json"),
            "status": "LIVE_VALIDATED",
            "error_code": None,
        },
        "container_state": {
            "State": {"Running": False, "ExitCode": 0, "OOMKilled": False},
            "Config": {"Image": q.runtime.local_runtime.image_id},
            "HostConfig": {
                "Memory": 3 * 1024**3,
                "NanoCpus": 2_000_000_000,
                "PidsLimit": 128,
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "CpusetCpus": "0,1",
            },
        },
        "component_evidence": {
            "telemetry": telemetry,
            "cleanup": [{"component": c, "clean": True} for c in ("gazebo", "px4", "dds", "ros")],
        },
    }
    scope_path = root / "scope.json"
    write_json(scope_path, scope.model_dump(mode="json"))
    receipt_path = Path(scope.execution_root) / "receipt.json"
    receipt_path.parent.mkdir()
    digest = write_json(receipt_path, receipt)
    attached = attach_fixture_live(state, scope_path, receipt_path, digest)
    return state, attached, scope_path, receipt_path, receipt


def test_historical_live_projection_and_append_only_restore(historical_live_case, tmp_path):
    from adaptive_agent_harness.orchestration.simulation_live import attach_fixture_live

    original, state, scope_path, path, _ = historical_live_case
    db = tmp_path / "live.sqlite"
    checkpoint_simulation(original, db)
    checkpoint_simulation(state, db)
    assert inspect_simulation(db) == state
    before = db.read_bytes()
    assert simulation_view(state, "/simulation")["data"]["new_live_runs"] == 1
    assert simulation_view(state, "/harness")["data"]["enforcement"] == "VERIFIED_IN_RECORDED_RUNS"
    assert simulation_view(state, "/benchmark")["data"]["status"] == "NOT_RUN"
    assert simulation_view(state, "/adaptation")["data"]["status"] == "HOLD"
    assert simulation_view(state, "/simulation")["current_liveness"] == "UNKNOWN"
    assert db.read_bytes() == before
    with pytest.raises(ValueError, match="ALREADY_RECORDED"):
        attach_fixture_live(state, scope_path, path, hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="HISTORY_REWRITE"):
        checkpoint_simulation(original, db)


@pytest.mark.parametrize("fault", ["hash", "cleanup", "policy", "topic", "outcome", "scope"])
def test_live_view_fails_closed_on_changed_evidence(historical_live_case, fault):
    _, state, scope_path, path, receipt = historical_live_case
    if fault == "scope":
        scope_path.write_text("{}")
    else:
        if fault == "cleanup":
            receipt["cleanup_failure"] = {"reason": "failed"}
        if fault == "policy":
            receipt["container_state"]["HostConfig"]["NetworkMode"] = "bridge"
        if fault == "topic":
            receipt["component_evidence"]["telemetry"]["events"][0]["ros_type"] = "unexpected"
        if fault == "outcome":
            receipt["status"] = "BLOCKED"
        digest = write_json(path, receipt if fault != "hash" else {})
        if fault != "hash":
            state = state.model_copy(
                update={
                    "live_runs": (state.live_runs[0].model_copy(update={"receipt_sha256": digest}),)
                }
            )
    with pytest.raises(ValueError):
        simulation_view(state, "/simulation")


def test_execution_review_has_no_grants_marker_or_ledger_reset(simulation_request, tmp_path):
    state = prepare_simulation_incubation(simulation_request)
    out = tmp_path / "review.json"
    review = prepare_incubation_execution_review(state, out)
    assert review["status"] == "BLOCKED" and review["actual_runs"] == 0
    assert review["blockers"] == ["PHASE13_SUPPORT_BINDING_REQUIRED"]
    assert review["existing_phase13_session_reused"] is False
    assert review["execution_authority"] is False
    assert not any("APPROVED" == v for v in review.values() if isinstance(v, str))
    assert list(tmp_path.glob("authority.sqlite")) == []


def test_schema_collector_labels_mock_trace_and_unknown_final_resources(simulation_request):
    run = uuid4()
    event = AgentProcessingEvent(
        receive_id=1,
        topic=next(iter(simulation_request.agent.input_topics)),
        started_monotonic_ns=100,
        finished_monotonic_ns=1100,
        output={"status": "ok"},
    )
    result = collect_agent_processing(
        simulation_request.agent, run, (1, 2), (event,), complete_local_input_capture=True
    )
    metrics = {m.name: m for m in result.metrics}
    assert result.evidence == "SIMULATED"
    assert metrics["queue_loss"].value == 1
    assert metrics["cpu_seconds"].value is None and metrics["memory_peak"].value is None
    assert (
        metrics["publisher_loss_rate"].value is None and metrics["absolute_latency"].value is None
    )
    with pytest.raises(ValueError, match="DUPLICATED"):
        collect_agent_processing(simulation_request.agent, run, (1,), (event, event))
    bad = event.model_copy(update={"output": {"unexpected": True}})
    with pytest.raises(ValueError):
        collect_agent_processing(simulation_request.agent, run, (1,), (bad,))


def test_no_benchmarks_cannot_create_adaptation_success(simulation_request):
    state = prepare_simulation_incubation(simulation_request)
    with pytest.raises(ValueError, match="MEASUREMENTS_REQUIRED"):
        evaluate_simulation_adaptation(state, (), ())
    assert state.adaptation_status == "NOT_EVALUATED"


def test_public_cli_prepare_and_query(simulation_request, tmp_path, capsys):
    path = tmp_path / "request.json"
    path.write_text(simulation_request.model_dump_json())
    out = tmp_path / "prepared"
    assert main(["prepare", "--request", str(path), "--output", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["execution_authority"] is False
    assert main(["show", "--state", str(out / "state.sqlite"), "--command", "/history"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["events"]


def test_real_tui_loop_routes_all_views_without_provider_or_new_database(
    simulation_request, tmp_path, monkeypatch
):
    from adaptive_agent_harness.cli import main as aah_main

    state = prepare_simulation_incubation(simulation_request)
    db = tmp_path / "simulation.sqlite"
    checkpoint_simulation(state, db)
    before = db.read_bytes()
    events = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    commands = iter([*SIMULATION_COMMANDS, "/run", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(commands))
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.emit", events.append)
    monkeypatch.setattr(
        "adaptive_agent_harness.interactive_cli.RESTProvider",
        lambda *a: pytest.fail("must not create provider"),
    )
    output = tmp_path / "unused-chat"
    assert aah_main(["chat", "--simulation-state", str(db), "--output", str(output)]) == 0
    assert len(events) == 8 and all(e["result"]["execution_authority"] is False for e in events)
    assert db.read_bytes() == before and not output.exists()


def test_new_simulation_fingerprints_preserve_old_wire_format(
    simulation_request,
):
    from adaptive_agent_harness.contracts.incubation import ExperimentConditions

    original = ExperimentConditions(
        input_sha256="a" * 64, evaluator_sha256="b" * 64, repetition=1, execution_mode="PYTHON"
    )
    assert "simulation_fingerprints" not in original.model_dump(mode="json")
    assert simulation_request.world_kind == "VERIFIED_DEFAULT"


def test_strict_evaluator_rejects_foreign_input_and_holds_unknown_final_resources(
    simulation_request, adaptation_case
):
    """Synthetic Runner fixtures exercise gates, never establish Live improvements."""
    state = prepare_simulation_incubation(simulation_request)
    original = adaptation_case[0]["baseline"][0]
    spec = state.plan.specification
    child = spec.model_copy(
        update={
            "harness_id": uuid4(),
            "parent_harness_id": spec.harness_id,
            "version": "adapted-test",
        }
    )

    def record(index, candidate=False, final_resources=False):
        run = uuid4()
        selected = child if candidate else spec
        digest = hashlib_specification(selected)
        conditions = original.benchmark.conditions.model_copy(
            update={
                "input_sha256": state.plan.request.baseline.input_sha256,
                "environment_sha256": "e" * 64,
                "repetition": index,
                "warmup": False,
                "simulation_fingerprints": {
                    "simulation_world": state.plan.world_sha256,
                    "runtime_image": state.plan.request.runtime.local_runtime.image_id.removeprefix(
                        "sha256:"
                    ),
                    "simulation_input": state.plan.request.baseline.input_sha256,
                    "agent_contract": content_hash(
                        state.plan.request.agent.model_dump(mode="json")
                    ),
                },
            }
        )
        metrics = [
            Metric(
                name="wall_clock",
                value=0.5 if candidate else 1.0,
                unit="s",
                evidence="MEASURED",
                source="synthetic controlled test clock",
                run_id=run,
            )
        ]
        if final_resources:
            metrics.extend(
                [
                    Metric(
                        name="cpu_seconds",
                        value=0.2,
                        unit="s",
                        evidence="MEASURED",
                        source="synthetic final CPU fixture",
                        run_id=run,
                    ),
                    Metric(
                        name="memory_peak",
                        value=1024,
                        unit="bytes",
                        evidence="MEASURED",
                        source="synthetic lifetime memory fixture",
                        run_id=run,
                    ),
                ]
            )
        benchmark = original.benchmark.model_copy(
            update={
                "benchmark_id": uuid4(),
                "run_id": run,
                "agent_id": state.plan.agent.agent_id,
                "agent_source_sha256": state.plan.agent.source.content_sha256,
                "harness_id": selected.harness_id,
                "harness_sha256": digest,
                "conditions": conditions,
                "host": state.plan.request.host,
                "target": state.plan.request.target,
                "metrics": tuple(metrics),
            }
        )
        runtime = original.runtime.model_copy(
            update={
                "run_id": run,
                "image_id": state.plan.request.runtime.local_runtime.image_id,
                "limits_verified": known(True, "synthetic controlled limits", "MEASURED"),
            }
        )
        approval = original.approval.model_copy(
            update={
                "specification_sha256": digest,
                "agent_source_sha256": state.plan.agent.source.content_sha256,
            }
        )
        plan = original.plan.model_copy(
            update={"input_sha256": state.plan.request.baseline.input_sha256}
        )
        return BaselineResult.model_validate(
            {
                "benchmark": benchmark.model_dump(mode="json"),
                "runtime": runtime.model_dump(mode="json"),
                "approval": approval.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
            }
        )

    baseline = tuple(record(i) for i in (1, 2, 3))
    candidate = tuple(record(i, True) for i in (1, 2, 3))
    held = evaluate_simulation_adaptation(state, baseline, candidate, adapted_specification=child)
    assert held.adaptation_status == "HOLD"
    assert "FINAL_CPU_OR_LIFETIME_MEMORY_EVIDENCE_UNKNOWN" in held.comparison.reasons
    bad = candidate[0].model_copy(
        update={
            "benchmark": candidate[0].benchmark.model_copy(
                update={
                    "conditions": candidate[0].benchmark.conditions.model_copy(
                        update={"simulation_fingerprints": {"simulation_world": "f" * 64}}
                    )
                }
            )
        }
    )
    from adaptive_agent_harness.benchmark.comparison import signature

    assert signature(candidate[0].benchmark) != signature(bad.benchmark)
    with pytest.raises(ValueError, match="INPUT_BINDING"):
        evaluate_simulation_adaptation(
            state, baseline, (bad, *candidate[1:]), adapted_specification=child
        )
    measured_base = tuple(record(i, False, True) for i in (1, 2, 3))
    measured_candidate = tuple(record(i, True, True) for i in (1, 2, 3))
    trace = AgentProcessingEvent(
        receive_id=1,
        topic=next(iter(state.plan.request.agent.input_topics)),
        started_monotonic_ns=100,
        finished_monotonic_ns=1100,
        output={"status": "ok"},
    )
    collected = state
    for row in (*measured_base, *measured_candidate):
        collected = record_agent_processing(
            collected, row, (1,), (trace,), complete_local_input_capture=True
        )
    result = evaluate_simulation_adaptation(
        collected, measured_base, measured_candidate, adapted_specification=child
    )
    assert result.adaptation_status == "MEASURED_IMPROVEMENT"
    assert result.comparison.decision.value == "ACCEPTED"
    assert simulation_view(result, "/adaptation")["data"]["automatic_adoption"] is False
    trace = AgentProcessingEvent(
        receive_id=1,
        topic=next(iter(state.plan.request.agent.input_topics)),
        started_monotonic_ns=100,
        finished_monotonic_ns=1100,
        output={"status": "ok"},
    )
    recorded = record_agent_processing(
        state, measured_base[0], (1, 2), (trace,), complete_local_input_capture=True
    )
    assert recorded.collections[0].runtime_outcome == "SUCCEEDED"
    assert recorded.collections[0].evidence == "MEASURED"  # Synthetic trusted Runner fixture only.
    with pytest.raises(ValueError, match="DUPLICATE_RUN"):
        record_agent_processing(recorded, measured_base[0], (1,), (trace,))
    timed = measured_base[1].model_copy(
        update={"runtime": measured_base[1].runtime.model_copy(update={"timed_out": True})}
    )
    failed = record_agent_processing(recorded, timed, (1,), ())
    assert failed.stage == "BLOCKED" and failed.collections[-1].runtime_outcome == "TIMED_OUT"
    assert failed.reports.audit[-1].kind == "ERROR"


def test_generic_management_cli_does_not_misread_new_checkpoint(
    simulation_request, tmp_path, capsys
):
    from adaptive_agent_harness.cli import main as aah_main

    state = prepare_simulation_incubation(simulation_request)
    db = tmp_path / "new-state.sqlite"
    checkpoint_simulation(state, db)
    before = db.read_bytes()
    assert aah_main(["status", "--db", str(db), "--json"]) == 2
    assert db.read_bytes() == before
