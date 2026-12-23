"""Approval/BuildKit/guest boundaries; no Docker invocation from unit tests."""

import hashlib
import io
import json
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.dev_test import DevDockerScope
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.porting.docker_dev_test import DockerDevTestAuthority
from adaptive_agent_harness.porting.docker_trial import validate_guest
from adaptive_agent_harness.runtime.engine_buildkit import build_request, context_tar


def test_buildkit_tar_explicit_allowlist_excludes_credentials(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    (tmp_path / ".env").write_text("DO_NOT_SEND_ME")
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [{"path": "Dockerfile"}]}))
    route, raw = build_request(
        tmp_path, "aah-phase12-00000000-0000-0000-0000-000000000001:trial", "linux/amd64"
    )
    assert "version=2" in route and "networkmode=none" in route and "pull=0" in route
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        assert set(archive.getnames()) == {"Dockerfile", "manifest.json"}
    assert b"DO_NOT_SEND_ME" not in raw


def test_buildkit_no_architecture_or_tag_fallback(tmp_path):
    for tag, platform in [
        ("user-image:latest", "linux/amd64"),
        ("aah-phase12-00000000-0000-0000-0000-000000000001:trial", "linux/riscv64"),
    ]:
        with pytest.raises(ValueError):
            build_request(tmp_path, tag, platform)


def test_buildkit_context_symlink_and_escape(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [{"path": "../outside"}]}))
    with pytest.raises(ValueError):
        context_tar(tmp_path)
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [{"path": "secret"}]}))
    (tmp_path / "secret").symlink_to("/etc/passwd")
    with pytest.raises(ValueError):
        context_tar(tmp_path)


@pytest.fixture
def authority(tmp_path, monkeypatch):
    # Isolate host pins in this test; exercise real durable grants and SQLite resume.
    monkeypatch.setattr(DockerDevTestAuthority, "active", lambda self: None)
    root = tmp_path / "scope"
    root.mkdir(mode=0o700)
    reviews = [{"kind": "BUILD", "output": str(root / "build"), "request": i} for i in range(4)]
    reviews += [{"kind": "PACKAGE", "output": str(root / "package")}]
    scope = DevDockerScope(
        approved_by="EXPLICIT_USER_PHASE12_DOCKER_POLICY",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        test_root=str(root),
        fixture_root=str(tmp_path / "fixture"),
        source_files={"app.py": "a" * 64, "workload.json": "b" * 64},
        implementation_sha256="a" * 64,
        docker_sha256="b" * 64,
        parent_ledger="unused",
        parent_ledger_sha256="c" * 64,
        cpu_affinity=(0, 1, 2, 3),
        operations={
            content_hash(v): IntegrationAction.BUILD.value
            if v["kind"] == "BUILD"
            else IntegrationAction.PACKAGE.value
            for v in reviews
        },
    )
    path = root / "scope.json"
    raw = scope.model_dump_json().encode()
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    auth = DockerDevTestAuthority(path, sha, mode="DEV_TEST")
    yield auth, reviews, path, sha
    auth.store.close()


def test_scope_requires_explicit_activation(authority):
    _, _, path, sha = authority
    with pytest.raises(ValueError, match="EXPLICIT_ACTIVATION"):
        DockerDevTestAuthority(path, sha)


def test_actions_hash_budget_duplicate_and_resume(authority):
    auth, reviews, path, sha = authority
    with pytest.raises(ValueError):
        auth.grant(reviews[0], IntegrationAction.CONNECT)
    with pytest.raises(ValueError):
        auth.grant({**reviews[0], "request": 99}, IntegrationAction.BUILD)
    first = auth.grant(reviews[0], IntegrationAction.BUILD)
    first.require(IntegrationAction.BUILD, content_hash(reviews[0]))
    with pytest.raises(ValueError, match="DUPLICATE"):
        auth.grant(reviews[0], IntegrationAction.BUILD)
    auth.record(first, {"status": "FAILED"})
    with pytest.raises(ValueError, match="DUPLICATE"):
        auth.record(first, {"status": "PASS"})
    auth.store.close()
    resumed = DockerDevTestAuthority(path, sha, mode="DEV_TEST")
    try:
        assert len(resumed.store.load().reservations) == 1
        resumed.grant(reviews[1], IntegrationAction.BUILD)
        resumed.grant(reviews[2], IntegrationAction.BUILD)
        with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
            resumed.grant(reviews[3], IntegrationAction.BUILD)
    finally:
        resumed.store.close()


