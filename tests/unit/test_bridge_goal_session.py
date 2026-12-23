"""Bounded goal approvals, restart budgets and opt-in Audit recovery; no Docker."""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from tests.unit.test_audit_durability_barrier import inject_commit

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.build_session import BridgeGoalSessionScope
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeGoalWatchdogPolicy,
    BuildKitWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.build_session import BridgeGoalAuthority
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def goal(tmp_path):
    project = tmp_path / "project"
    root = project / "artifacts/goal"
    root.mkdir(parents=True, mode=0o700)
    immutable = project / "safety.py"
    immutable.write_text("pinned")
    mutable = project / "guest.py"
    mutable.write_text("revision1")
    parent = project / "artifacts/old.json"
    parent.write_text('{"status":"HALTED"}')
    scope = BridgeGoalSessionScope(
        project_root=str(project),
        output_root=str(root),
        source_image_id="sha256:" + "1" * 64,
        base_image_id="sha256:" + "2" * 64,
        lock_sha256="3" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=2),
        immutable_files={str(immutable): digest(immutable)},
        mutable_files=(str(mutable),),
        parent_records={str(parent): digest(parent)},
    )
    review = root / "review.json"
    review.write_text(json.dumps({"scope": scope.model_dump(mode="json")}))
    sha = digest(review)
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=content_hash(scope.model_dump(mode="json")),
            approved_by="OFFLINE_TEST_ONLY",
            status="APPROVED",
            expires_at=scope.expires_at,
            review_sha256=sha,
        ).model_dump(mode="json")
        for a in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    return review, sha, grants, scope, immutable, mutable, parent


def attempt(goal, monkeypatch):
    review, sha, _, scope, _, mutable, _ = goal
    path = review.parent / "attempt.json"
    path.write_text("{}")
    s = {
        "operation": "BRIDGE_EXISTING_LAYER_CONFIG_RECOVERY_ABI",
        "base_image_id": scope.base_image_id,
        "source_image_id": scope.source_image_id,
        "lock_sha256": scope.lock_sha256,
        "acquisition": {"requests_maximum": 0},
        "maximum_install_containers": 0,
        "maximum_session_seconds": 60,
        "execution_root": str(review.parent / "attempt/execution"),
        "goal_session_id": str(scope.session_id),
        "goal_review_sha256": sha,
        "audit_durability_policy": {"configured": True},
        "resource_policy": {"total_seconds": 5400},
        "expires_at": scope.expires_at.isoformat(),
        "run_id": str(uuid4()),
    }
    data = {"scope": s, "scope_sha256": content_hash(s)}
    monkeypatch.setattr("scripts.prepare_bridge_runtime_review.validate_review", lambda *_: data)
    regression = review.parent / "regression.json"
    regression.write_text(
        json.dumps(
            {
                "revision_sha256": content_hash({str(mutable): digest(mutable)}),
                "passed": 1,
                "ruff": True,
                "format": True,
                "diff": True,
                "offline_preflight": True,
            }
        )
    )
    return path, regression, data


def test_requested_never_activates(goal):
    p, sha, grants, *_ = goal
    grants[0]["status"] = "REQUESTED"
    with pytest.raises(ValueError, match="NOT_GRANTED"):
        BridgeGoalAuthority(p, sha, grants, create=True)
    assert not (p.parent / "authority.sqlite").exists()


def test_pending_survives_restart_and_consumes_slot(goal, monkeypatch):
    p, sha, grants, *_ = goal
    a = BridgeGoalAuthority(p, sha, grants, create=True)
    path, regression, _ = attempt(goal, monkeypatch)
    a.reserve_attempt(
        path, digest(path), rationale="identified fixture error", regression_path=regression
    )
    assert a.snapshot()["used"] == 1
    a.close()
    b = BridgeGoalAuthority(p, sha, grants)
    assert b.snapshot()["pending"] and b.snapshot()["used"] == 1
    with pytest.raises(ValueError, match="PENDING"):
        b.reserve_attempt(path, digest(path), rationale="again", regression_path=regression)
    b.close()


def test_same_error_without_code_change_cannot_retry(goal, monkeypatch):
    p, sha, grants, *_ = goal
    a = BridgeGoalAuthority(p, sha, grants, create=True)
    path, regression, data = attempt(goal, monkeypatch)
    a.reserve_attempt(path, digest(path), rationale="cause 1", regression_path=regression)
    a.chain.settle(data["scope"]["run_id"], receipt_sha256="f" * 64)
    with pytest.raises(ValueError, match="NEW_ANALYSIS"):
        a.reserve_attempt(
            path, digest(path), rationale="new wording only", regression_path=regression
        )
    a.close()


