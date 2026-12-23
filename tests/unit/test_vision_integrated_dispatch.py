"""Host-only dispatch preparation checks; never Docker or Agent execution."""

from pathlib import Path

import pytest
from scripts.run_vision_integrated_review import host_sampler, sample_or_confirm_exit

from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler


def test_sealed_standalone_requires_external_grants_before_host_preflight(tmp_path, monkeypatch):
    import json

    from scripts import run_vision_integrated_review as dispatch

    review = tmp_path / "review.json"
    data = {
        "scope": {
            "execution_root": str(tmp_path / "execution"),
            "protocol": "VISION_STANDALONE_INTEGRATED_DEV_TEST_V1",
            "sealed_standalone_execution": True,
        }
    }
    review.write_text(json.dumps(data))
    monkeypatch.setattr(dispatch, "STANDALONE", True)
    monkeypatch.setattr(dispatch, "REVIEW", review)
    monkeypatch.setattr(dispatch, "validate_review", lambda *_: data)
    monkeypatch.setenv("AAH_STANDALONE_AUTHORIZATION", str(tmp_path / "absent.json"))

    def forbidden(*_):
        pytest.fail("Host preflight must not precede external consent")

    monkeypatch.setattr(dispatch, "host_sampler", forbidden)
    with pytest.raises(FileNotFoundError):
        dispatch.main()
    assert not (tmp_path / "execution").exists()


def test_sealed_guest_keeps_original_input_outside_writable_budget(tmp_path):
    import ast

    from scripts.prepare_edge_validation_review import measured_guest

    source = Path("scripts/vision_standalone_guest.py").read_bytes()
    transformed = measured_guest(source)
    tree = ast.parse(transformed)
    assignment = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and any(isinstance(t, ast.Name) and t.id == "total" for t in node.targets)
    )
    work = tmp_path / "work"
    (work / "input").mkdir(parents=True)
    with (work / "input/video.avi").open("wb") as stream:
        stream.truncate(38 * 1024**2)
    (work / "output").write_bytes(b"result")

    # Exercise the sealed accounting expression against real files, without Agent/Docker.
    class WorkPath:
        def __new__(cls, value):
            return work if value == "/work" else Path(value)

    expression = ast.Expression(assignment.value)
    # Replace the fixed excluded path solely in this isolated temporary fixture.
    expression = ast.parse(
        ast.unparse(expression).replace("/work/input", str(work / "input")), mode="eval"
    )
    assert eval(compile(expression, "accounting", "eval"), {"Path": WorkPath}) == 6
    assert b'plan, cwd="/work"' in transformed
    assert b"cleanup_owned_work" in transformed
    assert Path("scripts/vision_standalone_guest.py").read_bytes() == source


def test_sampling_exit_race_preserves_actual_exit_for_journal_validation():
    running = {"State": {"Running": True, "Pid": 123}}
    for exit_code in (0, 1, 137):
        final = {"State": {"Running": False, "Pid": 0, "ExitCode": exit_code}}

        def missing(_state):
            raise FileNotFoundError("/proc/123/cgroup")

        assert sample_or_confirm_exit(running, missing, lambda final=final: final) is final


def test_missing_running_cgroup_is_protected_and_other_errors_propagate():
    running = {"State": {"Running": True, "Pid": 123}}

    def missing(_state):
        raise FileNotFoundError("/proc/123/cgroup")

    with pytest.raises(RuntimeError, match="RESOURCE_CGROUP_OBSERVATION_MISSING"):
        sample_or_confirm_exit(running, missing, lambda: running)

    def forbidden(_state):
        raise PermissionError("cgroup")

    with pytest.raises(PermissionError):
        sample_or_confirm_exit(running, forbidden, lambda: running)


def test_successful_sample_does_not_reinspect_or_hide_inspect_failure():
    running = {"State": {"Running": True, "Pid": 123}}
    seen = []

    def unexpected():
        raise ValueError("OWNERSHIP_ID")

    assert sample_or_confirm_exit(running, seen.append, unexpected) is None
    assert seen == [running]

    def missing(_state):
        raise FileNotFoundError("cgroup")

    with pytest.raises(ValueError, match="OWNERSHIP_ID"):
        sample_or_confirm_exit(running, missing, unexpected)


def test_shared_sampler_requires_verified_absolute_output_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    output = Path("output")
    output.mkdir()
    with pytest.raises(ValueError, match="BUILDKIT_DISK_ROOT_UNVERIFIED"):
        LinuxBuildHostSampler((output,))
    sampler = host_sampler(output)
    assert sampler.disk_roots == (output.absolute(),)
    assert sampler.sample().disk_free_bytes[str(output.absolute())] > 0


def test_missing_output_root_is_still_rejected(tmp_path):
    with pytest.raises(ValueError, match="BUILDKIT_DISK_ROOT_UNVERIFIED"):
        host_sampler(tmp_path / "missing")