def test_package_cannot_escape_scope(authority):
    auth, reviews, _, _ = authority
    # Even a scope-listed hash cannot grant a path outside its root.
    outside = {"kind": "PACKAGE", "output": "/tmp/outside"}
    auth.scope = auth.scope.model_copy(
        update={"operations": {content_hash(outside): IntegrationAction.PACKAGE.value}}
    )
    with pytest.raises(ValueError, match="PATH_ESCAPE"):
        auth.grant(outside, IntegrationAction.PACKAGE)


def test_expiry_and_forbidden_action_contract(authority):
    auth, _, _, _ = authority
    from pydantic import ValidationError

    raw = auth.scope.model_dump()
    for change in (
        {"expires_at": auth.scope.created_at},
        {"operations": {"a" * 64: IntegrationAction.CONNECT.value}},
        {"max_containers": 999},
    ):
        with pytest.raises(ValidationError):
            DevDockerScope.model_validate({**raw, **change})


def test_guest_policy_and_output_never_accepted_from_exit_zero_alone():
    with pytest.raises(ValueError, match="GUEST_POLICY"):
        validate_guest({"agent_exit_code": 0}, 1)
    from adaptive_agent_harness.porting import docker_trial

    # Valid policy but wrong fixed work still fails before advice/result acceptance.
    names = {
        "nonroot",
        "no_capabilities",
        "no_new_privileges",
        "cpu_affinity",
        "cpu_quota",
        "memory_max",
        "swap_max",
        "pids_max",
        "readonly_root",
        "readonly_agent",
        "network_interfaces",
        "network_denied",
        "work_writable",
        "work_tmpfs",
        "work_size",
    }
    with pytest.raises(ValueError, match="GUEST_RESULT"):
        docker_trial.validate_guest(
            {"probe": dict.fromkeys(names, True), "workers": 1, "agent_exit_code": 0, "stdout": {}},
            1,
        )


def test_revision_keeps_consumed_budget_and_denies_resource_expansion(authority):
    auth, reviews, old, oldsha = authority
    auth.grant(reviews[0], IntegrationAction.BUILD)
    replacement = {
        "kind": "BUILD",
        "output": str(Path(auth.scope.test_root) / "new-build"),
        "request": 8,
    }
    new = auth.scope.model_copy(
        update={
            "implementation_sha256": "f" * 64,
            "operations": {
                **auth.scope.operations,
                content_hash(replacement): IntegrationAction.BUILD.value,
            },
        }
    )
    path = old.parent / "revision.json"
    raw = new.model_dump_json().encode()
    path.write_bytes(raw)
    newsha = hashlib.sha256(raw).hexdigest()
    auth.store.close()
    DockerDevTestAuthority.revise(old, oldsha, path, newsha)
    resumed = DockerDevTestAuthority(path, newsha, mode="DEV_TEST")
    try:
        assert len(resumed.store.load().reservations) == 1
        with pytest.raises(ValueError, match="DUPLICATE"):
            resumed.grant(reviews[0], IntegrationAction.BUILD)
    finally:
        resumed.store.close()
    changed = new.model_copy(update={"expires_at": new.expires_at + timedelta(minutes=1)})
    denied = old.parent / "denied.json"
    raw = changed.model_dump_json().encode()
    denied.write_bytes(raw)
    with pytest.raises(ValueError, match="CANNOT_EXPAND"):
        DockerDevTestAuthority.revise(path, newsha, denied, hashlib.sha256(raw).hexdigest())


def test_attach_drain_survives_execution_deadline_without_extending_control(monkeypatch):
    import time

    from adaptive_agent_harness.runtime.docker import CommandResult
    from adaptive_agent_harness.runtime.engine_buildkit import EngineBuildKitDockerCLI
    from adaptive_agent_harness.runtime.managed import ManagedDockerCLI

    seen = []
    monkeypatch.setattr(
        ManagedDockerCLI,
        "command",
        lambda self, args, **kw: seen.append(kw["timeout"]) or CommandResult(b"", b""),
    )
    adapter = EngineBuildKitDockerCLI.__new__(EngineBuildKitDockerCLI)
    adapter.operation_deadline = time.monotonic() + 1
    adapter.command(["start", "--attach", "owned"], cwd=Path("/"), timeout=10)
    adapter.command(["wait", "owned"], cwd=Path("/"), timeout=10)
    assert 5 < seen[0] <= 6
    assert 0 < seen[1] <= 1


def test_attached_eof_drains_before_logs_acceptance():
    import time
    from threading import Thread

    from adaptive_agent_harness.runtime.docker import CommandResult, DockerCLI

    adapter = DockerCLI()
    captured = []

    def finish():
        time.sleep(0.02)
        captured.append(CommandResult(b"valid-result", b""))

    thread = Thread(target=finish)
    adapter._captures["owned"] = (thread, captured)
    thread.start()
    assert thread.is_alive()
    result = adapter.finish_logs("owned", 65536, time.monotonic() + 1)
    assert result.stdout == b"valid-result" and not thread.is_alive()


