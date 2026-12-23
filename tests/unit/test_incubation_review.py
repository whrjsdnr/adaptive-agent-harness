"""Static reviews and recorded real evidence. No Agent, Docker, or synthetic benchmark run."""

import hashlib
import json
from pathlib import Path
from uuid import UUID

import pytest
from tests.unit import test_integrated_platform as platform_fixtures

from adaptive_agent_harness.contracts.integration import OnboardedAgent
from adaptive_agent_harness.contracts.optimization import ComparisonPolicy, ExperimentBudget
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
from adaptive_agent_harness.orchestration.host_runner import (
    ExecutionReconciliationRequired,
    HostBaselineRunner,
)
from adaptive_agent_harness.porting.incubation_review import (
    measured_summary,
    plan_observed_candidates,
    prepare_trial_batch,
    read_baseline,
    require_comparable_baseline,
    trial_commands,
)
from adaptive_agent_harness.runtime.docker import CommandResult, DockerCLI

integrated = platform_fixtures.integrated
reticket = platform_fixtures.reticket


@pytest.fixture
def historical():
    """Optional immutable local evidence; never regenerate measurements for this test."""
    root = (
        Path(__file__).resolve().parents[2]
        / "artifacts/phase8b-integration-20261016/runtime-review-final"
    )
    path = root / "execution-approval-request.json"
    db = root / "execution-once/central.sqlite"
    if not path.is_file() or not db.is_file():
        pytest.skip("Historical real Phase 8B receipts are not distributed with source")
    raw = path.read_bytes()
    assert (
        hashlib.sha256(raw).hexdigest()
        == "3b4bb281142891a95c41b58235df0018605f5ed08dac7950b33292fdc0a98823"
    )
    r = json.loads(raw)
    ids = tuple(UUID(t["request"]["context"]["run_id"]) for t in r["tickets"][:4])
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    _, results = read_baseline(db, ids)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    return OnboardedAgent.model_validate(r["registration"]), results, db, ids


def test_historical_real_evidence_can_plan_but_not_authorize(historical):
    record, results, _, _ = historical
    require_comparable_baseline(record, results)
    plans, findings, rejected = plan_observed_candidates(
        record,
        results,
        max_latency_seconds=1,
        policy=ComparisonPolicy(),
        budget=ExperimentBudget(max_runs=4, max_total_seconds=360),
    )
    assert not rejected and findings
    assert [p.patch.field for p in plans] == ["resource_limits.cpu_cores"]
    assert all(p.candidate.decision == "UNVALIDATED" for p in plans)
    assert all(not p.experiment.apply_changes for p in plans)
    assert all(p.experiment.baseline in [r.benchmark for r in results] for p in plans)
    assert not any(p.patch.field == "resource_limits.ram_bytes" for p in plans)


def test_unknown_lifetime_metrics_and_unreported_work_are_not_filled(historical):
    _, results, _, _ = historical
    rows = measured_summary(results, completed_units=1)
    assert all(r["cpu_seconds_final"] is None for r in rows)
    assert all(r["ram_lifetime_peak_bytes"] is None for r in rows)
    assert all(r["throughput_units_per_second"] is None for r in rows)  # Old stdout is only 'ok'.
    assert rows[0]["warmup"] and not any(r["warmup"] for r in rows[1:])


def test_missing_duplicate_receipts_and_short_baseline_are_rejected(historical):
    record, results, db, ids = historical
    with pytest.raises(ValueError, match="RUN_IDS_INVALID"):
        read_baseline(db, (ids[0], ids[0]))
    with pytest.raises(ValueError, match="RECEIPT_REQUIRED"):
        read_baseline(db, (UUID(int=0),))
    with pytest.raises(ValueError, match="COMPARABILITY_OR_REPETITIONS"):
        require_comparable_baseline(record, results[:2])


