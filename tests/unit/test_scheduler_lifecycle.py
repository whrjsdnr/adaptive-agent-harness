"""Offline Stop contracts and owned inert-process fixture; no Docker or Agent."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.orchestration.scheduler_lifecycle import (
    ScheduledStopTrial,
    restore_stop_checkpoints,
)
from adaptive_agent_harness.porting.arm64_readiness import classify_artifact
from adaptive_agent_harness.runtime.scheduler_lifecycle import (
    LifecycleAuthority,
    LifecycleSessionPolicy,
    validate_stop_evidence,
)
from adaptive_agent_harness.runtime.vision_standalone import approval_subjects


def row(stage, result):
    return {
        "stage": stage,
        "status": "PASS",
        "result": result,
        "output_sha256": hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest(),
    }


def evidence(**changes):
    start = {"pid": 123, "start_ticks": 456, "state": "R", "monotonic": 1.0}
    delivery = dict(start, monotonic=2.0, signal=15, syscall_succeeded=True)
    end = {
        "pid": 123,
        "monotonic": 3.0,
        "exit_code": -15,
        "process_group_empty": True,
        "wait4": {},
        "processing_frames_before_stop": None,
        "scope": "ORIGINAL_AGENT_PROCESS_STARTUP_STOP_NOT_FRAME_PROCESSING_PROOF",
    }
    for field, updates in changes.items():
        {"start": start, "delivery": delivery, "end": end}[field].update(updates)
    return [
        row("scheduler-agent-started", start),
        row("scheduler-sigterm", delivery),
        row("scheduler-agent-exit", end),
    ]


def test_actual_stop_identity_and_stage_hash_required():
    rows = evidence()
    assert validate_stop_evidence(rows)["active_sigterm_verified"]
    with pytest.raises(ValueError, match="STAGE_CHANGED"):
        validate_stop_evidence([*rows, rows[-1]])
    rows[1]["result"]["pid"] = 999
    with pytest.raises(ValueError, match="STAGE_CHANGED"):
        validate_stop_evidence(rows)


@pytest.mark.parametrize(
    "changes",
    [
        {"delivery": {"pid": 999}},
        {"delivery": {"start_ticks": 999}},
        {"delivery": {"state": "Z"}},
        {"delivery": {"signal": 9}},
        {"delivery": {"syscall_succeeded": False}},
        {"delivery": {"monotonic": 4.0}},
        {"end": {"exit_code": 0}},
        {"end": {"exit_code": -9}},
        {"end": {"process_group_empty": False}},
        {"start": {"pid": -1}},
    ],
)
def test_completed_or_unconfirmed_or_reused_pid_is_never_live_stop(changes):
    with pytest.raises(ValueError):
        validate_stop_evidence(evidence(**changes))


def test_manager_live_stop_releases_only_confirmed_reservation():
    calls = []
    trial = ScheduledStopTrial(
        str(uuid4()),
        str(uuid4()),
        start=lambda: calls.append("start"),
        stop=lambda: calls.append("SIGTERM"),
        confirm=lambda: {"active_sigterm_verified": True},
    )
    trial.start()
    assert trial.host.resource_snapshot().reservations
    proof = trial.stop(lambda _snapshot: calls.append("durable-before-stop"))
    assert calls == ["start", "durable-before-stop", "SIGTERM"]
    restored = restore_stop_checkpoints(proof)
    assert restored["before_stop_recovered_reservations"] == 1
    assert restored["after_stop_recovered_reservations"] == 0


@pytest.mark.parametrize("failure", ["confirm", "stop", "checkpoint"])
def test_uncertain_stop_preserves_reservation(failure):
    def stop():
        if failure == "stop":
            raise TimeoutError("Stop transport timeout")

    def checkpoint(_snapshot):
        if failure == "checkpoint":
            raise ValueError("AUDIT_FAILED")

    trial = ScheduledStopTrial(
        str(uuid4()), str(uuid4()), start=lambda: None, stop=stop, confirm=lambda: None
    )
    trial.start()
    with pytest.raises((RuntimeError, ValueError)):
        trial.stop(checkpoint)
    assert trial.host.resource_snapshot().reservations


def authority(tmp_path):
    now = datetime.now(UTC)
    scope = {"protocol": "INERT_OFFLINE_LEDGER_FIXTURE_NOT_EXECUTION"}
    policy = LifecycleSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(hours=8),
        review_sha256="a" * 64,
        scope_sha256=content_hash(scope),
    )
    grants = [
        dict(
            action=a,
            subject_sha256=s,
            status="APPROVED",
            approved_by="INERT_FIXTURE_ONLY",
            review_sha256=policy.review_sha256,
            expires_at=policy.expires_at.isoformat(),
        )
        for a, s in approval_subjects(scope).items()
    ]
    return LifecycleAuthority(
        tmp_path / "fixture.sqlite", policy, scope=scope, grants=grants, create=True
    )


def test_operation_budgets_failures_and_restart_are_not_reset(tmp_path):
    obj = authority(tmp_path)
    kwargs = dict(revision_sha256="b" * 64, rationale="inert contract fixture")
    try:
        with pytest.raises(ValueError, match="SAME_REVISION"):
            obj.reserve_operation("scheduler", **kwargs)
        pid = obj.reserve_operation("probe", **kwargs)
        obj.settle_phase(pid, "c" * 64, accepted=True)
        with pytest.raises(ValueError, match="BUDGET"):
            obj.reserve_operation("probe", **kwargs)
        for _ in range(10):
            rid = obj.reserve_operation("scheduler", **kwargs)
            obj.settle_phase(rid, "d" * 64, accepted=False)
        assert obj.snapshot()["used"] == 11
        with pytest.raises(ValueError, match="BUDGET"):
            obj.reserve_operation("scheduler", **kwargs)
        policy, scope, grants = obj.policy, obj.scope, obj.grants
    finally:
        obj.close()
    restored = LifecycleAuthority(tmp_path / "fixture.sqlite", policy, scope=scope, grants=grants)
    try:
        assert restored.snapshot()["used"] == 11
        with pytest.raises(ValueError, match="RESTORED_STOP"):
            restored.complete("e" * 64)
    finally:
        restored.close()


@pytest.mark.parametrize(
    "arch,tag,machines,expected",
    [
        ("x86_64", "cp312-cp312-manylinux_2_17_x86_64", [62], "INCOMPATIBLE"),
        ("pure_python", "py3-none-any", [], "STATIC_PURE_PYTHON_CANDIDATE_REUSE_APPROVAL_REQUIRED"),
        ("pure_python", "py3-none-any", [62], "INCOMPATIBLE"),
        (
            "aarch64",
            "cp312-cp312-manylinux_2_17_aarch64",
            [183],
            "UNKNOWN_TARGET_ABI_AND_NATIVE_CLOSURE",
        ),
        ("pure_python", "", [], "UNKNOWN_TARGET_ABI_AND_NATIVE_CLOSURE"),
    ],
)
def test_arm_tags_elf_and_runtime_unknown_not_promoted(arch, tag, machines, expected):
    result = classify_artifact(
        {"name": "fixture", "version": "1", "architecture": arch, "requires_python": ">=3.9"},
        wheel_text="Tag: " + tag if tag else "",
        elf_machines=machines,
    )
    assert result["status"] == expected
    assert result["native_runtime_verified"] is False


def test_python_constraint_is_not_ignored():
    r = classify_artifact(
        {
            "name": "fixture",
            "version": "1",
            "architecture": "pure_python",
            "requires_python": "<3.12",
        },
        wheel_text="Tag: py3-none-any",
    )
    assert r["status"] == "INCOMPATIBLE_PYTHON"


def test_missing_python_constraint_remains_unknown():
    result = classify_artifact(
        {"name": "fixture", "version": "1", "architecture": "pure_python"},
        wheel_text="Tag: py3-none-any",
    )
    assert result["status"] == "UNKNOWN_PYTHON_CONSTRAINT"


def test_partial_elf_binding_without_machine_remains_unknown(tmp_path, monkeypatch):
    from adaptive_agent_harness.porting import arm64_readiness as module

    binding = tmp_path / "binding.json"
    binding.write_text(json.dumps({"files": {"native.so": {"elf": {"status": "UNKNOWN"}}}}))
    lock = tmp_path / "lock.json"
    lock.write_text(
        json.dumps(
            {
                "packages": [
                    {
                        "name": "inert",
                        "version": "1",
                        "architecture": "aarch64",
                        "requires_python": ">=3.9",
                        "binding_path": str(binding),
                    }
                ]
            }
        )
    )
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps({"target": {"hardware": {"platform": {"architecture": {"value": "aarch64"}}}}})
    )
    monkeypatch.setattr(
        module, "verify_static_lock", lambda *_args: {"scope": "INERT_PARSE_FIXTURE"}
    )
    report = module.arm64_readiness(lock, "a" * 64, profile)
    assert report["packages"][0]["elf_machines"] == [None]
    assert report["packages"][0]["status"] == "UNKNOWN_TARGET_ABI_AND_NATIVE_CLOSURE"
    assert not report["ARM64_STATIC_COMPATIBILITY_VERIFIED"]


def test_only_restored_accepted_stop_can_complete_new_session(tmp_path):
    obj = authority(tmp_path)
    kwargs = dict(revision_sha256="b" * 64, rationale="inert fixture")
    try:
        rid = obj.reserve_operation("probe", **kwargs)
        obj.settle_phase(rid, "c" * 64, accepted=True)
        rid = obj.reserve_operation("scheduler", **kwargs)
        obj.settle_phase(rid, "d" * 64, accepted=True)
        with pytest.raises(ValueError, match="RESTORED_STOP"):
            obj.complete("d" * 64)
        obj._append(
            {"kind": "R2_RESTORED_STOP", "receipt_sha256": "e" * 64, "restore_sha256": "f" * 64}
        )
        obj.complete("d" * 64)
        assert obj.snapshot()["completed"]
        with pytest.raises(ValueError, match="STOPPED"):
            obj.reserve_operation("scheduler", **kwargs)
    finally:
        obj.close()