def test_attached_eof_missing_remains_blocked():
    import time
    from threading import Thread

    from adaptive_agent_harness.runtime.docker import DockerCLI, RuntimeFailure

    adapter = DockerCLI()
    thread = Thread(target=lambda: time.sleep(0.02))
    adapter._captures["owned"] = (thread, [])
    thread.start()
    try:
        with pytest.raises(RuntimeFailure, match="LOGS_UNAVAILABLE"):
            adapter.finish_logs("owned", 65536, time.monotonic())
    finally:
        thread.join()


def test_progress_does_not_pair_previous_metrics_with_new_worker(authority):
    from adaptive_agent_harness.porting.edge import live_progress

    auth, _, _, _ = authority
    root = Path(auth.scope.test_root)
    reviews = [
        {"kind": "CONTAINER", "workers": 4, "output": str(root / "w4")},
        {"kind": "CONTAINER", "workers": 1, "output": str(root / "w1")},
    ]
    auth.scope = auth.scope.model_copy(
        update={"operations": {content_hash(v): IntegrationAction.EXECUTE.value for v in reviews}}
    )
    grant = auth.grant(reviews[0], IntegrationAction.EXECUTE)
    auth.record(
        grant,
        {
            "status": "PASS",
            "workers": 4,
            "guest": {"cpu_seconds": 2.0, "sampled_tree_peak_rss_swap_bytes": 1024},
        },
    )
    grant = auth.grant(reviews[1], IntegrationAction.EXECUTE)
    auth.record(grant, {"status": "FAILED", "workers": 1})
    auth.store.close()
    snapshot = live_progress(root / "docker-dev-test.sqlite")
    assert snapshot["recorded_worker"] == 1 and snapshot["recorded_metrics_worker"] == 4
    assert snapshot["metrics_scope"] == "LAST_GUEST_RECEIPT_NOT_LATEST_OPERATION"
    assert snapshot["current_liveness"] == "UNKNOWN" and snapshot["execution_authority"] is False


def test_recovery_carries_usage_and_audit_without_touching_parent(authority, tmp_path):
    from adaptive_agent_harness.contracts.dev_test import DevDockerRecoveryBudget

    auth, reviews, _, _ = authority
    approval = auth.grant(reviews[0], IntegrationAction.BUILD)
    auth.record(approval, {"status": "FAILED"})
    historical = auth.store.load()
    auth.store.close()
    parent = Path(auth.scope.test_root) / "docker-dev-test.sqlite"
    digest = hashlib.sha256(parent.read_bytes()).hexdigest()
    root = tmp_path / "recovery"
    root.mkdir(mode=0o700)
    new_review = {"kind": "BUILD", "output": str(root / "build")}
    scope = auth.scope.model_copy(
        update={
            "test_root": str(root),
            "parent_ledger": str(parent),
            "parent_ledger_sha256": digest,
            "recovery": DevDockerRecoveryBudget(purpose="PHASE12_TIMEOUT_OOM_ARM64_RECOVERY"),
            "operations": {
                **auth.scope.operations,
                content_hash(new_review): IntegrationAction.BUILD.value,
            },
        }
    )
    path = root / "scope.json"
    path.write_text(scope.model_dump_json())
    recovered = DockerDevTestAuthority(
        path, hashlib.sha256(path.read_bytes()).hexdigest(), mode="DEV_TEST"
    )
    try:
        state = recovered.store.load()
        assert state.reservations == historical.reservations
        assert state.reports.audit[:-1] == historical.reports.audit
        recovered.grant(new_review, IntegrationAction.BUILD)
        assert len(recovered.store.load().reservations) == 2
        assert hashlib.sha256(parent.read_bytes()).hexdigest() == digest
        assert "recovery" not in auth.scope.model_dump(mode="json")
    finally:
        recovered.store.close()


def test_oom_exit_code_alone_is_not_kernel_evidence():
    from adaptive_agent_harness.porting.docker_trial import validate_oom_guest

    guest = {
        "agent_exit_code": -9,
        "memory_events": {"oom": 1, "oom_kill": 1},
        "probe": {"memory_max": True, "swap_max": True},
    }
    result = {"exit_code": 0, "timeout": False, "oom_killed": False}
    validate_oom_guest(guest, result)
    for events in ({"oom": 0, "oom_kill": 0}, {"oom": 1}, {"oom": True, "oom_kill": 1}):
        with pytest.raises(ValueError, match="OOM_UNVERIFIED"):
            validate_oom_guest({**guest, "memory_events": events}, result)
    with pytest.raises(ValueError, match="OOM_UNVERIFIED"):
        validate_oom_guest(guest, {**result, "exit_code": 137})
