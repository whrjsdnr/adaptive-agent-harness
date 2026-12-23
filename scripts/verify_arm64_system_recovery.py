"""Exact-grant local static adapter using existing DEB/Session/Audit machinery.

No transport, package installation or guest execution entrypoint is exposed.
"""

import argparse
import hashlib
import json
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from scripts import arm64_system_debs as acquisition
from scripts import vision_dependency_metadata as session
from scripts.prepare_arm64_system_recovery import OPERATION, ORIGINAL, read_json

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.arm64_debs import inspect_system_deb
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.managed import implementation_hash

ACTIONS = {"SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT"}


def verify_grants(review, expected_sha, grants):
    parsed = [IntegrationApproval.model_validate(g) for g in grants]
    if len(parsed) != 3 or {g.action.value for g in parsed} != ACTIONS:
        raise ValueError("LLVM_STATIC_EXACT_GRANTS_REQUIRED")
    for grant in parsed:
        if grant.review_sha256 != expected_sha or grant.expires_at > datetime.fromisoformat(
            review["scope"]["expires_at"]
        ):
            raise ValueError("LLVM_STATIC_GRANT_BINDING")
        grant.require(grant.action, review["scope_sha256"])


def validate(path: Path, expected_sha: str, grants):
    session.no_symlink_ancestors(path)
    if session.sha(path) != expected_sha:
        raise ValueError("LLVM_STATIC_REVIEW_SHA")
    review = read_json(path)
    scope = review["scope"]
    expected_command = [
        str(Path(sys.executable).absolute()),
        "-m",
        "scripts.verify_arm64_system_recovery",
        str(path.absolute()),
    ]
    if (
        content_hash(scope) != review["scope_sha256"]
        or not path.absolute().is_relative_to(Path.cwd() / "artifacts")
        or scope["operation"] != OPERATION
        or scope["mode"] != "DEV_TEST"
        or datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"])
        or scope["implementation_sha256"] != implementation_hash()
        or scope["maximum_seconds"] != 1800
        or scope["maximum_static_validation_attempts"] != 1
        or any(
            scope[k] != 0
            for k in ("maximum_requests", "downloads", "installations", "Docker_runs", "QEMU_runs")
        )
        or scope["network"] != "none"
        or scope["concurrency"] != 1
        or scope["runtime_loading_authorized"] is not False
        or scope["native_runtime_stage"] != "BLOCKED_NOT_REQUESTED"
        or scope["minimum_disk_bytes"] != 4 * 1024**3
        or scope["host_minimum_available_bytes"] != 3 * 1024**3
        or scope["host_memory_full_avg10_limit"] != 10
        or scope["host_swap_growth_limit_bytes"] != 256 * 1024**2
        or scope["oom_increase_or_unknown"] != "HALT"
        or scope["artifacts"] != acquisition.pinned_plan()["artifacts"]
        or review["commands"] != [expected_command]
        or scope["command_sha256"] != content_hash(expected_command)
        or scope["execution_root"] != str(path.absolute().parent / "execution")
    ):
        raise ValueError("LLVM_STATIC_REVIEW_SCOPE")
    mandatory = [
        Path(__file__).absolute(),
        acquisition.BASE.absolute(),
        acquisition.BASE_STATUS.absolute(),
        (path.parent.parent / "rootfs-static-inventory.json").absolute(),
        (path.parent.parent / "host-source-permissions.json").absolute(),
        *[(ORIGINAL / f"metadata-{i}.partial").absolute() for i in range(41)],
    ]
    if any(str(p) not in scope["bound_files"] for p in mandatory):
        raise ValueError("LLVM_STATIC_INPUT_UNBOUND")
    for name, digest in scope["bound_files"].items():
        p = Path(name)
        raw, _ = session.read_regular(p.parent, p.name, 256 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("LLVM_STATIC_BOUND_FILE_CHANGED")
    permissions = read_json(path.parent.parent / "host-source-permissions.json")
    if len(permissions["files"]) != 41:
        raise ValueError("LLVM_STATIC_PERMISSION_COVERAGE")
    for row in permissions["files"]:
        p = Path(row["path"])
        session.no_symlink_ancestors(p)
        info = p.stat()
        if (
            info.st_uid != row["uid"]
            or info.st_gid != row["gid"]
            or info.st_ino != row["inode"]
            or info.st_nlink != 1
            or oct(stat.S_IMODE(info.st_mode)) != row["mode"]
            or info.st_mode & 0o022
        ):
            raise ValueError("LLVM_STATIC_SOURCE_PERMISSION_OR_INODE_CHANGED")
    verify_grants(review, expected_sha, grants)
    return review


def restore(root: Path):
    receipt = read_json(root / "receipt.json")
    if not receipt["checkpoint"]["verified"] or receipt["pending_queue"] != 0:
        raise ValueError("LLVM_STATIC_DURABILITY")
    for name, digest in receipt["evidence_sha256"].items():
        raw, _ = session.read_regular(root, name, 256 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("LLVM_STATIC_EVIDENCE_CHANGED")
    ledger = read_json(root / "ledger.json")
    claim = read_json(root / "claim.json")
    if ledger["static_attempts_used"] != 1 or any(
        ledger[k] != claim[k] or receipt[k] != claim[k]
        for k in ("session_id", "run_id", "review_sha256")
    ):
        raise ValueError("LLVM_STATIC_LEDGER_CHANGED")
    return {
        "read_only": True,
        "verified": True,
        "audit": verify_attempt_audit(root / "audit.sqlite3", receipt["audit_events"]),
        "status": ledger["status"],
    }


def execute(path, expected_sha, grants):
    review = validate(path, expected_sha, grants)
    scope = review["scope"]
    root = Path(scope["execution_root"])
    session.no_symlink_ancestors(root)
    root.mkdir(mode=0o700, exist_ok=False)
    identity = {k: scope[k] for k in ("session_id", "run_id")}
    identity["review_sha256"] = expected_sha
    session.save(root, "claim.json", identity)
    session.save(
        root,
        "reservation.json",
        {
            **identity,
            "static_attempts_used": 1,
            "maximum_static_validation_attempts": 1,
            "requests_used": 0,
        },
    )
    session.save(root, "grants.json", grants)
    sink = PersistentAttemptAudit(
        root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy()
    )
    count, failure, candidates = 0, None, []
    observer = acquisition.Transport(scope, root)  # check() only; fetch() is never invoked.

    def event(kind, payload):
        nonlocal count
        result = sink(
            [
                {
                    **identity,
                    "kind": kind,
                    "audit_class": "CRITICAL",
                    "audit_event_id": f"{scope['run_id']}:{count}:{kind}",
                    "payload": payload,
                }
            ]
        )
        if result["committed"] != 1:
            raise ValueError("LLVM_STATIC_AUDIT_COMMIT")
        count += 1

    try:
        event(
            "SESSION_OPEN", {"scope_sha256": review["scope_sha256"], "static_attempts_reserved": 1}
        )
        # Check before the potentially expensive local index/signature pass,
        # not only after it at the first DEB. Protection thresholds are unchanged.
        observer.check()
        acquisition.recheck_metadata(acquisition.pinned_plan())
        entries = read_json(path.parent.parent / "rootfs-static-inventory.json")["entries"]
        for i, pin in enumerate(scope["artifacts"]):
            observer.check()
            proof = inspect_system_deb(
                ORIGINAL / f"metadata-{i}.partial",
                pin,
                observer.check,
                runpath_approval=scope["llvm_subject"],
                rootfs_entries=entries,
            )
            name = f"deb-{i}-static.json"
            session.save(root, name, proof)
            candidates.append(
                {
                    "package": pin["package"],
                    "artifact_bytes": pin["size_bytes"],
                    "report": name,
                    "report_sha256": session.sha(root / name),
                }
            )
            event(
                "INVOKE_TOOL",
                {
                    "package": pin["package"],
                    "source_sha256": pin["sha256"],
                    "report_sha256": candidates[-1]["report_sha256"],
                },
            )
        acquisition.finalize(scope, root, candidates, check=observer.check)
    except Exception as exc:
        failure = {"type": type(exc).__name__, "reason": str(exc)}
    try:
        event("TERMINATE_AGENT", {"failure": failure, "native_execution": False, "requests": 0})
        checkpoint = sink.finish_storage()
        if not checkpoint["verified"]:
            raise ValueError("LLVM_STATIC_CHECKPOINT_FAILED")
    except Exception as exc:
        failure = {"type": type(exc).__name__, "reason": str(exc), "prior_failure": failure}
        checkpoint = {"verified": False}
    session.save(
        root,
        "resources.json",
        {"samples": observer.samples, "scope": "HOST_POINT_SAMPLING_STATIC_ONLY"},
    )
    session.save(
        root,
        "ledger.json",
        {
            **identity,
            "status": "HALTED" if failure else "PENDING_INDEPENDENT_RESTORE",
            "static_attempts_used": 1,
            "requests_used": 0,
            "failure": failure,
        },
    )
    evidence = {
        p.name: session.sha(p)
        for p in root.iterdir()
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))
    }
    session.save(
        root,
        "receipt.json",
        {
            **identity,
            "evidence_sha256": evidence,
            "checkpoint": checkpoint,
            "pending_queue": 0,
            "audit_events": count,
            "runtime_verified": False,
        },
    )
    child = subprocess.run(
        [sys.executable, "-m", "scripts.verify_arm64_system_recovery", "--restore", str(root)],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if child.returncode != 0:
        session.save(
            root,
            "protective-halt.json",
            {
                "status": "HALTED",
                "reason": "INDEPENDENT_RESTORE_FAILED",
                "new_attempts_permitted": False,
            },
        )
        raise ValueError("LLVM_STATIC_INDEPENDENT_RESTORE_FAILED:" + child.stderr[:2048])
    session.save(
        root, "independent-restore.json", {"independent_process": True, **json.loads(child.stdout)}
    )
    session.save(
        root,
        "completion.json",
        {
            "status": "HALTED" if failure else "COMPLETE_STATIC_ONLY",
            "receipt_sha256": session.sha(root / "receipt.json"),
            "new_attempts_permitted": False,
        },
    )
    return {
        "status": "HALTED" if failure else "COMPLETE_STATIC_ONLY",
        "failure": failure,
        "requests": 0,
        "static_attempts": 1,
        "runtime_verified": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--review-sha256")
    parser.add_argument("--approvals", type=Path)
    args = parser.parse_args()
    if args.restore:
        print(json.dumps(restore(args.path.absolute())))
    elif not args.review_sha256 or not args.approvals:
        parser.error("exact review SHA and external explicit grants are required")
    else:
        provided = read_json(args.approvals)
        result = execute(args.path.absolute(), args.review_sha256, provided["grants"])
        print(json.dumps(result))
        if result["failure"]:
            raise SystemExit(1)
