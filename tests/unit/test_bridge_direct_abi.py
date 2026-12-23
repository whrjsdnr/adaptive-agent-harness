"""Offline direct existing-image preparation; no grants or Docker dispatch."""

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from scripts.prepare_bridge_direct_abi_review import prepare

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.bridge_integration import require_bridge_grants


@pytest.fixture
def direct(tmp_path, monkeypatch):
    def config(root):
        root.mkdir()
        ledger = root / "prepared-ledger.json"
        ledger.write_text("{}")
        p = root / "execution-approval-request.json"
        s = {
            "source_image_id": "sha256:" + "1" * 64,
            "run_id": "test-run",
            "session_id": "test-session",
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "commands": {
                "create_abi": [
                    "docker",
                    "create",
                    "--read-only",
                    "--user",
                    "65532:65532",
                    "--entrypoint",
                    "/usr/bin/python3",
                    "{VERIFIED_DERIVED_IMAGE_ID}",
                    "-B",
                    "-u",
                    "/opt/harness/bridge_stage.py",
                    "abi",
                ],
                "stages": {"owned": {"stop": ["docker", "stop", "owned"]}},
            },
            "scope_exclusions": [],
            "config_contract": {},
            "acquisition": {"requests_maximum": 0},
        }
        p.write_text(json.dumps({"scope": s, "bound_files": {str(ledger): "0" * 64}}))
        return p

    monkeypatch.setattr("scripts.prepare_bridge_direct_abi_review.prepare_config", config)
    monkeypatch.setattr("scripts.prepare_bridge_direct_abi_review.validate_review", lambda *_: None)
    summary = tmp_path / "summary.json"
    summary.write_text(
        json.dumps(
            {
                "verdicts": {"OCI_ROOTFS_CONTENT_VERIFIED": True},
                "package_checks": [{"version_arch_match": True}],
            }
        )
    )
    (tmp_path / "rootfs-index.json").write_text("{}")
    assessment = tmp_path / "static.json"
    assessment.write_text(
        json.dumps(
            {
                "all_payloads_verified": True,
                "installed_status_matches_successful_install": True,
                "refined_static_closure": {"static_paths_resolved": True},
            }
        )
    )
    return tmp_path, summary, assessment


def test_direct_probe_has_no_load_export_install_or_build_grants(direct):
    root, summary, assessment = direct
    p = prepare(root / "review", summary, assessment)
    d = json.loads(p.read_bytes())
    s = d["scope"]
    assert set(s["commands"]) == {"create_abi", "stages"}
    assert s["maximum_OCI_exports"] == s["maximum_image_loads"] == s["maximum_config_repairs"] == 0
    assert s["source_image_id"] in s["commands"]["create_abi"]
    assert s["commands"]["create_abi"][-1] == "abi"
    assert {a["action"] for a in d["approvals"]} == {
        "SESSION_OPEN",
        "INVOKE_TOOL",
        "TERMINATE_AGENT",
    }
    assert all(a["status"] == "REQUESTED" for a in d["approvals"])
    assert d["scope_sha256"] == content_hash(s)
    with pytest.raises(ValueError, match="NOT_GRANTED"):
        require_bridge_grants(
            d, "0" * 64, [{**a, "review_sha256": "0" * 64} for a in d["approvals"]]
        )
    assert not (root / "review/execution").exists()


@pytest.mark.parametrize("field", ["content", "package"])
def test_unverified_rootfs_or_packages_cannot_prepare(direct, field):
    root, summary, assessment = direct
    data = json.loads(summary.read_bytes())
    if field == "content":
        data["verdicts"]["OCI_ROOTFS_CONTENT_VERIFIED"] = False
    else:
        data["package_checks"][0]["version_arch_match"] = False
    summary.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="VERIFIED_ROOTFS"):
        prepare(root / "review", summary, assessment)
    assert not (root / "review").exists()


def test_direct_probe_reuses_durable_commit_and_finalizer(tmp_path):
    from adaptive_agent_harness.contracts.buildkit_watchdog import (
        BridgeDirectABIWatchdogPolicy,
        DevTestAuditDurabilityPolicy,
    )
    from adaptive_agent_harness.porting.runtime_build_session import (
        PersistentAttemptAudit,
        verify_attempt_audit,
    )
    from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit

    policy = BridgeDirectABIWatchdogPolicy()
    durability = DevTestAuditDurabilityPolicy()
    store = PersistentAttemptAudit(tmp_path / "audit.sqlite3", durability_policy=durability)
    writer = QueuedBuildAudit(
        lambda _: None,
        policy,
        batch_sink=store,
        finish_storage=store.finish_storage,
        durability_policy=durability,
        recover_accepted_on_failure=True,
    )
    writer.start()
    try:
        ack = writer.commit_barrier(
            {
                "kind": "SESSION_OPEN",
                "audit_event_id": "offline:direct-contract",
                "scope": "OFFLINE_TEST_NO_EXECUTION",
            },
            deadline=time.monotonic() + 5,
        )
    finally:
        result = writer.finish(time.monotonic() + 30)
    assert ack["durable"] and ack["deadline_met"]
    assert (
        result["pending"] == 0
        and result["committed"] == 1
        and result["storage_finalization"]["verified"]
    )
    assert verify_attempt_audit(tmp_path / "audit.sqlite3", 1)["chain_verified"]