def test_changed_workload_is_not_comparable(historical):
    record, results, _, _ = historical
    item = results[-1]
    changed = item.model_copy(
        update={
            "benchmark": item.benchmark.model_copy(
                update={
                    "conditions": item.benchmark.conditions.model_copy(
                        update={"input_sha256": "0" * 64}
                    )
                }
            )
        }
    )
    with pytest.raises(ValueError):
        require_comparable_baseline(record, (*results[:-1], changed))


def test_batch_has_shared_approval_unique_runs_and_no_authority(integrated, tmp_path):
    _, execution, record, runtime, _ = integrated
    master = execution.baseline_plan.model_copy(update={"repetitions": 3, "warmups": 1})
    tickets = prepare_trial_batch(
        record,
        master,
        output=tmp_path / "planned",
        docker_sha256="a" * 64,
        image_id="sha256:" + "b" * 64,
    )
    assert len({t.context.run_id for t in tickets}) == 4
    assert len({t.runtime_approval.execution.approval_id for t in tickets}) == 1
    assert [t.baseline_plan.measurement_warmup for t in tickets] == [True, False, False, False]
    assert [t.baseline_plan.measurement_repetition for t in tickets] == [1, 1, 2, 3]
    for ticket in tickets:
        assert all(g.status == "REQUESTED" for g in ticket.approvals)
        with pytest.raises(ValueError):
            ticket.require_execution()
        assert not Path(ticket.output_directory).exists()
    assert not runtime.calls


def test_preview_uses_actual_create_arguments_without_docker(integrated, monkeypatch):
    _, execution, record, runtime, _ = integrated
    preview = trial_commands(record, execution, docker_binary="/usr/bin/docker")
    docker = DockerCLI(binary="/usr/bin/docker")
    docker.additional_labels = {
        "aah.context": execution.context.digest,
        "aah.package": execution.context.package_sha256,
        "aah.specification": execution.context.harness_specification_sha256,
    }
    captured = []

    def capture(args, **kwargs):
        captured.append(args)
        return CommandResult(b"id", b"")

    monkeypatch.setattr(docker, "command", capture)
    docker.create(
        f"aah-{execution.context.run_id}",
        "<locally-built-exact-image-id>",
        record.specification,
        {},
    )
    assert preview["create"][3:] == captured[0]
    assert "--read-only" in captured[0] and "none" in captured[0]
    assert not runtime.calls


def test_admission_unknown_stops_before_process(integrated):
    platform, execution, record, runtime, _ = integrated
    ticket = reticket(
        execution,
        plan=execution.baseline_plan.model_copy(update={"measurement_repetition": 1}),
    )
    runner = HostBaselineRunner(platform, (ticket,), availability=HostResourceAvailability)
    with pytest.raises(ExecutionReconciliationRequired, match="HOST_ADMISSION_DEFERRED"):
        runner.run(
            Path(record.package_directory),
            approval=execution.runtime_approval.execution,
            agent=record.agent,
            host=record.host,
            target=record.target,
            plan=execution.baseline_plan,
        )
    assert not runtime.calls
    assert not platform.host.resource_snapshot().reservations
    assert platform.host.queue()[0].state == "QUEUED"


def test_explicit_failure_stop_keeps_one_receipt_and_never_starts_second(integrated):
    """Fault injection only; no fabricated performance comparison or optimization result."""
    platform, execution, record, runtime, availability = integrated
    runtime.exit_code = 7
    runtime.exited.set()
    master = execution.baseline_plan.model_copy(update={"repetitions": 2})
    tickets = tuple(
        reticket(
            execution,
            plan=BaselinePlan.model_validate(
                {
                    **master.model_dump(),
                    "repetitions": 1,
                    "measurement_repetition": i,
                }
            ),
        )
        for i in (1, 2)
    )
    runner = HostBaselineRunner(
        platform, tickets, availability=lambda: availability, stop_on_failed_run=True
    )
    with pytest.raises(ExecutionReconciliationRequired, match="APPROVED_TRIAL_FAILED"):
        runner.run(
            Path(record.package_directory),
            approval=execution.runtime_approval.execution,
            agent=record.agent,
            host=record.host,
            target=record.target,
            plan=master,
        )
    state = platform.store.load()
    assert len(state.runs) == 1 and state.runs[0].receipt_sha256
    assert not state.host.reservations
    assert runtime.calls.count("start") == 1