def test_protected_hash_change_blocks_new_attempt(goal):
    p, sha, g, _, immutable, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    a.close()
    immutable.write_text("tampered")
    with pytest.raises(ValueError, match="PROTECTED_INPUT"):
        BridgeGoalAuthority(p, sha, g)


def test_halted_master_never_resets(goal, monkeypatch):
    p, sha, g, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    path, reg, data = attempt(goal, monkeypatch)
    a.reserve_attempt(path, digest(path), rationale="first", regression_path=reg)
    a.chain.settle(data["scope"]["run_id"], receipt_sha256="f" * 64, safety_failure="AUDIT_FAILURE")
    a.close()
    b = BridgeGoalAuthority(p, sha, g)
    with pytest.raises(ValueError, match="STOPPED"):
        b.reserve_attempt(path, digest(path), rationale="new", regression_path=reg)
    assert b.snapshot()["used"] == 1
    b.close()


def test_bridge_operational_8s_commit_recovers_all_queued_events(tmp_path, monkeypatch):
    path = tmp_path / "new-audit.sqlite"
    now = [0.0]
    state = {"armed": False}
    inject_commit(monkeypatch, path, state, now)
    dp = DevTestAuditDurabilityPolicy()
    store = PersistentAttemptAudit(path, clock=lambda: now[0] * (8.416 / 7), durability_policy=dp)
    q = QueuedBuildAudit(
        lambda _: None,
        BridgeGoalWatchdogPolicy(),
        clock=lambda: now[0] * (8.416 / 7),
        batch_sink=store,
        finish_storage=store.finish_storage,
        durability_policy=dp,
        recover_accepted_on_failure=True,
    )
    q.start()
    ack = q.commit_barrier({"kind": "SESSION_OPEN"}, deadline=5)
    assert ack["durable"]
    state["armed"] = True
    for n in range(20):
        assert q.submit({"kind": "HOST_SAMPLE", "index": n})
    end = time.monotonic() + 2
    while q.written < 21 and time.monotonic() < end:
        time.sleep(0.001)
    # A preceding late Operational prefix must not prevent this real Critical COMMIT.
    q.commit_barrier({"kind": "BUILD_IMAGE"}, deadline=now[0] + 5)
    report = q.finish(100)
    assert report["drained"] and report["pending"] == 0 and report["committed"] == 22
    assert report["storage_latency_seconds"]["commit"]["max"] == pytest.approx(8.416)
    assert report["committed_over_deadline"] >= 1 and report["operational_delay_observed"]
    assert verify_attempt_audit(path, 22)["chain_verified"]


def test_goal_critical_late_commit_stays_failed_and_drains_accepted(tmp_path, monkeypatch):
    path = tmp_path / "critical.sqlite"
    now = [0.0]
    state = {"armed": True}
    inject_commit(monkeypatch, path, state, now)
    dp = DevTestAuditDurabilityPolicy()
    store = PersistentAttemptAudit(path, clock=lambda: now[0], durability_policy=dp)
    q = QueuedBuildAudit(
        lambda _: None,
        BridgeGoalWatchdogPolicy(),
        clock=lambda: now[0],
        batch_sink=store,
        finish_storage=store.finish_storage,
        durability_policy=dp,
        recover_accepted_on_failure=True,
    )
    q.start()
    with pytest.raises((RuntimeError, TimeoutError)):
        q.commit_barrier({"kind": "BUILD_IMAGE"}, deadline=5)
    report = q.finish(100)
    assert not report["drained"] and report["error"] and report["committed"] == 1
    assert verify_attempt_audit(path, 1)["chain_verified"]


def test_managed_rejects_goal_durability_optin():
    with pytest.raises(ValueError, match="PERSONAL"):
        QueuedBuildAudit(
            lambda _: None,
            BuildKitWatchdogPolicy(),
            durability_policy=DevTestAuditDurabilityPolicy(),
        )


def test_deleted_ledger_cannot_reset_activation(goal):
    p, sha, g, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    a.close()
    (p.parent / "authority.sqlite").unlink()
    with pytest.raises(FileExistsError):
        BridgeGoalAuthority(p, sha, g, create=True)


def test_expired_or_tampered_master_never_creates_ledger(goal):
    p, sha, g, *_ = goal
    p.write_text(p.read_text() + " ")
    with pytest.raises(ValueError, match="EXACT"):
        BridgeGoalAuthority(p, sha, g, create=True)
    assert not (p.parent / "authority.sqlite").exists()


