import json
import os
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from scripts import prepare_arm64_materialization_review as prepare
from scripts import run_arm64_materialization as runner
from tests.unit.test_arm64_materialization import plan as base_plan
from tests.unit.test_arm64_rootfs_content import context

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    BuildHostSample,
)
from adaptive_agent_harness.contracts.wheel_policy import CredentialContentApproval
from adaptive_agent_harness.porting.arm64_materialization import derive_unprivileged_plan
from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit
from adaptive_agent_harness.runtime.managed import implementation_hash


def test_guard_uses_reviewed_policy_time_and_rejects_changed_thresholds(tmp_path, monkeypatch):
    policy = BridgeDirectABIWatchdogPolicy(created_at=datetime(2026, 10, 1, tzinfo=UTC))
    sample = BuildHostSample(
        monotonic_seconds=10,
        available_bytes=8 * 1024**3,
        swap_used_bytes=0,
        memory_some_avg10=0,
        memory_full_avg10=0,
        cpu_some_avg10=0,
        cpu_full_avg10=0,
        cpu_busy_percent=1,
        disk_free_bytes={str(tmp_path): 100 * 1024**3},
        disk_io_sectors={},
        observer_pid=os.getpid(),
        observer_starttime=1,
        oom_kill_count=0,
    )

    class Sampler:
        def __init__(self, *a, **kw):
            pass

        def sample(self):
            return sample

    monkeypatch.setattr(runner, "LinuxBuildHostSampler", Sampler)
    scope = {"host_policy": policy.model_dump(mode="json"), "maximum_seconds": 1800}
    guard = runner.RootfsGuard(tmp_path, scope)
    assert guard.policy.created_at == policy.created_at
    scope["host_policy"]["maximum_memory_full_avg10"] = 20
    with pytest.raises(ValueError):
        runner.RootfsGuard(tmp_path, scope)


@pytest.fixture
def fixture_review(tmp_path, monkeypatch):
    raw, _, pending, _, target, row = context()
    archive = tmp_path / "fixture.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("file", b"fixture bytes")
        z.writestr(row["member"], raw)
    original = base_plan(tmp_path)
    original["entries"]["usr/file"].update(mode=0o4755, uid=0, gid=42)
    for name in ["opt", "opt/vision-runtime", "opt/vision-runtime/pydantic"]:
        original["entries"][name] = {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0}
    original["entries"][target] = {
        "kind": "regular",
        "mode": 0o444,
        "uid": 0,
        "gid": 0,
        "size": len(raw),
        "sha256": row["sha256"],
    }
    original["sources"][target] = {**row, "archive": str(archive)}
    original["sources"]["usr/file"]["archive"] = str(archive)
    original["archive_pins"] = {
        str(archive): {"sha256": prepare.sha(archive), "kind": "EXISTING_ZIP_MEMBER"}
    }
    plan = derive_unprivileged_plan(
        original,
        destination=tmp_path / "unused",
        host_uid=os.getuid(),
        host_gid=os.getgid(),
        implementation_sha256=implementation_hash(),
    )
    # The reviewer only accepts a new directory under <project>/artifacts. Use tmp_path as an
    # isolated project root (helper scripts still hashed from the real tree) so the result does
    # not depend on where pytest places its base temporary directory.
    (tmp_path / "scripts").symlink_to(Path("scripts").absolute(), target_is_directory=True)
    (tmp_path / "artifacts").mkdir()
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "artifacts/review"
    info = prepare.create_review(
        out,
        plan,
        pending,
        {"work": {"noexec": True}, "payload_read_only": True},
        {"purpose": "LOCAL_INERT_PLACEMENT_ONLY_NO_LOADING", "freshness": "UNKNOWN"},
        {},
        {"fixture_only": True},
    )
    review = json.load(open(out / "execution-approval-request.json"))
    grants = [
        {
            **g,
            "status": "APPROVED",
            "review_sha256": info["review_sha256"],
            "approved_by": "unit-fixture-only",
        }
        for g in review["approvals"]
    ]
    credential = CredentialContentApproval(
        approved_by="unit-fixture-only",
        decision="APPROVE",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        review_sha256=pending["review_sha256"],
        environment_sha256=review["scope"]["environment_sha256"],
        risk_acknowledgement="Synthetic file placement only",
    )
    authorization = {"grants": grants, "credential_approval": credential.model_dump(mode="json")}

    class Guard:
        def __init__(self, *a):
            pass

        def check(self, *a, **kw):
            pass

        def snapshot(self):
            return {"unit_fixture_only": True}

    monkeypatch.setattr(runner, "RootfsGuard", Guard)
    monkeypatch.setattr(runner, "apply_limits", lambda c: {"unit_fixture_not_actual_limits": True})
    monkeypatch.setattr(runner, "process_group_members", lambda group: [os.getpid()])

    class Restorer:
        def __init__(self, path, scope, check, expected_sha):
            self.root = path.parent / "execution"
            self.ready = {"unit_fixture_only": True}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def finish(self):
            return {"unit_same_process": True, "result": runner.restore(self.root, stage=True)}

    monkeypatch.setattr(runner, "PrestartedRestore", Restorer)
    # These file-placement tests retain actual SQLite durability but do not time the host FS.
    monkeypatch.setattr(
        runner,
        "PersistentAttemptAudit",
        lambda *a, **kw: PersistentAttemptAudit(*a, clock=lambda: 0.0, **kw),
    )
    return out / "execution-approval-request.json", info["review_sha256"], authorization


