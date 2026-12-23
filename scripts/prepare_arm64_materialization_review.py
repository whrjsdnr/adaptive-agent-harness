"""Prepare one image-free RootFS-only request; no real materialization or loading."""

import argparse
import copy
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts.prepare_arm64_final_lock import bind_file
from scripts.prepare_arm64_runtime import load_json
from scripts.run_arm64_materialization import (
    PROTOCOL,
    grant_subjects,
    process_budget,
    script_inventory,
)
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import BridgeDirectABIWatchdogPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_materialization import validate_materialization_plan
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.rootfs_observer import OBSERVER_CONTRACT
from adaptive_agent_harness.runtime.vision_standalone import (
    Arm64MaterializationAuthority,
    Arm64MaterializationSessionPolicy,
)

PREVIOUS = Path("artifacts/phase17-r18-security-20261030/prepared-final-r6")
PREVIOUS_SHA = "de496bbf00f3bef2702238a2bcc358d743b2a5b9491c502d6fa18f762469c98d"


def create_review(
    output: Path,
    plan: dict,
    pending: dict,
    mount: dict,
    trust: dict,
    inputs: dict,
    base: dict,
    *,
    independent_observer: bool = False,
):
    """Serialization only; templates are REQUESTED and cannot authorize the runner."""
    output = output.absolute()
    no_symlink_ancestors(output)
    if output.exists() or not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ROOTFS_NEW_REVIEW_DIRECTORY")
    plan = copy.deepcopy(plan)
    plan.update(
        destination=str(output / "execution/rootfs"), implementation_sha256=implementation_hash()
    )
    validate_materialization_plan(plan)
    mount = copy.deepcopy(mount)
    mount.update(
        rootfs_source=str(output / "execution/rootfs"),
        payload_source=str(output / "execution/rootfs/opt/vision-runtime"),
        qemu_source=str(output / "r20-future-support/qemu-aarch64-static"),
        support_source=str(output / "r20-future-support"),
        actual_mount_verified=False,
        actual_source_inodes=None,
        sources_exist=False,
        guest_owner_attested=False,
    )
    mount.pop("environment_sha256", None)
    command = [
        str(Path(sys.executable).absolute()),
        "-m",
        "scripts.run_arm64_materialization",
        str(output / "execution-approval-request.json"),
        "--authorization",
        str(output / "authorization.json"),
    ]
    environment = {
        "protocol": PROTOCOL,
        "purpose": "LOCAL_STATIC_ROOTFS_AND_INERT_LAYER_ONLY_NO_RUNTIME",
        "architecture": "aarch64",
        "python": "3.12.15",
        "base_loader_qemu": base,
        "input_evidence_sha256": content_hash(inputs),
        "execution_script_inventory_sha256": content_hash(script_inventory()),
        "process_strategy": "ONE_PRESTARTED_LIMITED_RESTORER_AND_IN_PROCESS_DEB_NO_POST_LIMIT_FORKS",
        "materialization_plan_sha256": content_hash(plan),
        "guest_manifest_sha256": content_hash(plan["guest_entries"]),
        "staging_manifest_sha256": content_hash(plan["entries"]),
        "mount_contract_sha256": content_hash(mount),
        "command_sha256": content_hash(command),
        "static_trust_sha256": content_hash(trust),
        "content_review_sha256": pending["review_sha256"],
        "host_uid": os.getuid(),
        "host_gid": os.getgid(),
        "guest_uid": 65532,
        "guest_gid": 65532,
        "network": "none",
        "runtime_authorized": False,
    }
    if independent_observer:
        environment["independent_observer"] = OBSERVER_CONTRACT
        environment["process_strategy"] = (
            "TWO_PRESTARTED_CHILDREN_OBSERVER_AND_RESTORER_NO_POST_LIMIT_FORKS"
        )
    env = content_hash(environment)
    mount["environment_sha256"] = env
    pending = copy.deepcopy(pending)
    pending.update(
        environment_sha256=env,
        environment=environment,
        mount_contract=mount,
        materialization_plan_sha256=content_hash(plan),
        approval=None,
        scope="STATIC_PLACEMENT_ONLY_R20_IMPORT_REQUIRES_NEW_ENVIRONMENT_APPROVAL",
    )
    expires = datetime.now(UTC) + timedelta(hours=24)
    scope = {
        "protocol": PROTOCOL,
        "project_root": str(Path.cwd()),
        "session_id": str(uuid4()),
        "expires_at": expires.isoformat(),
        "maximum_attempts": 1,
        "maximum_seconds": 1800,
        "archive_backend": "IN_PROCESS_DEB_XZ_GZIP_TAR",
        "restore_strategy": "PRESTART_LIMIT_ACK_THEN_WAIT_FOR_STAGE",
        "maximum_owned_worker_processes": 2,
        "post_limit_child_creation": False,
        "downloads": 0,
        "network_requests": 0,
        "Docker_runs": 0,
        "QEMU_runs": 0,
        "Agent_runs": 0,
        "package_installations": 0,
        "image_imports": 0,
        "network": "none",
        "execution_root": str(output / "execution"),
        "implementation_sha256": implementation_hash(),
        "script_inventory_sha256": content_hash(script_inventory()),
        "plan_sha256": content_hash(plan),
        "staging_manifest_sha256": content_hash(plan["entries"]),
        "guest_manifest_sha256": content_hash(plan["guest_entries"]),
        "expected_entries": len(plan["entries"]),
        "environment_sha256": env,
        "static_trust": trust,
        "input_sha256": inputs,
        "execution_file_sha256": {
            **script_inventory(),
            **{
                str(p.absolute()): sha(p)
                for p in [
                    Path("scripts/run_arm64_materialization.py"),
                    Path("scripts/prepare_arm64_materialization_review.py"),
                    Path("/usr/bin/dpkg-deb"),
                    Path(sys.executable).resolve(),
                ]
            },
        },
        "command": command,
        "command_sha256": content_hash(command),
        "restore_command": [
            str(Path(sys.executable).absolute()),
            "-m",
            "scripts.run_arm64_materialization",
            str(output / "execution"),
            "--await-stage",
            "--review",
            str(output / "execution-approval-request.json"),
        ],
        "resources": {
            "cpu_affinity": sorted(os.sched_getaffinity(0))[:2],
            "address_space_bytes": 3 * 1024**3,
            "real_uid_task_limit": 128,
            "storage_bytes": 2 * 1024**3,
            "cpu_seconds": 1800,
        },
        "resource_enforcement": "TWO_FIXED_WORKERS; RESTORER_FORKED_BEFORE_BOTH_WORKER_AFFINITY_AS_NPROC_LIMIT_ACKS; NO_POST_LIMIT_FORKS; NOT_AGGREGATE_CGROUP_QUOTAS",
        "network_enforcement": "NO_NETWORK_OPERATIONS; NOT_A_RUNTIME_NETWORK_NAMESPACE",
        "host_policy": BridgeDirectABIWatchdogPolicy().model_dump(mode="json"),
        "extra_minimum_host_available_bytes": 3 * 1024**3,
        "restore_seconds": 120,
        "freshness": "UNKNOWN; exact static snapshot acceptance only",
        "cleanup": "Archive-reader children reaped; preserve RootFS/layer/Receipt/Audit; residuals HALT",
        "authorization_sha_source": "AAH_ROOTFS_REVIEW_SHA256 supplied from exact operator approval",
        "runtime_trust_status": "BLOCKED_R20_SEPARATE_EXACT_REVIEW_REQUIRED",
    }
    scope["restore_command_sha256"] = content_hash(scope["restore_command"])
    if independent_observer:
        scope["independent_observer"] = OBSERVER_CONTRACT
        scope["maximum_owned_worker_processes"] = 3
        scope["observer_command"] = [
            str(Path(sys.executable).absolute()),
            "-m",
            "scripts.run_arm64_materialization",
            str(output / "execution"),
            "--observe-host",
            "--review",
            str(output / "execution-approval-request.json"),
        ]
        scope["observer_command_sha256"] = content_hash(scope["observer_command"])
        scope["resource_enforcement"] = (
            "THREE_FIXED_SAME_UID_PROCESSES; BOTH_CHILDREN_BEFORE_LIMITS; "
            "ALL_AFFINITY_AS_NPROC_ACK; NO_POST_LIMIT_FORKS; NOT_AGGREGATE_CGROUP_QUOTAS"
        )
    output.mkdir(mode=0o700, parents=True)
    save(output, "materialization-plan.json", plan)
    save(output, "mount-contract.pending.json", mount)
    save(output, "environment.json", environment)
    save(output, "pydantic-content-review.pending.json", pending)
    requests = [
        IntegrationApproval(
            action=action,
            subject_sha256=subject,
            approved_by="PENDING_EXPLICIT_USER_APPROVAL",
            expires_at=expires,
            status="REQUESTED",
        ).model_dump(mode="json")
        for action, subject in grant_subjects(scope, plan)
    ]
    save(
        output,
        "authorization-request.json",
        {
            "grants": requests,
            "credential_approval_request": {
                "status": "REQUESTED",
                "review_sha256": pending["review_sha256"],
                "environment_sha256": env,
                "purpose": "Static RootFS placement only; no Import/load approval",
                "expires_at": expires.isoformat(),
            },
        },
    )
    review = {
        "status": "REQUESTED",
        "execution_authorized": False,
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "component_sha256": {
            n: sha(output / n)
            for n in [
                "materialization-plan.json",
                "mount-contract.pending.json",
                "environment.json",
                "pydantic-content-review.pending.json",
            ]
        },
        "commands": [command],
        "approvals": requests,
        "runtime_execution_authorized": False,
    }
    save(output, "execution-approval-request.json", review)
    return {
        "review_sha256": sha(output / "execution-approval-request.json"),
        "expires_at": expires.isoformat(),
        "status": "REQUESTED_NOT_APPROVED",
        "rootfs_created": False,
    }