def test_scope_expansion_rejected(goal, monkeypatch):
    p, sha, g, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    path, reg, data = attempt(goal, monkeypatch)
    data["scope"]["maximum_install_containers"] = 1
    with pytest.raises(ValueError, match="OUTSIDE"):
        a.reserve_attempt(path, digest(path), rationale="no install authority", regression_path=reg)
    assert a.snapshot()["used"] == 0
    a.close()


def test_cache_fork_leaves_source_identity_and_blobs_immutable(tmp_path):
    from tests.unit.test_bridge_config_recovery import image as image_fixture

    from adaptive_agent_harness.porting.local_oci import metadata_fork_oci_layout
    from adaptive_agent_harness.runtime.oci_io import OCIIOControl

    root, base, source = image_fixture.__wrapped__(tmp_path)
    before = {
        str(p): (p.stat().st_ino, p.stat().st_nlink, digest(p))
        for p in root.rglob("*")
        if p.is_file()
    }
    io = OCIIOControl(
        deadline=time.monotonic() + 30,
        observe=lambda: None,
        sample=lambda: {},
        bytes_per_second=8 * 1024**2,
    )
    dest = metadata_fork_oci_layout(
        root, tmp_path / "fork", source["Id"], deadline=io.deadline, io_control=io
    )
    assert before == {
        str(p): (p.stat().st_ino, p.stat().st_nlink, digest(p))
        for p in root.rglob("*")
        if p.is_file()
    }
    assert (dest / "index.json").stat().st_nlink == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_image_id", "sha256:" + "a" * 64),
        ("base_image_id", "sha256:" + "a" * 64),
        ("lock_sha256", "a" * 64),
        ("goal_session_id", str(uuid4())),
        ("maximum_session_seconds", 6000),
    ],
)
def test_goal_contract_expansion_never_reserves(goal, monkeypatch, field, value):
    p, sha, g, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    path, reg, data = attempt(goal, monkeypatch)
    data["scope"][field] = value
    with pytest.raises(ValueError, match="OUTSIDE"):
        a.reserve_attempt(
            path, digest(path), rationale="test forbidden expansion", regression_path=reg
        )
    assert a.snapshot()["used"] == 0
    a.close()


def test_expired_active_goal_cannot_reserve(goal, monkeypatch):
    p, sha, g, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    path, reg, _ = attempt(goal, monkeypatch)
    a.deadline = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(ValueError, match="EXPIRED"):
        a.reserve_attempt(path, digest(path), rationale="too late", regression_path=reg)
    a.close()


def test_exhausted_image_slots_survive_failed_results(goal, monkeypatch):
    p, sha, g, _, _, mutable, _ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    for n in range(5):
        mutable.write_text("revision-" + str(n))
        path, reg, data = attempt(goal, monkeypatch)
        a.reserve_attempt(path, digest(path), rationale="new cause " + str(n), regression_path=reg)
        a.chain.settle(data["scope"]["run_id"], receipt_sha256="f" * 64)
    mutable.write_text("revision6")
    path, reg, _ = attempt(goal, monkeypatch)
    with pytest.raises(ValueError, match="BUDGET"):
        a.reserve_attempt(path, digest(path), rationale="sixth not allowed", regression_path=reg)
    assert a.snapshot()["used"] == 5
    a.close()


def test_final_goal_ledger_restore_is_readonly_and_binds_receipts(goal, monkeypatch):
    from adaptive_agent_harness.porting.build_session import restore_bridge_goal_ledger

    p, sha, g, *_ = goal
    a = BridgeGoalAuthority(p, sha, g, create=True)
    path, reg, data = attempt(goal, monkeypatch)
    a.reserve_attempt(
        path, digest(path), rationale="offline completion fixture", regression_path=reg
    )
    receipt = p.parent / "fixture-receipt.json"
    receipt.write_text('{"scope":"OFFLINE_ONLY"}')
    a.chain.settle(data["scope"]["run_id"], receipt_sha256=digest(receipt))
    a.chain._append({"kind": "RECEIPT_PIN", "path": str(receipt), "sha256": digest(receipt)})
    a.chain.complete(digest(receipt))
    a.close()
    ledger = p.parent / "authority.sqlite"
    before = digest(ledger)
    assert restore_bridge_goal_ledger(ledger, sha)["verified"] and digest(ledger) == before
    receipt.write_text('{"changed":true}')
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        restore_bridge_goal_ledger(ledger, sha)