def test_storage_revision_excludes_ro_input_without_changing_protected_files():
    import hashlib

    from scripts.run_vision_integrated_review import storage_guard_revision

    source = Path("scripts/vision_standalone_guest.py").read_bytes()
    before = hashlib.sha256(source).hexdigest()
    revised = storage_guard_revision(source)
    assert b'not p.is_relative_to("/work/input")' in revised
    assert (
        hashlib.sha256(Path("scripts/vision_standalone_guest.py").read_bytes()).hexdigest()
        == before
    )
    assert b"time.monotonic() - started > 120 or total > 16 * 1024**2" in revised
    assert b'"max_bytes"' not in revised  # Existing Collector default8MiB remains unchanged.
    with pytest.raises(ValueError, match="CONTEXT_CHANGED"):
        storage_guard_revision(revised)


def test_readonly_input_size_explains_false_positive(tmp_path):
    input_root = tmp_path / "input"
    input_root.mkdir()
    video = input_root / "input.avi"
    with video.open("wb") as f:
        f.truncate(39816232)
    (tmp_path / "agent.log").write_bytes(b"log")
    prior = sum(p.stat().st_size for p in tmp_path.rglob("*") if p.is_file())
    writable = sum(
        p.stat().st_size
        for p in tmp_path.rglob("*")
        if p.is_file() and not p.is_relative_to(input_root)
    )
    assert prior > 16 * 1024**2 and writable == 3
    assert video.stat().st_size + 16 * 1024**2 < 64 * 1024**2


def test_guest_revision_keeps_phase_and_plan_and_exact_source(tmp_path):
    import hashlib

    from scripts.run_vision_integrated_review import guest_revision_command

    source = Path("scripts/vision_standalone_guest.py").read_bytes()
    (tmp_path / "vision_standalone_guest.py").write_bytes(source)
    review = {
        "scope": {"support_root": str(tmp_path), "image_id": "image"},
        "support_manifest": {
            "vision_standalone_guest.py": {"sha256": hashlib.sha256(source).hexdigest()}
        },
    }
    revised, proof = guest_revision_command(
        ["create", "image", "-B", "guest.py", "agent", "plan.json"], review
    )
    assert revised[-2:] == ["agent", "plan.json"]
    assert revised[2:4] == ["-B", "-c"]
    compile(revised[4], "bootstrap", "exec")
    assert proof["original_support_and_payload_bytes_unchanged"]


def test_cwd_revision_bootstrap_is_exact_and_does_not_change_agent_source(tmp_path, monkeypatch):
    import hashlib

    from scripts.run_vision_integrated_review import guest_revision_command

    source = Path("scripts/vision_standalone_guest.py").read_bytes()
    (tmp_path / "vision_standalone_guest.py").write_bytes(source)
    review = {
        "scope": {"support_root": str(tmp_path), "image_id": "image"},
        "support_manifest": {
            "vision_standalone_guest.py": {"sha256": hashlib.sha256(source).hexdigest()}
        },
    }
    monkeypatch.setenv("AAH_CWD_RECOVERY", "1")
    argv, proof = guest_revision_command(
        ["create", "image", "-B", "guest.py", "agent", "plan.json"], review
    )
    compile(argv[4], "bootstrap", "exec")
    assert 'cwd="/work"' in argv[4]
    assert argv[-2:] == ["agent", "plan.json"]
    assert (tmp_path / "vision_standalone_guest.py").read_bytes() == source
    assert proof["original_support_and_payload_bytes_unchanged"]


def test_cwd_only_recovery_reuses_abi_but_never_resets_budgets(tmp_path):
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.runtime.vision_standalone import (
        VisionStandaloneAuthority,
        VisionStandaloneSessionPolicy,
    )

    now = datetime.now(UTC)
    policy = VisionStandaloneSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(seconds=1800),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
    )
    authority = VisionStandaloneAuthority(tmp_path / "ledger.sqlite", policy, create=True)
    for _ in range(3):
        run = authority.reserve_phase("probe", rationale="fixture", revision_sha256="c" * 64)
        authority.settle_phase(run, "d" * 64, accepted=True)
    before = (
        b'argv, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
    )
    after = before.replace(b'cwd="/opt/agent"', b'cwd="/work"')
    with pytest.raises(ValueError, match="CWD_ONLY_REVISION"):
        authority.reserve_cwd_recovery(
            rationale="forbidden other changes",
            revision_sha256="e" * 64,
            probe_revision_sha256="c" * 64,
            before=before,
            after=after + b"other changes",
        )
    for _ in range(3):
        run = authority.reserve_cwd_recovery(
            rationale="only cwd",
            revision_sha256="e" * 64,
            probe_revision_sha256="c" * 64,
            before=before,
            after=after,
        )
        authority.settle_phase(run, "f" * 64, accepted=False)
    assert authority.snapshot()["used"] == 6
    with pytest.raises(ValueError, match="BUDGET"):
        authority.reserve_cwd_recovery(
            rationale="no reset",
            revision_sha256="e" * 64,
            probe_revision_sha256="c" * 64,
            before=before,
            after=after,
        )
    authority.close()


