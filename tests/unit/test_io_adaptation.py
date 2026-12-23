"""Synthetic I/O traces/tiny files; no real Vision materialization or inference."""

import pytest
from pydantic import ValidationError
from tests.unit.test_harness_campaign import setup_campaign as setup_campaign
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.campaign import HarnessCandidate
from adaptive_agent_harness.contracts.io_adaptation import (
    IOAdaptationInput,
    IOBinding,
    IOSample,
    IOStrategy,
    StorageProfile,
)
from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.orchestration.adaptation_campaign import (
    HarnessAdaptationCampaign,
    io_runtime_binding,
)
from adaptive_agent_harness.porting.vision_packaging import (
    materialize_wheel_runtime_payload,
    verify_wheel_runtime_payload,
)
from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery
from adaptive_agent_harness.runtime.resource_reassessment import (
    inspect_storage_profile,
    replay_io_readiness,
    require_storage_profile,
)


def sample(at, full=0, **changes):
    return IOSample(
        at=at,
        io_full=full,
        memory_full=0,
        memory_some=0,
        available_bytes=4 * 1024**3,
        oom=0,
        observer_alive=True,
        supervisor_alive=True,
        audit_ok=True,
        checkpoint_ok=True,
        **changes,
    )


@pytest.fixture
def context(setup_campaign, tmp_path):
    state, root, *_ = setup_campaign
    baseline = state.cycles[0].baseline
    baseline = HarnessCandidate.model_validate(
        {**baseline.model_dump(), "controls": {**baseline.controls, **IOStrategy().controls()}}
    )
    profile = StorageProfile(
        identity={"root": str(tmp_path), "filesystem": "ext4", "windows_mount": False},
        hardware={"architecture": "x86_64", "scope": "DECLARED_FIXTURE"},
        observations={"physical_io_latency_seconds": None},
    )
    data = IOAdaptationInput(
        profile=profile,
        agent_source_sha256=baseline.binding.agent_source_sha256,
        target_hardware_sha256=baseline.binding.hardware_sha256,
        samples=tuple(sample(i * 0.5, 15 if i < 10 else 0) for i in range(60)),
        source_evidence_sha256="a" * 64,
        payload_bytes=1990921053,
        payload_files=22052,
        resume_verified=True,
        evidence_scope="OFFLINE_FIXTURE",
    )
    return baseline, data, root


def test_planner_distinct_changes_and_harness_first_binding(context):
    baseline, data, _ = context
    candidates = CandidatePlanner().propose_io_adaptation(baseline, data.profile)
    assert len(candidates) >= 10
    assert len({IOStrategy.from_controls(c.controls).model_dump_json() for c in candidates}) == len(
        candidates
    )
    for candidate in candidates:
        assert candidate.diff_from(baseline)
        assert candidate.binding.agent_source_sha256 == baseline.binding.agent_source_sha256
        assert candidate.binding.model_files == baseline.binding.model_files
        assert candidate.specification.argv == baseline.specification.argv
        assert not candidate.execution_authority


def test_safety_then_pareto_rejects_impossible_rate_and_selects_bound_review(context):
    baseline, data, _ = context
    evaluator = ExperimentEvaluator()
    candidates = CandidatePlanner().propose_io_adaptation(baseline, data.profile)
    rows = [evaluator.evaluate_io_candidate(c, data) for c in (baseline, *candidates)]
    decision = evaluator.select_io_candidates(rows)
    selected = next(
        c
        for c in candidates
        if content_hash(c.model_dump(mode="json")) == decision["review_candidate_sha256"]
    )
    strategy = IOStrategy.from_controls(selected.controls)
    assert strategy.stream_bytes_per_second == 2097152 and strategy.chunk_bytes == 262144
    for row in rows:
        controls = row.diagnostics["strategy"]
        if (
            controls["stream_bytes_per_second"] == 1048576
            or controls["fsync"] == "CHECKPOINT_ONLY"
            or controls["resume"] == "HARDLINK"
            or controls["parallel_files"] != 1
        ):
            assert row.candidate_sha256 in decision["rejected"]
    assert not decision["execution_authority"] and not decision["optimization_verified"]
    assert all(r.metrics["io_latency"] is None and r.metrics["inference_fps"] is None for r in rows)


