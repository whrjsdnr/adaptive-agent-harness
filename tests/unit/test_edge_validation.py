"""R1 evidence and persistent reservation boundaries; never start Docker or MOG2."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from adaptive_agent_harness.benchmark.paired import schedule
from adaptive_agent_harness.benchmark.vision_paired import analyze_vision_trial
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.edge_validation import EdgeBenchmarkPlan, EdgeBenchmarkRecord
from adaptive_agent_harness.runtime.edge_validation import (
    EdgeValidationAuthority,
    EdgeValidationSessionPolicy,
)
from adaptive_agent_harness.runtime.vision_standalone import approval_subjects


def plan():
    return EdgeBenchmarkPlan(
        source_sha256="1" * 64,
        input_sha256="2" * 64,
        image_id="3" * 64,
        dependency_lock_sha256="4" * 64,
        measurement_sha256="5" * 64,
        baseline_configuration_sha256="a" * 64,
        candidate_configuration_sha256="b" * 64,
        candidate_evidence_sha256="c" * 64,
        candidate_ram_bytes=2 * 1024**3,
    )


def records(p, *, measured=False, improvement=True):
    output, start = [], 0.0
    for i, (arm, block, warmup) in enumerate(schedule(5)):
        wall = 2.0 if arm == "A" or not improvement else 1.5
        output.append(
            EdgeBenchmarkRecord(
                run_id=uuid4(),
                order=i,
                arm=arm,
                block=block,
                warmup=warmup,
                evidence="MEASURED" if measured else "SIMULATED",
                **{
                    k: getattr(p, k)
                    for k in (
                        "source_sha256",
                        "input_sha256",
                        "image_id",
                        "dependency_lock_sha256",
                        "measurement_sha256",
                    )
                },
                configuration_sha256=p.baseline_configuration_sha256
                if arm == "A"
                else p.candidate_configuration_sha256,
                receipt_sha256=f"{i:064x}",
                functional_output_sha256="f" * 64,
                raw_output_sha256=f"{i + 22:064x}",
                started_monotonic=start,
                completed_monotonic=start + wall,
                wall_seconds=wall,
                cpu_seconds_final=wall,
                lifetime_peak_rss_bytes=128 * 1024**2,
                lifetime_peak_rss_swap_bytes=128 * 1024**2,
                kernel_swap_disabled=True,
                processed_frames=120,
                storage_bytes=40 * 1024**2,
                queue_drops=0,
                exit_code=0,
                timed_out=False,
                oom=False,
                output_schema_verified=True,
                resource_limits_verified=True,
                audit_verified=True,
                independent_restore_verified=True,
                cleanup_verified=True,
            )
        )
        start += wall + 0.1
    return tuple(output)


def changed(rows, i=0, **updates):
    row = EdgeBenchmarkRecord.model_validate(rows[i].model_dump() | updates)
    return (*rows[:i], row, *rows[i + 1 :])


def test_statistics_use_whole_blocks_and_run_latency_scope():
    p = plan()
    result = analyze_vision_trial(p, records(p, measured=True))
    assert result["benchmark_live_verified"] and result["optimization_verified"]
    assert result["statistics"]["bootstrap_unit"] == "WHOLE_ABBA_BLOCK"
    assert result["baseline"]["runs"] == result["adapted"]["runs"] == 10
    assert result["baseline"]["latency_p50_seconds"] == 2
    assert result["baseline"]["throughput_frames_per_second"] == 60
    assert result["baseline"]["queue_drops"] == 0
    assert result["latency_scope"] == "AGENT_PROCESS_START_TO_REAP"


def test_simulation_is_not_live_and_no_improvement_is_not_optimization():
    p = plan()
    assert analyze_vision_trial(p, records(p))["status"] == "HOLD"
    result = analyze_vision_trial(p, records(p, measured=True, improvement=False))
    assert result["status"] == "ADAPTATION_EVALUATED"
    assert not result["optimization_verified"]


@pytest.mark.parametrize(
    "updates",
    [
        {"cpu_seconds_final": None},
        {"lifetime_peak_rss_bytes": None},
        {"kernel_swap_disabled": None},
        {"processed_frames": 119},
        {"oom": True},
        {"timed_out": True},
        {"exit_code": 255},
        {"audit_verified": False},
        {"independent_restore_verified": False},
        {"cleanup_verified": False},
        {"output_schema_verified": False},
        {"resource_limits_verified": False},
        {"functional_output_sha256": "e" * 64},
        {"storage_bytes": 65 * 1024**2},
        {"lifetime_peak_rss_swap_bytes": 4 * 1024**3},
        {"queue_drops": None},
        {"queue_drops": 1},
    ],
)
def test_missing_or_failed_evidence_holds_without_dropping_run(updates):
    p = plan()
    result = analyze_vision_trial(p, changed(records(p, measured=True), **updates))
    assert result["status"] == "HOLD" and result["recorded_runs"] == 22
    assert result["statistics"] is None and not result["optimization_verified"]


@pytest.mark.parametrize(
    "updates",
    [
        {"source_sha256": "9" * 64},
        {"input_sha256": "9" * 64},
        {"measurement_sha256": "9" * 64},
        {"configuration_sha256": "9" * 64},
        {"warmup": False},
        {"order": 1},
    ],
)
def test_changed_conditions_or_order_rejected(updates):
    p = plan()
    with pytest.raises(ValueError):
        analyze_vision_trial(p, changed(records(p), **updates))


def test_partial_or_duplicate_trial_rejected_or_held():
    p = plan()
    rows = records(p)
    assert analyze_vision_trial(p, rows[:21])["status"] == "HOLD"
    with pytest.raises(ValueError, match="DUPLICATE"):
        analyze_vision_trial(p, changed(rows, 1, run_id=rows[0].run_id))
    assert analyze_vision_trial(p, ())["baseline"]["mean_cpu_seconds"] is None


def authority_args(tmp_path):
    now = datetime.now(UTC)
    scope = {"protocol": "PHASE17_R1_TEST_ONLY", "session_id": str(uuid4())}
    policy = EdgeValidationSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(hours=8),
        review_sha256="a" * 64,
        scope_sha256=content_hash(scope),
    )
    grants = [
        dict(
            action=action,
            subject_sha256=subject,
            status="APPROVED",
            approved_by="INERT_UNIT_FIXTURE",
            expires_at=policy.expires_at.isoformat(),
            review_sha256=policy.review_sha256,
        )
        for action, subject in approval_subjects(scope).items()
    ]
    return policy, {"scope": scope, "grants": grants}


def reserve(a, phase="probe", **kwargs):
    return a.reserve_operation(phase, revision_sha256="b" * 64, rationale="Fixture", **kwargs)


def test_unapproved_open_creates_no_ledger(tmp_path):
    p, args = authority_args(tmp_path)
    args["grants"][0]["status"] = "REQUESTED"
    path = tmp_path / "session.sqlite"
    with pytest.raises(ValueError):
        EdgeValidationAuthority(path, p, create=True, **args)
    assert not path.exists()


def test_budget_persists_and_pending_blocks_restart_dispatch(tmp_path):
    p, args = authority_args(tmp_path)
    path = tmp_path / "session.sqlite"
    a = EdgeValidationAuthority(path, p, create=True, **args)
    run = reserve(a)
    a.close()
    a = EdgeValidationAuthority(path, p, **args)
    try:
        assert a.counts() == {"probe": 1, "benchmark": 0, "harness": 0, "scheduler": 0}
        with pytest.raises(ValueError, match="PENDING"):
            reserve(a)
        a.settle_phase(run, "d" * 64, accepted=False)
        for _ in range(4):
            a.settle_phase(reserve(a), "d" * 64, accepted=True)
        with pytest.raises(ValueError, match="BUDGET"):
            reserve(a)
        assert a.counts()["probe"] == 5
    finally:
        a.close()


def test_operations_have_independent_counters_and_abi_gate(tmp_path):
    p, args = authority_args(tmp_path)
    a = EdgeValidationAuthority(tmp_path / "s.sqlite", p, create=True, **args)
    try:
        with pytest.raises(ValueError, match="ABI_REQUIRED"):
            reserve(a, "benchmark")
        a.settle_phase(reserve(a), "d" * 64, accepted=True)
        for phase in ("harness", "scheduler"):
            for _ in range(5):
                a.settle_phase(reserve(a, phase), "d" * 64, accepted=True)
            with pytest.raises(ValueError, match="BUDGET"):
                reserve(a, phase)
        for i, expected in enumerate(schedule(5)):
            run = reserve(a, "benchmark")
            e = a.snapshot()["events"][-1]
            assert (e["arm"], e["block"], e["warmup"]) == expected and e["order"] == i
            a.settle_phase(run, "d" * 64, accepted=True)
        with pytest.raises(ValueError, match="BUDGET"):
            reserve(a, "benchmark")
        with pytest.raises(ValueError, match="AGGREGATE_RESTORE"):
            a.complete("d" * 64)
        a._append({"kind": "R1_AGGREGATE", "sha256": "e" * 64, "restore_sha256": "f" * 64})
        a.complete("d" * 64)
        with pytest.raises(ValueError, match="STOPPED"):
            reserve(a)
    finally:
        a.close()


def test_protective_failure_remains_halted_and_legacy_reserve_blocked(tmp_path):
    p, args = authority_args(tmp_path)
    path = tmp_path / "s.sqlite"
    a = EdgeValidationAuthority(path, p, create=True, **args)
    a.settle_phase(reserve(a), "d" * 64, accepted=False, safety_failure="OOM")
    a.close()
    a = EdgeValidationAuthority(path, p, **args)
    try:
        assert a.snapshot()["halted"]
        with pytest.raises(ValueError, match="STOPPED"):
            reserve(a)
        with pytest.raises(ValueError, match="COUNTERS"):
            a.reserve_phase("probe")
        with pytest.raises(ValueError, match="FORBIDDEN"):
            a.reserve(None)
        with pytest.raises(ValueError, match="INCOMPLETE"):
            a.complete("d" * 64)
    finally:
        a.close()


def test_expired_or_changed_scope_denied_before_open(tmp_path):
    p, args = authority_args(tmp_path)
    with pytest.raises(ValueError):
        EdgeValidationAuthority(tmp_path / "s.sqlite", p, create=True, now=p.expires_at, **args)
    args["scope"]["changed"] = True
    with pytest.raises(ValueError, match="SCOPE_CHANGED"):
        EdgeValidationAuthority(tmp_path / "s.sqlite", p, create=True, **args)
    assert not (tmp_path / "s.sqlite").exists()


def test_readonly_chain_restore(tmp_path):
    import sqlite3

    p, args = authority_args(tmp_path)
    path = tmp_path / "s.sqlite"
    a = EdgeValidationAuthority(path, p, create=True, **args)
    a.settle_phase(reserve(a), "d" * 64, accepted=True)
    expected = a.snapshot()["head"]
    a.close()
    a = EdgeValidationAuthority.__new__(EdgeValidationAuthority)
    a.path, a.policy = path, p
    a.db = sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)
    try:
        restored = a.snapshot()
        with pytest.raises(sqlite3.OperationalError):
            a._append({"kind": "SHOULD_NOT_WRITE"})
    finally:
        a.close()
    assert restored["head"] == expected and restored["chain_verified"] and restored["used"] == 1


def test_wait4_measurement_uses_final_cpu_and_kernel_lifetime_rss(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from adaptive_agent_harness.runtime.child_measurement import MeasuredChild

    fake = SimpleNamespace(pid=12345, args=["inert"], returncode=None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: fake)
    monkeypatch.setattr(
        "os.wait4",
        lambda *a: (12345, 0, SimpleNamespace(ru_utime=0.25, ru_stime=0.125, ru_maxrss=32)),
    )
    process = MeasuredChild(["inert"], cwd=tmp_path)
    assert process.wait(timeout=10) == 0
    measured = process.measurement
    assert process.poll() == 0 and process.measurement is measured
    assert measured["cpu_seconds_final"] == 0.375 and measured["lifetime_peak_rss_bytes"] == 32768
    assert measured["wall_seconds"] > 0 and "NOT_AGGREGATE_TREE" in measured["memory_scope"]


def test_child_timeout_remains_failure_and_can_be_reaped(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from adaptive_agent_harness.runtime.child_measurement import MeasuredChild

    fake = SimpleNamespace(pid=12345, args=["inert"], returncode=None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: fake)
    monkeypatch.setattr("os.wait4", lambda *a: (0, 0, None))
    process = MeasuredChild(["inert"], cwd=tmp_path)
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(timeout=0)
    signals = []
    monkeypatch.setattr("os.kill", lambda *a: signals.append(a))
    process.kill()
    assert signals[0][0] == 12345
    monkeypatch.setattr(
        "os.wait4", lambda *a: (12345, 9, SimpleNamespace(ru_utime=0.1, ru_stime=0.1, ru_maxrss=1))
    )
    assert process.wait(timeout=3) != 0
    assert process.measurement["exit_code"] != 0


def test_guest_measurement_revision_preserves_agent_argv_and_mount_checks():
    from pathlib import Path

    from scripts.prepare_edge_validation_review import measured_guest

    source = Path("scripts/vision_standalone_guest.py").read_bytes()
    revised = measured_guest(source)
    compile(revised, "guest.py", "exec")
    assert b'cwd="/work"' in revised and b"process = MeasuredChild.from_agent_plan(" in revised
    assert (
        b"lifetime_peak_rss_swap_bytes" in revised and b"/sys/fs/cgroup/memory.swap.max" in revised
    )
    assert b"argv = agent_execution_argv(plan)" in revised and b"verify_runtime_versions" in revised
    assert b'"PYTHONSAFEPATH"' in revised and b'"noexec"' in revised
    assert Path("scripts/vision_standalone_guest.py").read_bytes() == source
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        measured_guest(revised)


def test_edge_commands_only_change_approved_ram_and_library_path():
    from adaptive_agent_harness.porting.edge_validation_review import edge_command

    scope = {
        "session_id": "inert-fixture",
        "mounts": {"/fixture": "/opt/vision-runtime"},
        "library_search_path": "/opt/vision-runtime/libs",
    }
    a = edge_command(scope, "agent", 3 * 1024**3)
    b = edge_command(scope, "agent", 2 * 1024**3)
    assert [i for i, pair in enumerate(zip(a, b, strict=True)) if pair[0] != pair[1]] == [
        a.index("--memory") + 1,
        a.index("--memory-swap") + 1,
    ]
    assert a[a.index("--network") + 1] == "none" and "--read-only" in a
    assert a[a.index("--user") + 1] == "65532:65532" and "--cap-drop" in a
    assert "noexec" in a[a.index("--tmpfs") + 1]
    with pytest.raises(ValueError, match="RAM_OUT_OF_SCOPE"):
        edge_command(scope, "agent", 4 * 1024**3)


def test_new_dispatch_requires_external_grants_before_docker(tmp_path, monkeypatch):
    import json

    from scripts import run_vision_integrated_review as driver

    scope = {"protocol": "INERT_R1_FIXTURE", "execution_root": str(tmp_path / "execution")}
    review = tmp_path / "review.json"
    review.write_text(json.dumps({"scope": scope}))
    authorization = tmp_path / "authorization.json"
    authorization.write_text(json.dumps({"grants": []}))
    monkeypatch.setattr(driver, "EDGE", True)
    monkeypatch.setattr(driver, "CAMERA", False)
    monkeypatch.setattr(driver, "REVIEW", review)
    monkeypatch.setattr(driver, "REVIEW_SHA", "a" * 64)
    monkeypatch.setattr(driver, "validate_review", lambda *a: {"scope": scope})
    monkeypatch.setenv("AAH_EDGE_AUTHORIZATION", str(authorization))
    monkeypatch.setattr(driver, "DockerCLI", lambda **k: pytest.fail("Unauthorized Docker access"))
    with pytest.raises(ValueError, match="FOUR_GRANTS"):
        driver.main()
    assert not (tmp_path / "execution").exists()


def test_functional_projection_preserves_state_and_rejects_new_schema(tmp_path):
    import json

    from adaptive_agent_harness.porting.edge_validation_results import functional_projection

    projection = {}
    for name in ("benchmark_raw.csv", "benchmark_summary.csv"):
        (tmp_path / name).write_text("run_id,state,time\none,clear,1.0\n")
        projection[name] = {"columns": ["run_id", "state", "time"], "retained": ["state"]}
    config = {
        "config": {
            "recording_dir": "/work/results/runs/" + tmp_path.name + "/clips",
            "mock_detection": False,
        }
    }
    (tmp_path / "effective_config.json").write_text(json.dumps(config))
    (tmp_path / "status.json").write_text('{"processed_frames":120}')
    (tmp_path / "events.csv").write_text("event\n")
    (tmp_path / "clips.csv").write_text("clip\n")
    first = functional_projection(tmp_path, projection)
    (tmp_path / "benchmark_raw.csv").write_text("run_id,state,time\ntwo,clear,2.0\n")
    assert functional_projection(tmp_path, projection) == first
    (tmp_path / "benchmark_raw.csv").write_text("run_id,state,time\ntwo,alert,2.0\n")
    assert functional_projection(tmp_path, projection) != first
    (tmp_path / "benchmark_raw.csv").write_text("run_id,state,time,new\ntwo,alert,2.0,x\n")
    with pytest.raises(ValueError, match="HEADER_CHANGED"):
        functional_projection(tmp_path, projection)


def test_candidate_planning_uses_existing_planner_with_source_bound_baseline(
    tmp_path, container_inputs, monkeypatch
):
    import json

    from adaptive_agent_harness.contracts.profiles import ResourceLimits
    from adaptive_agent_harness.porting import edge_validation_results as results
    from adaptive_agent_harness.porting.manager import PortingManager

    agent, target, host, _, request = container_inputs
    request = request.model_copy(
        update={"resource_limits": ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3)}
    )
    packages = tmp_path / "packages"
    packages.mkdir()
    binding = PortingManager().onboard_agent(
        Path(agent.source.root),
        host=host,
        target=target,
        request=request,
        requirements=agent.requirements,
        output_root=packages,
    )
    binding_path = tmp_path / "binding.json"
    binding_path.write_text(binding.model_dump_json())
    proof = {
        "operation": "harness",
        "receipt_sha256": "e" * 64,
        "outcome": {"run_id": str(uuid4())},
        "measurement": {
            "kernel_swap_disabled": True,
            "lifetime_peak_rss_bytes": 10 * 1024**2,
            "wall_seconds": 1.0,
            "cpu_seconds_final": 0.5,
            "cgroup_memory_peak_at_agent_reap_bytes": 100 * 1024**2,
        },
    }
    monkeypatch.setattr(results, "accepted_operation", lambda *a: proof)
    (tmp_path / "container-resources.json").write_text(
        json.dumps({"samples": [{"values": {"memory.peak": "104857600\n"}}]})
    )
    review = {
        "environment_sha256": "c" * 64,
        "scope": {
            "harness_binding": str(binding_path),
            "input_sha256": "a" * 64,
            "measurement_sha256": "b" * 64,
            "static_lock_sha256": "d" * 64,
            "runtime_manifest_sha256": "e" * 64,
        },
    }
    planned = results.plan_memory_candidate(tmp_path, review)
    assert planned["planner"]["patch"]["field"] == "resource_limits.ram_bytes"
    assert planned["planner"]["patch"]["after"] == 2 * 1024**3
    assert (
        planned["measured_baseline"]["agent_source_sha256"] == binding.agent.source.content_sha256
    )
    assert not planned["optimization_verified"]
    proof["measurement"].pop("cgroup_memory_peak_at_agent_reap_bytes")
    with pytest.raises(ValueError, match="HEADROOM_UNKNOWN"):
        results.plan_memory_candidate(tmp_path, review)


@pytest.mark.parametrize(
    ("records", "stderr", "expected"),
    [
        ([{"stage": "runtime-bytes", "status": "FAILED"}], "", "INTEGRITY"),
        ([{"stage": "agent-bytes", "status": "FAILED"}], "", "INTEGRITY"),
        ([{"stage": "imports-mounts", "status": "FAILED"}], "", "OWNERSHIP"),
        ([{"stage": "runtime-bytes", "status": "PASS"}], "", "CLEANUP"),
        ([], "VISION_INPUT_CHANGED", "INTEGRITY"),
        ([], "VISION_OUTPUT_LINK", "INTEGRITY"),
        ([], "CLEANUP_R1_GUEST_FAILED", "CLEANUP"),
        ([], "VISION_AGENT_TIME_OR_STORAGE_LIMIT", "RESOURCE"),
        ([], "MemoryError", "RESOURCE"),
        (
            [
                {"stage": "runtime-bytes", "status": "PASS"},
                {"stage": "guest-cleanup", "status": "PASS"},
                {"stage": "schema", "status": "FAILED", "error": "ordinary Schema bug"},
            ],
            "",
            None,
        ),
        ([], "ordinary CLI usage error", None),
    ],
)
def test_guest_failure_classification_preserves_protection_without_fake_audit_error(
    records, stderr, expected
):
    from adaptive_agent_harness.porting.edge_validation_results import guest_protection_failure

    result = guest_protection_failure(records, stderr)
    if expected is None:
        assert result is None
    else:
        assert result.startswith(expected) and "AUDIT" not in result


def test_owned_work_cleanup_keeps_input_and_does_not_follow_symlink(tmp_path):
    from adaptive_agent_harness.runtime.child_measurement import cleanup_owned_work

    root = tmp_path / "work"
    root.mkdir()
    (root / "input").mkdir()
    (root / "input/video").write_bytes(b"input")
    outside = tmp_path / "preserved"
    outside.write_bytes(b"outside")
    (root / "link").symlink_to(outside)
    (root / "outputs").mkdir()
    (root / "outputs/x").write_bytes(b"output")
    assert cleanup_owned_work(root)["owned_work_removed"]
    assert list(p.name for p in root.iterdir()) == ["input"]
    assert outside.read_bytes() == b"outside" and (root / "input/video").read_bytes() == b"input"


def test_guest_cleanup_failure_is_explicit_protective_error(tmp_path, monkeypatch):
    from adaptive_agent_harness.runtime.child_measurement import cleanup_owned_work

    (tmp_path / "outputs").mkdir()

    def denied(*args):
        raise PermissionError("inert injected permission failure")

    monkeypatch.setattr("shutil.rmtree", denied)
    with pytest.raises(RuntimeError, match="CLEANUP_R1_GUEST_FAILED"):
        cleanup_owned_work(tmp_path)


def test_scheduler_checkpoint_before_start_preserves_unknown_reservation():
    from scripts.run_edge_validation import manager

    from adaptive_agent_harness.contracts.profiles import ResourceLimits
    from adaptive_agent_harness.contracts.scheduling import HarnessQueueRequest
    from adaptive_agent_harness.orchestration.state_codec import capture_host, restore_host

    host = manager()
    snapshots = []

    class InertHandle:
        def start(self):
            snapshots.append(capture_host(host, datetime.now(UTC)))

        def stop(self):
            return True

    request = HarnessQueueRequest(
        harness_id=uuid4(),
        run_id=uuid4(),
        priority=2,
        limits=ResourceLimits(cpu_cores=2, ram_bytes=3 * 1024**3),
    )
    host.submit(request, InertHandle())
    host.dispatch_next()
    recovered = manager()
    restore_host(recovered, snapshots[0], recovered=True)
    assert recovered.resource_snapshot().reservations
    assert recovered.list()[0].state == "UNKNOWN"
    host.finish(request.run_id, exit_code=0)
    assert not host.resource_snapshot().reservations