def test_host_pressure_does_not_invent_an_audit_drain_failure():
    from scripts.run_vision_integrated_review import verify_final_audit

    observed = {
        "verified": False,
        "first_failure": "HOST_MEMORY_PRESSURE",
        "audit": dict(
            error=None,
            thread_stopped=True,
            delivery_complete=True,
            pending=0,
            enqueued=62,
            committed=62,
            rejected=0,
            uncommitted_events=[],
            storage_finalization={"verified": True},
        ),
    }
    verify_final_audit(observed)
    assert not observed["verified"] and observed["first_failure"] == "HOST_MEMORY_PRESSURE"
    for change in [
        dict(error="writer failed"),
        dict(pending=1),
        dict(committed=61),
        dict(thread_stopped=False),
        dict(rejected=1),
        dict(uncommitted_events=[{}]),
    ]:
        bad = {**observed, "audit": {**observed["audit"], **change}}
        with pytest.raises(ValueError, match="AUDIT_DRAIN_FAILED"):
            verify_final_audit(bad)
    with pytest.raises(ValueError, match="AUDIT_CHECKPOINT_FAILED"):
        verify_final_audit(
            {**observed, "audit": {**observed["audit"], "storage_finalization": None}}
        )


def test_started_camera_without_outcome_still_counts(tmp_path):
    import json

    from scripts.run_vision_integrated_review import camera_dispatch_counts

    (tmp_path / "commands").mkdir()
    (tmp_path / "commands/0003-start-camera.json").write_text(json.dumps({"exit_code": 0}))
    ledger = {
        "events": [{"kind": "RESERVE", "phase": "camera"}, {"kind": "RESULT", "phase": "camera"}]
    }
    counts = camera_dispatch_counts(tmp_path, ledger, [])
    assert counts == {
        "reserved_cumulative": 1,
        "started_this_attempt": 1,
        "completed_outcomes_this_attempt": 0,
    }


def test_host_pressure_still_halts_with_a_healthy_audit():
    from scripts.run_vision_integrated_review import protected_attempt_failure

    assert protected_attempt_failure(
        [{"reason": "HOST_MEMORY_PRESSURE"}], {"first_failure": "HOST_MEMORY_PRESSURE"}
    )
    assert protected_attempt_failure([], {"first_failure": "OBSERVER_GAP"})
    assert protected_attempt_failure([{"stage": "CLEANUP"}], {"first_failure": None})
    assert not protected_attempt_failure(
        [{"reason": "ordinary CLI error"}], {"first_failure": None}
    )


@pytest.mark.parametrize("damage", [None, "receipt", "journal", "rejected", "restore"])
def test_completion_keeps_journal_and_final_receipt_distinct(tmp_path, damage):
    import json
    from datetime import UTC, datetime, timedelta

    from scripts.run_vision_integrated_review import completion_journal_digest, sha

    from adaptive_agent_harness.runtime.camera_live_session import (
        CameraLiveAuthority,
        CameraLiveSessionPolicy,
    )

    now = datetime.now(UTC)
    policy = CameraLiveSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
    )
    authority = CameraLiveAuthority(tmp_path / "session.sqlite", policy, create=True)
    try:
        run = authority.reserve_camera(
            rationale="offline completion fixture", revision_sha256="c" * 64
        )
        journal = tmp_path / "camera-journal.json"
        journal.write_text('{"fixture":true}')
        journal_sha = sha(journal)
        authority.settle_phase(run, journal_sha, accepted=damage != "rejected")
        ledger = authority.snapshot()
        receipt = {
            "failures": [],
            "ledger_head": ledger["head"],
            "outcomes": [
                {"phase": "camera", "run_id": run, "exit_code": 0, "journal_sha256": journal_sha}
            ],
        }
        path = tmp_path / "receipt.json"
        path.write_text(json.dumps(receipt))
        (tmp_path / "independent-restore.json").write_text(
            json.dumps(
                {
                    "exit_code": 1 if damage == "restore" else 0,
                    "stdout": json.dumps({"receipt_sha256": sha(path)}),
                }
            )
        )
        # Reproduces the real failure without weakening Authority's hash check.
        with pytest.raises(ValueError, match="COMPLETION_RECEIPT_MISMATCH"):
            authority.complete(sha(path))
        if damage == "receipt":
            path.write_text(json.dumps({**receipt, "changed": True}))
        if damage == "journal":
            journal.write_text('{"changed":true}')
        if damage:
            with pytest.raises(ValueError, match="COMPLETION_"):
                completion_journal_digest(tmp_path, ledger)
            assert not authority.snapshot()["completed"]
        else:
            authority.complete(completion_journal_digest(tmp_path, ledger))
            assert authority.snapshot()["completed"] and authority.snapshot()["used"] == 1
    finally:
        authority.close()