def test_requested_templates_never_create_execution(fixture_review):
    path, sha, authorization = fixture_review
    review = json.load(open(path))
    environment = json.load(open(path.parent / "environment.json"))
    assert environment["input_evidence_sha256"] == content_hash(review["scope"]["input_sha256"])
    authorization["grants"] = review["approvals"]
    with pytest.raises(ValueError, match="APPROVAL_NOT_GRANTED|GRANT_BINDING"):
        runner.execute(path, sha, authorization)
    assert not (path.parent / "execution").exists()


def test_real_synthetic_copy_layer_audit_ledger_complete_and_readonly_restore(fixture_review):
    path, sha, authorization = fixture_review
    result = runner.execute(path, sha, authorization)
    assert result["verified"] and not result["guest_execution"]
    root = path.parent / "execution"
    assert runner.restore(root)["verified"]
    assert runner.restore(root.relative_to(os.getcwd()))["read_only"]
    actual = json.load(open(root / "actual-staging-manifest.json"))
    expected = json.load(open(path.parent / "materialization-plan.json"))["entries"]
    assert actual == expected
    assert (root / "rootfs/usr/file").stat().st_mode & 0o6000 == 0
    with pytest.raises(FileExistsError, match="FRESH_SESSION"):
        runner.execute(path, sha, authorization)
    (root / "rootfs/usr/file").chmod(0o777)
    with pytest.raises(ValueError, match="ACTUAL_KIND_OR_MODE"):
        runner.restore(root)


@pytest.mark.parametrize(
    "attack",
    [
        "revision",
        "component",
        "expiry",
        "extra_grant",
        "credential_environment",
        "script_inventory",
    ],
)
def test_scope_tampering_prevents_placement(fixture_review, attack, monkeypatch):
    path, sha, authorization = fixture_review
    if attack == "component":
        (path.parent / "environment.json").write_text("{}")
    elif attack == "revision":
        data = json.load(open(path))
        data["scope"]["implementation_sha256"] = "0" * 64
        path.write_text(json.dumps(data))
        sha = prepare.sha(path)
    elif attack == "expiry":
        authorization["grants"][0]["expires_at"] = (
            datetime.now(UTC) - timedelta(seconds=1)
        ).isoformat()
    elif attack == "extra_grant":
        authorization["grants"].append(authorization["grants"][0])
    elif attack == "script_inventory":
        monkeypatch.setattr(runner, "script_inventory", lambda: {"changed": "0" * 64})
    else:
        authorization["credential_approval"]["environment_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        runner.execute(path, sha, authorization)
    assert not (path.parent / "execution").exists()


def test_cleanup_failure_halts_and_never_completes(fixture_review, monkeypatch):
    path, sha, authorization = fixture_review
    monkeypatch.setattr(runner, "process_group_members", lambda group: [os.getpid(), 999999])
    with pytest.raises(ValueError, match="DESCENDANTS_REMAIN"):
        runner.execute(path, sha, authorization)
    root = path.parent / "execution"
    assert not (root / "completion.json").exists()
    import sqlite3

    with sqlite3.connect(root / "session.sqlite") as db:
        events = [json.loads(r[0]) for r in db.execute("select payload from events order by seq")]
    assert events[-1]["kind"] == "HALT"