def test_light_workload_uses_same_planner_with_different_feasible_rate(context):
    baseline, data, _ = context
    data = data.model_copy(update={"payload_bytes": 1024**2, "payload_files": 5})
    candidates = CandidatePlanner().propose_io_adaptation(baseline, data.profile)
    e = ExperimentEvaluator()
    decision = e.select_io_candidates(
        [e.evaluate_io_candidate(c, data) for c in (baseline, *candidates)]
    )
    selected = next(
        c
        for c in candidates
        if content_hash(c.model_dump(mode="json")) == decision["review_candidate_sha256"]
    )
    assert IOStrategy.from_controls(selected.controls).stream_bytes_per_second == 1048576


def test_campaign_sqlite_restart_does_not_rerun_or_accept_changed_context(context, monkeypatch):
    baseline, data, root = context
    manager = HarnessAdaptationCampaign(root / "io.sqlite", "io-fixture")
    cycle = manager.evaluate_io("cycle", baseline, data)
    proposal = {
        "protocol": "IO_ADAPTATION_PROPOSAL_V1",
        "input": data.model_dump(mode="json"),
        "cycle": cycle.model_dump(mode="json"),
        "execution_authority": False,
    }
    binding = io_runtime_binding(proposal)
    assert binding["strategy"]["stream_bytes_per_second"] == 2097152
    proposal["cycle"]["decision"]["review_candidate_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        io_runtime_binding(proposal)
    monkeypatch.setattr(CandidatePlanner, "propose_io_adaptation", lambda *_: pytest.fail("REPLAY"))
    assert manager.evaluate_io("cycle", baseline, data) == cycle
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        manager.evaluate_io("cycle", baseline, data.model_copy(update={"payload_bytes": 123}))


@pytest.mark.parametrize(
    "policy", ["STRICT_2", "BOUNDED_WAIT_2", "DURATION_2", "HOST_AND_WORKER_2"]
)
def test_historical_pressure_is_not_predicted_to_drop_due_to_pacing(policy):
    rows = [sample(i * 0.5, 5.1) for i in range(122)]
    result = replay_io_readiness(rows, IOStrategy(pressure=policy))
    assert result["state"] == "HALTED" and result["new_file_work_started"] == 0
    assert result["predicted_host_PSI"] is None


def test_transient_wait_normalizes_but_censored_wait_never_claims_success():
    rows = [sample(i * 0.5, 15 if i < 10 else 0) for i in range(60)]
    assert replay_io_readiness(rows, IOStrategy())["state"] == "PREPARED_IN_RECORDED_PREFIX"
    prefix = replay_io_readiness(rows[:15], IOStrategy())
    assert prefix["recording_censored"] and prefix["state"] == "WAITING"
    assert replay_io_readiness(rows, IOStrategy(pressure="STRICT_2"))["state"] == "HALTED"


@pytest.mark.parametrize(
    "fault",
    [
        "observer_alive",
        "supervisor_alive",
        "audit_ok",
        "checkpoint_ok",
        "deadline_expired",
        "approval_expired",
        "oom",
        "memory_full",
        "gap",
    ],
)
def test_wait_keeps_non_io_protections(fault):
    rows = [sample(0), sample(0.5)]
    if fault == "gap":
        rows[1] = rows[1].model_copy(update={"at": 4})
    else:
        rows[1] = rows[1].model_copy(
            update={
                fault: 1
                if fault == "oom"
                else 21
                if fault == "memory_full"
                else fault.endswith("expired")
            }
        )
    assert replay_io_readiness(rows, IOStrategy())["state"] == "HALTED"


def test_current_storage_is_bound_and_dynamic_counters_do_not_change_identity(tmp_path):
    first = inspect_storage_profile(tmp_path)
    second = inspect_storage_profile(tmp_path)
    assert (
        first.fingerprint == second.fingerprint
        and first.observations["physical_io_latency_seconds"] is None
    )
    if first.identity["windows_mount"] is False:
        require_storage_profile(first, tmp_path / "new-output")
        changed = first.model_copy(update={"identity": {**first.identity, "inode": 0}})
        with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
            require_storage_profile(changed, tmp_path / "new-output")
    with pytest.raises(ValueError, match="OUTPUT_BINDING"):
        require_storage_profile(first, tmp_path.parent / "other")


def test_opt_in_policy_requires_binding_and_preserves_legacy_thresholds():
    strategy = IOStrategy(
        chunk_bytes=262144, hash_buffer_bytes=262144, stream_bytes_per_second=2097152
    )
    binding = IOBinding(
        storage_sha256="a" * 64,
        hardware_sha256="b" * 64,
        candidate_sha256="c" * 64,
        strategy_sha256=content_hash(strategy.model_dump()),
    )
    with pytest.raises(ValidationError):
        PayloadResourcePolicy(maximum_stream_bytes_per_second=2097152)
    policy = PayloadResourcePolicy(
        io_strategy=strategy,
        io_binding=binding,
        independent_io_observation=True,
        cooperative_io=True,
        memory_profile="INERT_DEV_TEST_C20",
        hard_full_percent=20,
        pause_full_percent=10,
        sustained_full_pressure_seconds=15,
        maximum_readiness_wait_seconds=60,
        maximum_stream_bytes_per_second=2097152,
    )
    assert policy.resume_io_full_percent == 2 and policy.maximum_pause_seconds == 60
    legacy = PayloadResourcePolicy().model_dump()
    assert "io_strategy" not in legacy and "io_binding" not in legacy
    with pytest.raises(ValidationError):
        PayloadResourcePolicy(
            **{
                **policy.model_dump(),
                "io_binding": {**binding.model_dump(), "strategy_sha256": "0" * 64},
            }
        )


def test_tiny_payload_uses_configured_chunks_preserving_atomic_sha_and_record(bundle, monkeypatch):
    old, plan, *_ = bundle
    # A synthetic policy binding tests the data plane; this does not approve real Wheels.
    strategy = IOStrategy(
        chunk_bytes=65536, hash_buffer_bytes=65536, stream_bytes_per_second=2097152
    )
    binding = IOBinding(
        storage_sha256="a" * 64,
        hardware_sha256="b" * 64,
        candidate_sha256="c" * 64,
        strategy_sha256=content_hash(strategy.model_dump()),
    )
    policy = PayloadResourcePolicy(
        io_strategy=strategy,
        io_binding=binding,
        independent_io_observation=True,
        cooperative_io=True,
        memory_profile="INERT_DEV_TEST_C20",
        hard_full_percent=20,
        pause_full_percent=10,
        sustained_full_pressure_seconds=15,
        maximum_readiness_wait_seconds=60,
        maximum_stream_bytes_per_second=2097152,
    )
    recovery = WheelPayloadRecovery(old, plan, resource_policy=policy.model_dump())
    # Existing materializer requires a file gate for a resource-aware recovery.
    recovery.file_gate = lambda *_: None
    recovery.chunk_gate = lambda *_: None
    sizes = []
    from adaptive_agent_harness.porting.rootfs_io import TimedReader

    original = TimedReader.read

    def read(stream, size=-1):
        sizes.append(size)
        return original(stream, size)

    monkeypatch.setattr(TimedReader, "read", read)
    result = materialize_wheel_runtime_payload(
        old, plan, recovery=recovery, authorize=lambda _: True, observe=lambda *_: None
    )
    proof = verify_wheel_runtime_payload(
        old, plan, result, observe=lambda *_: None, hash_buffer_bytes=65536
    )
    assert proof["files_verified"] == 5 and 65536 in sizes
    assert not list(old.rglob("pending-*"))


def test_censored_recording_generates_longer_wait_without_predicting_recovery(context):
    baseline, data, root = context
    data = data.model_copy(update={"samples": tuple(sample(i * 0.5, 5.1) for i in range(122))})
    cycle = HarnessAdaptationCampaign(root / "pressure.sqlite", "pressure").evaluate_io(
        "historical-prefix", baseline, data
    )
    proposal = {
        "protocol": "IO_ADAPTATION_PROPOSAL_V1",
        "input": data.model_dump(mode="json"),
        "cycle": cycle.model_dump(mode="json"),
        "execution_authority": False,
    }
    binding = io_runtime_binding(proposal)
    assert binding["strategy"]["wait_seconds"] == 120
    assert not cycle.decision["historical_readiness"]
    chosen = next(
        o
        for o in cycle.observations
        if o.candidate_sha256 == cycle.decision["review_candidate_sha256"]
    )
    assert chosen.diagnostics["replay"]["recording_censored"]
    assert chosen.diagnostics["replay"]["predicted_host_PSI"] is None
    assert chosen.metrics["transfer_lower_bound"] + chosen.metrics["configured_wait_cap"] < 1800


@pytest.mark.parametrize("seconds", [120, 300])
def test_longer_wait_requires_new_exact_opt_in_and_keeps_runtime_deadline(seconds):
    from tests.unit.test_wheel_resource_control import Clock
    from tests.unit.test_wheel_resource_control import sample as resource_sample

    from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl

    with pytest.raises(ValidationError):
        PayloadResourcePolicy(maximum_readiness_wait_seconds=seconds)
    strategy = IOStrategy(wait_seconds=seconds, stream_bytes_per_second=2097152)
    policy = PayloadResourcePolicy(
        io_strategy=strategy,
        io_binding=IOBinding(
            storage_sha256="a" * 64,
            hardware_sha256="b" * 64,
            candidate_sha256="c" * 64,
            strategy_sha256=content_hash(strategy.model_dump()),
        ),
        independent_io_observation=True,
        cooperative_io=True,
        memory_profile="INERT_DEV_TEST_C20",
        hard_full_percent=20,
        pause_full_percent=10,
        sustained_full_pressure_seconds=15,
        maximum_readiness_wait_seconds=seconds,
        maximum_stream_bytes_per_second=2097152,
    )
    clock = Clock()

    def read():
        row = resource_sample()
        row["io_full_avg10"] = 5.1 if clock.now < 70 else 0
        row["host_io_PSI_total_us"] = {"full": 0, "some": 0}
        row["host_memory_PSI_total_us"] = {"full": 0, "some": 0}
        return row

    control = PayloadResourceControl(
        policy, sample=read, hard_check=clock.hard, deadline=1800, clock=clock, sleep=clock.sleep
    )
    assert control.preflight()["preflight_verified"]
    assert 80 <= clock.now < seconds and control.files_started == 0
    assert control.deadline == 1800 and len(clock.hard_checks) > 150
    assert policy.resume_io_full_percent == 2 and policy.maximum_io_seconds == 30
    clock = Clock()
    control = PayloadResourceControl(
        policy, sample=read, hard_check=clock.hard, deadline=20, clock=clock, sleep=clock.sleep
    )
    with pytest.raises(TimeoutError):
        control.preflight()
    assert control.state == "HALTED" and clock.now <= 20.5 and control.files_started == 0


def test_chat_io_intent_uses_registry_without_execution_authority():
    from adaptive_agent_harness.llm.project_chat import route
    from adaptive_agent_harness.llm.tools import PACKAGE_TOOLS

    assert route("스토리지 I/O 적응 후보 평가해줘") == (
        "inspect_io_adaptation",
        "evaluate_io_adaptation",
    )
    assert route("Storage I/O 후보 보여줘") == ("inspect_io_adaptation",)
    assert "inspect_io_adaptation" not in PACKAGE_TOOLS
    assert "evaluate_io_adaptation" in PACKAGE_TOOLS


@pytest.mark.parametrize("memory_tolerance_bytes", [None, 8192])
def test_tiny_review_binds_selected_io_strategy_storage_payload_and_new_approval(
    context, bundle, tmp_path, memory_tolerance_bytes
):
    import json

    from scripts import prepare_wheel_payload_policy_review as prep
    from scripts import run_wheel_payload_materialization as runner

    baseline, data, root = context
    _, plan, *_ = bundle
    data = data.model_copy(
        update={
            "profile": inspect_storage_profile(
                tmp_path, memory_tolerance_bytes=memory_tolerance_bytes
            ),
            "samples": tuple(sample(i * 0.5, 5.1) for i in range(122)),
            "payload_bytes": plan["payload_bytes"],
            "payload_files": plan["payload_unique_files"],
        }
    )
    cycle = HarnessAdaptationCampaign(root / "review.sqlite", "review").evaluate_io(
        "review", baseline, data
    )
    proposal = root / "proposal.json"
    proposal.write_text(
        json.dumps(
            {
                "protocol": "IO_ADAPTATION_PROPOSAL_V1",
                "input": data.model_dump(mode="json"),
                "cycle": cycle.model_dump(mode="json"),
                "execution_authority": False,
            }
        )
    )
    result = prep.prepare(
        tmp_path / "io-review",
        source_plan=plan,
        synthetic=True,
        supervised=True,
        resource_aware=True,
        checkpoint_every=64,
        cooperative_io=True,
        independent_io_observation=True,
        readiness_wait_seconds=60,
        memory_profile="INERT_DEV_TEST_C20",
        io_adaptation_path=proposal,
    )
    path = tmp_path / "io-review/review-final/execution-approval-request.json"
    reviewed, _, _, grants = runner.validate(path, result["review_sha256"])
    assert grants == {}
    policy = reviewed["scope"]["resource_policy"]
    assert policy["maximum_readiness_wait_seconds"] == 120
    assert policy["io_binding"]["storage_sha256"] == data.profile.fingerprint
    assert reviewed["scope"]["maximum_attempts"] == 1
    assert reviewed["scope"]["maximum_seconds"] == 1800
    assert not (path.parent / "execution").exists()
    pinned = path.parent / "io-adaptation-proposal.json"
    pinned.write_text(pinned.read_text() + " ")
    with pytest.raises(ValueError, match="FILE_SHA_CHANGED"):
        runner.validate(path, result["review_sha256"])