def test_poll_waits_for_live_writer_before_reading_receipt(integrated, monkeypatch):
    """A live writer may still hold the temporary hardlink during atomic publication."""
    from types import SimpleNamespace

    platform, execution, _, runtime, _ = integrated
    platform.submit(execution)
    run_id = execution.context.run_id
    path = Path(execution.output_directory) / f"{run_id}.receipt.json"
    path.write_text("incomplete publication")
    platform._handles[run_id] = SimpleNamespace(receipt=lambda: None)
    try:
        assert platform.poll(run_id) is None
        assert not runtime.calls
    finally:
        del platform._handles[run_id]
    # Recovery must still reject invalid receipt permissions, never relax validation.
    path.chmod(0o644)
    with pytest.raises(ValueError, match="PRIVATE_RECEIPT_FILE_REQUIRED"):
        platform.poll(run_id)


def test_new_workload_source_is_only_inspected():
    import ast

    root = Path(__file__).resolve().parents[1] / "fixtures/incubation_agent"
    source = (root / "app.py").read_text()
    ast.parse(source)  # Never import or execute the fixture.
    w = json.loads((root / "workload.json").read_bytes())
    assert hashlib.sha256(w["pattern"].encode() * w["copies"]).hexdigest() == w["expected_digest"]
    assert w["jobs"] * w["rounds"] == 32000
    assert len(w["pattern"].encode()) * w["copies"] > 2047
    assert "time.monotonic" not in source


@pytest.fixture
def prepared_review(tmp_path, monkeypatch):
    from examples import prepare_incubation_review as prepare

    old = (
        prepare.ROOT
        / "artifacts/phase8b-integration-20261016/runtime-review-final/execution-approval-request.json"
    )
    if not old.exists():
        pytest.skip("Historical planning metadata is not distributed with source")
    output = tmp_path / "review"
    monkeypatch.setattr("sys.argv", ["prepare", "--output", str(output)])
    prepare.main()  # Static packaging only; never starts Docker or the Agent.
    return output / "execution-approval-request.json"


def test_review_validates_without_consuming_or_executing(prepared_review):
    from examples.run_incubation_review import validate_review

    before = prepared_review.read_bytes()
    review, _, tickets = validate_review(prepared_review, hashlib.sha256(before).hexdigest())
    assert len(tickets) == 4
    assert sum(t.baseline_plan.measurement_warmup for t in tickets) == 1
    assert not Path(review["execution_root"]).exists()
    assert all(not Path(t.output_directory).exists() for t in tickets)
    assert prepared_review.read_bytes() == before
    with pytest.raises(ValueError, match="EXACT_REVIEW_SHA_REQUIRED"):
        validate_review(prepared_review, "0" * 64)