def prepare(output: Path, recovery: Path | None = None):
    previous = load_json(PREVIOUS / "execution-approval-request.json", PREVIOUS_SHA)
    if previous["status"] != "BLOCKED_NOT_REQUESTED":
        raise ValueError("ROOTFS_PARENT_SCOPE")
    pins = {}
    for path, digest in load_json(PREVIOUS / "preservation.json")["inputs"].items():
        bind_file(Path(path), digest, pins)
    for name, digest in previous["component_sha256"].items():
        bind_file(PREVIOUS / name, digest, pins)
    bind_file(PREVIOUS / "execution-approval-request.json", PREVIOUS_SHA, pins)
    plan = load_json(
        PREVIOUS / "materialization-plan.json", previous["materialization_plan_file_sha256"]
    )
    pending = load_json(PREVIOUS / "pydantic-content-review.pending.json")
    snapshot = load_json(PREVIOUS / "signed-metadata-recheck.json")
    proof = snapshot["release_proof"]
    trust = {
        "purpose": "LOCAL_INERT_PLACEMENT_ONLY_NO_LOADING",
        "freshness": "UNKNOWN",
        "snapshot_proof_sha256": sha(PREVIOUS / "signed-metadata-recheck.json"),
        "inrelease_sha256": proof["inrelease_sha256"],
        "signer": proof["signer_fingerprint"],
        "release_date": proof["release"]["Date"],
        "valid_until": proof["release"].get("Valid-Until"),
        "signed_snapshot_only_not_repository_currency": True,
        "Managed_policy_changed": False,
        "rpath_static_evidence_sha256": sha(PREVIOUS / "runtime-rpath-review.pending.json"),
        "runtime_rpath_approval": False,
        "artifact_reuse_only_no_RPATH_policy_change": True,
        "permission_changes": 12,
        "pandas_projection_files": 396,
    }
    base = load_json(PREVIOUS / "runtime-trust-subject.json")["base_loader_qemu"]
    if recovery is not None:
        recovery = recovery.absolute()
        no_symlink_ancestors(recovery)
        if not recovery.is_relative_to(Path.cwd() / "artifacts"):
            raise ValueError("ROOTFS_RECOVERY_EVIDENCE_PATH")
        parent_sha = "a7bd9f64dcc55ded7452658fe3436f0e965284c57c7bb18fa29a73b4942a9eeb"
        bind_file(recovery.parent / "execution-approval-request.json", parent_sha, pins)
        policy = Arm64MaterializationSessionPolicy.model_validate_json(
            (recovery / "session-policy.json").read_bytes()
        )
        authority = Arm64MaterializationAuthority.__new__(Arm64MaterializationAuthority)
        authority.policy = policy
        authority.db = sqlite3.connect(
            "file:" + str(recovery / "session.sqlite") + "?mode=ro", uri=True
        )
        try:
            state = authority.snapshot()
        finally:
            authority.db.close()
        if (
            policy.review_sha256 != parent_sha
            or state["used"] != 1
            or not state["halted"]
            or state["pending"]
            or state["completed"]
        ):
            raise ValueError("ROOTFS_RECOVERY_PARENT_STATE")
        for file in recovery.iterdir():
            if file.is_file() and not file.name.endswith(("-wal", "-shm")):
                bind_file(file, sha(file), pins)
        diagnostics = recovery.parent.parent / "post-live-diagnostics"
        for name in [
            "partial-rootfs-manifest.json",
            "failure-analysis.json",
            "failed-execution-evidence-index.json",
        ]:
            bind_file(diagnostics / name, sha(diagnostics / name), pins)
        validation = Path(
            "artifacts/phase17-r19-process-recovery-20261030/existing-deb-inprocess-validation.json"
        ).absolute()
        bind_file(validation, sha(validation), pins)
        trust["recovery"] = {
            "previous_review_sha256": parent_sha,
            "previous_session_id": str(policy.session_id),
            "used": 1,
            "halted": True,
            "new_session_required": True,
            "old_output_reused": False,
            "inprocess_deb_validation_sha256": sha(validation),
            "process_budget_snapshot": process_budget(),
        }
    result = create_review(
        output,
        plan,
        pending,
        load_json(PREVIOUS / "mount-contract.pending.json"),
        trust,
        pins,
        base,
    )
    save(
        output,
        "preservation.json",
        {
            "inputs": pins,
            "preserved": all(sha(Path(n)) == d for n, d in pins.items()),
            "actual_materialization_or_runtime": False,
        },
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--recovery-from", type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output, args.recovery_from)))