def test_verified_archive_is_pinned_and_never_consumes_export_slot(goal, monkeypatch):
    from adaptive_agent_harness.contracts.build_session import BridgeGoalSessionScope

    p, _, _, original, *_ = goal
    proof = p.parent / "archive-proof.json"
    proof.write_text('{"archive_graph_verified":true}')
    data = original.model_dump(mode="json")
    data["input_archive_proof"] = str(proof)
    data["max_exports"] = 0
    data["immutable_files"][str(proof)] = digest(proof)
    scope = BridgeGoalSessionScope.model_validate(data)
    raw = {"scope": scope.model_dump(mode="json")}
    p.write_text(json.dumps(raw))
    sha = digest(p)
    grants = [
        IntegrationApproval(
            action=x,
            subject_sha256=content_hash(raw["scope"]),
            approved_by="OFFLINE_TEST_ONLY",
            status="APPROVED",
            expires_at=scope.expires_at,
            review_sha256=sha,
        ).model_dump(mode="json")
        for x in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    revised = (p, sha, grants, scope, *goal[4:])
    a = BridgeGoalAuthority(p, sha, grants, create=True)
    path, reg, trial = attempt(revised, monkeypatch)
    trial["scope"]["verified_archive"] = {"proof_path": str(proof), "proof_sha256": digest(proof)}
    a.reserve_attempt(
        path, digest(path), rationale="verified archive; zero source export", regression_path=reg
    )
    reserved = [x for x in a.snapshot()["events"] if x["kind"] == "RESERVE"][0]
    assert reserved["export_reserved"] is False
    a.close()


@pytest.mark.parametrize("tamper", [None, "policy", "proof", "tag", "command"])
def test_load_artifact_and_new_memory_policy_bound_to_exact_goal(goal, monkeypatch, tamper):
    from adaptive_agent_harness.contracts.buildkit_watchdog import DockerLoadMemoryPolicy

    p, _, _, original, *_ = goal
    source = p.parent / "source-proof.json"
    source.write_text('{"archive_graph_verified":true}')
    load = p.parent / "load-proof.json"
    load.write_text(
        json.dumps(
            {
                "archive": str(p.parent / "completed.tar"),
                "artifact_tag": "aah-ros-gz-bridge:fixture",
            }
        )
    )
    data = original.model_dump(mode="json")
    data.update(
        input_archive_proof=str(source),
        input_load_artifact_proof=str(load),
        load_memory_policy=DockerLoadMemoryPolicy().model_dump(mode="json"),
        max_exports=0,
    )
    data["immutable_files"].update({str(source): digest(source), str(load): digest(load)})
    scope = BridgeGoalSessionScope.model_validate(data)
    p.write_text(json.dumps({"scope": scope.model_dump(mode="json")}))
    sha = digest(p)
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=content_hash(scope.model_dump(mode="json")),
            approved_by="OFFLINE_TEST_ONLY",
            status="APPROVED",
            expires_at=scope.expires_at,
            review_sha256=sha,
        ).model_dump(mode="json")
        for a in ["SESSION_OPEN", "BUILD_IMAGE", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    a = BridgeGoalAuthority(p, sha, grants, create=True)
    try:
        path, reg, trial = attempt((p, sha, grants, scope, *goal[4:]), monkeypatch)
        s = trial["scope"]
        s.update(
            verified_archive={"proof_path": str(source), "proof_sha256": digest(source)},
            verified_load_artifact={"proof_path": str(load), "proof_sha256": digest(load)},
            load_memory_policy=scope.load_memory_policy.model_dump(mode="json"),
            image_tag="aah-ros-gz-bridge:fixture",
            commands={
                "load_repaired": [
                    "/usr/bin/docker",
                    "--host",
                    "unix:///var/run/docker.sock",
                    "image",
                    "load",
                    "--input",
                    str(p.parent / "completed.tar"),
                ],
                "derived_inspect": [
                    "/usr/bin/docker",
                    "--host",
                    "unix:///var/run/docker.sock",
                    "image",
                    "inspect",
                    "aah-ros-gz-bridge:fixture",
                ],
            },
        )
        if tamper == "policy":
            s["load_memory_policy"]["sustained_seconds"] = 999
        if tamper == "proof":
            s["verified_load_artifact"]["proof_sha256"] = "0" * 64
        if tamper == "tag":
            s["image_tag"] = "aah-ros-gz-bridge:other"
        if tamper == "command":
            s["commands"]["load_repaired"][-1] = "/wrong.tar"
        if tamper:
            with pytest.raises(ValueError, match="OUTSIDE_SCOPE"):
                a.reserve_attempt(
                    path, digest(path), rationale="offline boundary", regression_path=reg
                )
            assert a.snapshot()["halted"]
        else:
            a.reserve_attempt(path, digest(path), rationale="offline boundary", regression_path=reg)
            assert a.snapshot()["used"] == 1
            assert not next(e for e in a.snapshot()["events"] if e["kind"] == "RESERVE")[
                "export_reserved"
            ]
    finally:
        a.close()