@pytest.mark.parametrize("mutation", ["command", "input", "expired", "output", "implementation"])
def test_review_rejects_invalid_conditions_before_claim(prepared_review, mutation):
    from examples.run_incubation_review import validate_review

    review = json.loads(prepared_review.read_bytes())
    if mutation == "command":
        review["commands"][0]["create"].append("--privileged")
    elif mutation == "input":
        review["workload_sha256"] = "0" * 64
    elif mutation == "expired":
        review["tickets"][0]["runtime_approval"]["expires_at"] = "2020-01-01T00:00:00Z"
    elif mutation == "output":
        review["tickets"][0]["output_directory"] = str(prepared_review.parent.parent / "escape")
    else:
        review["implementation_sha256"] = "0" * 64
    prepared_review.write_text(json.dumps(review))
    with pytest.raises(ValueError):
        validate_review(prepared_review, hashlib.sha256(prepared_review.read_bytes()).hexdigest())
    assert not Path(review["execution_root"]).exists()


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("platform", "USER_NAMESPACE_UNVERIFIED"),
        ("permit", "USER_NAMESPACE_NOT_APPROVED"),
        ("policy_hash", "EXECUTION_POLICY_BINDING_MISMATCH"),
        ("target", "POLICY_TARGET_FINGERPRINT_MISMATCH"),
        ("scope_hash", "EXECUTION_POLICY_BINDING_MISMATCH"),
    ],
)
def test_cross_policy_gate_precedes_execution_claim(prepared_review, mutation, error):
    from examples.run_incubation_review import validate_review

    review = json.loads(prepared_review.read_bytes())
    if mutation == "platform":
        review["configuration"]["require_separate_user_namespace"] = True
    elif mutation == "permit":
        review["tickets"][0]["runtime_approval"]["allow_shared_user_namespace"] = False
    elif mutation == "target":
        review["tickets"][0]["context"]["target_profile_sha256"] = "0" * 64
    else:
        field = "platform_policy_sha256" if mutation == "policy_hash" else "approval_sha256"
        review["policy_bindings"][0][field] = "0" * 64
    prepared_review.write_text(json.dumps(review))
    with pytest.raises(ValueError, match=error):
        validate_review(prepared_review, hashlib.sha256(prepared_review.read_bytes()).hexdigest())
    assert not Path(review["execution_root"]).exists()


def test_strict_default_and_shared_trial_are_distinct(integrated, tmp_path):
    from adaptive_agent_harness.contracts.integration import PlatformConfiguration
    from adaptive_agent_harness.porting.execution_review import execution_policy_binding

    _, execution, record, runtime, _ = integrated
    ticket = prepare_trial_batch(
        record,
        execution.baseline_plan,
        output=tmp_path / "request",
        docker_sha256="a" * 64,
        image_id="sha256:" + "b" * 64,
    )[0]
    strict = PlatformConfiguration(capacity=record.specification.resource_limits)
    assert strict.require_separate_user_namespace is True
    with pytest.raises(ValueError, match="USER_NAMESPACE_UNVERIFIED"):
        execution_policy_binding(strict, record, ticket)
    local = strict.model_copy(update={"require_separate_user_namespace": False})
    binding = execution_policy_binding(local, record, ticket)
    assert binding["verification"] == "STATIC_ONLY_LIVE_PREFLIGHT_REQUIRED"
    assert binding["docker_user_namespace_capability"] == "SEPARATE_NAMESPACE_UNVERIFIED"
    assert binding["target_security_requirement"] == "NO_DEDICATED_FIELD_PLATFORM_POLICY_ENFORCED"
    assert not runtime.calls


def test_generator_does_not_publish_conflicting_approval(tmp_path, monkeypatch):
    from examples import prepare_incubation_review as prepare

    old = (
        prepare.ROOT
        / "artifacts/phase8b-integration-20261016/runtime-review-final/execution-approval-request.json"
    )
    if not old.exists():
        pytest.skip("Historical planning metadata unavailable")
    original = prepare.baseline

    def conflicting(output):
        review, pairs = original(output)
        review["configuration"]["require_separate_user_namespace"] = True
        return review, pairs

    monkeypatch.setattr(prepare, "baseline", conflicting)
    output = tmp_path / "blocked"
    monkeypatch.setattr("sys.argv", ["prepare", "--output", str(output)])
    with pytest.raises(ValueError, match="USER_NAMESPACE_UNVERIFIED"):
        prepare.main()
    assert not (output / "execution-approval-request.json").exists()
    assert json.loads((output / "BLOCKED.json").read_bytes())["status"] == "BLOCKED"
