"""Explicit-grant orchestration over the existing ROS verifier and Audit Writer.

No work happens on import. A review, its externally approved grants, and a fresh
output directory are mandatory. The old HALTED metadata controller is untouched.
"""

import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.apt_repository import ROSPackagesSession
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.apt_repository import (
    claim_devtest_release_exception,
    verify_upstream_packages_index,
    verify_upstream_release,
)
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.managed import implementation_hash


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def packages_curl_arguments(scope: ROSPackagesSession) -> list[str]:
    """One exact HTTP object, no redirects, config files, retries or other protocols."""
    return [
        "/usr/bin/curl",
        "--disable",
        "--proto",
        "=http",
        "--max-redirs",
        "0",
        "--retry",
        "0",
        "--connect-timeout",
        "15",
        "--max-time",
        "60",
        "--max-filesize",
        str(scope.index_size_bytes),
        "--fail",
        "--silent",
        "--show-error",
        "--url",
        scope.url,
    ]


def _curl(scope: ROSPackagesSession, fd: int, timeout: float) -> dict:
    argv = packages_curl_arguments(scope) + [
        "--output",
        f"/proc/self/fd/{fd}",
        "--write-out",
        "%{http_code}\n%{url_effective}\n%{size_download}\n%{remote_ip}\n",
    ]
    result = subprocess.run(
        argv,
        cwd=Path(scope.policy.output_root),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        pass_fds=(fd,),
        timeout=timeout,
        check=False,
    )
    info = result.stdout.decode(errors="replace").splitlines()
    return {
        "argv": argv,
        "exit_code": result.returncode,
        "http_status": info[0] if len(info) == 4 else None,
        "effective_url": info[1] if len(info) == 4 else None,
        "reported_bytes": info[2] if len(info) == 4 else None,
        "remote_ip": info[3] if len(info) == 4 else None,
        "stderr": result.stderr.decode(errors="replace")[:16384],
        "transport": "EXPLICIT_HTTP_NOT_TLS",
    }


def restore_packages_session(root: Path) -> dict:
    """Read-only checks shared by independent-process restoration and regressions."""

    def load(name):
        raw, _ = read_regular(root, name, 16 * 1024**2, reject_hardlinks=True)
        return json.loads(raw)

    receipt, ledger, claim = [
        load(n) for n in ("receipt.json", "ledger.json", "session-claim.json")
    ]
    if (
        receipt["ledger_sha256"] != _sha(root / "ledger.json")
        or receipt["audit_sha256"] != _sha(root / "audit.sqlite3")
        or any(
            receipt[k] != ledger[k] or ledger[k] != claim[k]
            for k in ("run_id", "session_id", "review_sha256", "scope_sha256")
        )
        or receipt["pending_queue"] != 0
        or receipt["status"] != ledger["status"]
        or not receipt["checkpoint"]["verified"]
        or ledger["requests_reserved"] not in (0, 1)
    ):
        raise ValueError("METADATA_RECEIPT_LEDGER_MISMATCH")
    for name, digest in receipt["evidence_sha256"].items():
        if "/" in name or _sha(root / name) != digest:
            raise ValueError("METADATA_RECEIPT_EVIDENCE_MISMATCH")
    audit = verify_attempt_audit(root / "audit.sqlite3", receipt["audit"]["events"])
    if audit != receipt["audit"]:
        raise ValueError("METADATA_AUDIT_RESTORE_MISMATCH")
    if ledger["requests_reserved"]:
        consumed = load("freshness-exception-used.json")
        if (
            consumed["packages_requests_consumed"] != 1
            or any(consumed[k] != ledger[k] for k in ("run_id", "session_id"))
            or consumed["policy_sha256"] != ledger["policy_sha256"]
        ):
            raise ValueError("METADATA_CONSUMPTION_MISMATCH")
    return {"verified": True, "audit": audit, "requests_reserved": ledger["requests_reserved"]}


def _independent_restore(root: Path) -> dict:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,sys;from pathlib import Path;"
            "from adaptive_agent_harness.porting.ros_metadata_session import restore_packages_session;"
            "print(json.dumps(restore_packages_session(Path(sys.argv[1]))))",
            str(root),
        ],
        cwd=Path(__file__).resolve().parents[3],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=15,
        check=True,
    )
    return {**json.loads(result.stdout), "independent_process": True}


def execute_packages_session(
    review_path: Path,
    review_sha256: str,
    grants: Sequence[IntegrationApproval],
    *,
    transport: Callable = _curl,
    clock: Callable = time.monotonic,
    utc_now: Callable = lambda: datetime.now(UTC),
    audit_factory: Callable = PersistentAttemptAudit,
    restore: Callable = _independent_restore,
) -> dict:
    """Consume a new session exactly once; never fabricate approvals or resume it.

    Injected transport/clock/Audit ports support offline fixtures. Production uses
    pinned curl and the existing WAL/FULL writer, with five-second Critical Audit.
    The durable claim counts failed dispatches too. Root existence blocks restart.
    """
    raw, _ = read_regular(review_path.parent, review_path.name, 4 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != review_sha256:
        raise ValueError("METADATA_REVIEW_SHA_MISMATCH")
    review = json.loads(raw)
    scope = ROSPackagesSession.model_validate(review["scope"])
    subject = content_hash(scope.model_dump(mode="json"))
    policy = scope.policy
    policy_hash = content_hash(policy.model_dump(mode="json"))
    expected = {
        (IntegrationAction.SESSION_OPEN, subject),
        (IntegrationAction.TOOL, subject),
        (IntegrationAction.TOOL, policy_hash),
        (IntegrationAction.TERMINATE, subject),
    }
    if review["scope_sha256"] != subject or len(grants) != 4:
        raise ValueError("METADATA_APPROVAL_SET_INVALID")
    if {(g.action, g.subject_sha256) for g in grants} != expected:
        raise ValueError("METADATA_APPROVAL_SET_INVALID")

    def current():
        instant = utc_now()
        if not policy.valid_from <= instant < policy.expires_at:
            raise ValueError("METADATA_SESSION_WINDOW_INVALID")
        for grant in grants:
            if grant.review_sha256 != review_sha256 or grant.expires_at > policy.expires_at:
                raise ValueError("METADATA_APPROVAL_REVIEW_OR_EXPIRY_MISMATCH")
            grant.require(grant.action, grant.subject_sha256, now=instant)
        return instant

    current()
    if scope.implementation_sha256 != implementation_hash() or scope.curl_sha256 != _sha(
        Path("/usr/bin/curl")
    ):
        raise ValueError("METADATA_IMPLEMENTATION_OR_TOOL_CHANGED")
    preserved = dict(scope.bound_files)
    if (
        preserved.get(scope.inrelease_path) != policy.release_sha256
        or preserved.get(scope.keyring_path) != policy.keyring_sha256
    ):
        raise ValueError("METADATA_PINNED_INPUT_BINDING_REQUIRED")
    preserved[str(review_path.absolute())] = review_sha256
    for name, digest in preserved.items():
        path = Path(name)
        if not path.is_absolute():
            raise ValueError("METADATA_ABSOLUTE_INPUT_REQUIRED")
        no_symlink_ancestors(path)
        if _sha(path) != digest:
            raise ValueError("METADATA_BOUND_INPUT_CHANGED")
    # Forbid implicit proxy routing and all curl/CA environment overrides.
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "CURL_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ):
        if os.environ.get(name):
            raise ValueError("METADATA_NETWORK_ENVIRONMENT_NOT_REVIEWED:" + name)
    root = Path(policy.output_root)
    no_symlink_ancestors(root)
    if any(Path(name).is_relative_to(root) for name in preserved):
        raise ValueError("METADATA_INPUT_INSIDE_OUTPUT")
    root.mkdir(mode=0o700)  # Exclusive even after a failed/expired previous attempt.

    def save(name, value):
        fd = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    identity = dict(
        run_id=str(policy.run_id),
        session_id=str(policy.session_id),
        review_sha256=review_sha256,
        scope_sha256=subject,
    )
    save("session-claim.json", {**identity, "policy_sha256": policy_hash})
    save("grants.json", [g.model_dump(mode="json") for g in grants])
    save("preservation-before.json", preserved)
    start = clock()
    sink = audit_factory(root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy())
    count, reserved, calls = 0, 0, 0
    timings, secondary = [], []
    first = proof = index_proof = checkpoint = audit_proof = restored = None

    def audit(kind, payload):
        nonlocal count
        begin = clock()
        event = {
            **identity,
            "audit_event_id": f"{policy.run_id}:{count + 1}:{kind}",
            "kind": kind,
            "created_at": utc_now().isoformat(),
            "payload": payload,
        }
        try:
            result = sink([event])
        except Exception as exc:
            count += getattr(exc, "audit_timing", {}).get("committed", 0)
            raise
        count += result["committed"]
        timings.append({"kind": kind, "seconds": clock() - begin, "transaction": result})
        if result["committed"] != 1 or clock() - begin >= scope.critical_audit_seconds:
            raise TimeoutError("METADATA_CRITICAL_AUDIT_FAILED")

    kwargs = dict(
        keyring_sha256=policy.keyring_sha256,
        fingerprint=policy.signing_fingerprint,
        execution_mode="DEV_TEST",
        dev_test_exception=policy,
        exception_approval=next(g for g in grants if g.subject_sha256 == policy_hash),
        session_id=policy.session_id,
        run_id=policy.run_id,
        review_sha256=review_sha256,
    )
    try:
        audit("SESSION_OPEN", {"policy_sha256": policy_hash})
        inrelease, key = Path(scope.inrelease_path), Path(scope.keyring_path)
        proof = verify_upstream_release(inrelease, key, now=current(), **kwargs)
        expected_entry = {"sha256": scope.index_sha256, "size_bytes": scope.index_size_bytes}
        if proof["sha256_entries"].get(scope.index_relative) != expected_entry:
            raise ValueError("METADATA_SIGNED_INDEX_SCOPE_MISMATCH")
        save("authenticated-release.json", proof)
        audit(
            "INVOKE_TOOL",
            {"url": scope.url, "expected": expected_entry, "policy_sha256": policy_hash},
        )
        current()
        claim_devtest_release_exception(
            policy,
            kwargs["exception_approval"],
            release_proof=proof,
            execution_mode="DEV_TEST",
            session_id=policy.session_id,
            run_id=policy.run_id,
            review_sha256=review_sha256,
            now=utc_now(),
        )
        reserved = 1
        save(
            "request-reservation.json", {**identity, "requests_reserved": 1, "retry_allowed": False}
        )
        audit("EXCEPTION_CONSUMED", {"claim_sha256": _sha(root / "freshness-exception-used.json")})
        current()
        remaining = scope.maximum_seconds - (clock() - start)
        if remaining <= 0:
            raise TimeoutError("METADATA_SESSION_DEADLINE")
        if scope.implementation_sha256 != implementation_hash() or any(
            _sha(Path(name)) != digest for name, digest in preserved.items()
        ):
            raise ValueError("METADATA_INPUT_CHANGED_BEFORE_DISPATCH")
        path = root / "Packages.gz.part"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            calls = 1
            result = transport(scope, fd, min(65, remaining))
            os.fsync(fd)
        finally:
            os.close(fd)
        save("http-result.json", result)
        if (
            result["exit_code"] != 0
            or result["http_status"] != "200"
            or result["effective_url"] != scope.url
        ):
            raise ValueError("METADATA_HTTP_FAILURE")
        current()
        if clock() - start >= scope.maximum_seconds:
            raise TimeoutError("METADATA_SESSION_DEADLINE")
        # Verify the quarantined file before assigning the authenticated name.
        index_proof = verify_upstream_packages_index(
            inrelease,
            path,
            key,
            index_relative=scope.index_relative,
            maximum_decoded_bytes=scope.maximum_decoded_bytes,
            now=utc_now(),
            **kwargs,
        )
        current()
        if clock() - start >= scope.maximum_seconds:
            raise TimeoutError("METADATA_SESSION_DEADLINE")
        os.link(path, root / "Packages.gz", follow_symlinks=False)
        path.unlink()
        save("authenticated-packages.json", index_proof)
        audit(
            "PACKAGES_INDEX_VERIFIED",
            {"index_sha256": index_proof["index_sha256"], "dependency_closure_verified": False},
        )
    except Exception as exc:
        first = {"type": type(exc).__name__, "message": str(exc)}
        if isinstance(exc, subprocess.CalledProcessError):
            first.update(
                exit_code=exc.returncode,
                stdout=(exc.stdout or b"").decode(errors="replace")[:65536],
                stderr=(exc.stderr or b"").decode(errors="replace")[:65536],
            )
    finally:
        try:
            audit("TERMINATE_AGENT", {"first_failure": first, "subprocesses_reaped": True})
        except Exception as exc:
            secondary.append({"stage": "TERMINATE_AUDIT", "message": str(exc)})
        try:
            checkpoint = sink.finish_storage()
            if not checkpoint["verified"]:
                raise ValueError("METADATA_CHECKPOINT_FAILED")
            audit_proof = verify_attempt_audit(root / "audit.sqlite3", count)
        except Exception as exc:
            secondary.append({"stage": "AUDIT_FINALIZER", "message": str(exc)})
        reserved = int((root / "freshness-exception-used.json").exists())
        try:
            unchanged = all(_sha(Path(name)) == digest for name, digest in preserved.items())
        except OSError:
            unchanged = False
        if not unchanged:
            secondary.append({"stage": "PRESERVATION", "message": "BOUND_INPUT_CHANGED"})
        ledger = {
            **identity,
            "policy_sha256": policy_hash,
            "requests_reserved": reserved,
            "http_dispatches": calls,
            "maximum_requests": 1,
            "retries": 0,
            "status": "HALTED" if first or secondary else "RECORDED_PENDING_INDEPENDENT_RESTORE",
            "first_failure": first,
            "secondary_errors": secondary,
        }
        try:
            save("ledger.json", ledger)
            save("audit-timings.json", timings)
            evidence = {
                p.name: _sha(p)
                for p in root.iterdir()
                if p.name
                in {
                    "session-claim.json",
                    "grants.json",
                    "freshness-exception-used.json",
                    "request-reservation.json",
                    "authenticated-release.json",
                    "authenticated-packages.json",
                    "audit-timings.json",
                    "Packages.gz",
                    "http-result.json",
                    "preservation-before.json",
                }
            }
            save(
                "receipt.json",
                {
                    **identity,
                    "status": ledger["status"],
                    "ledger_sha256": _sha(root / "ledger.json"),
                    "audit_sha256": _sha(root / "audit.sqlite3"),
                    "audit": audit_proof,
                    "pending_queue": 0,
                    "checkpoint": checkpoint,
                    "writer": "SYNCHRONOUS_PERSISTENT_WAL_FULL",
                    "preservation_verified": unchanged,
                    "evidence_sha256": evidence,
                },
            )
            restored = restore(root)
            if not restored.get("verified"):
                raise ValueError("METADATA_INDEPENDENT_RESTORE_FAILED")
            save("separate-process-restore.json", restored)
        except Exception as exc:
            secondary.append({"stage": "RECEIPT_LEDGER_RESTORE", "message": str(exc)})
        success = bool(not first and not secondary and restored and index_proof)
        report = {
            "status": "COMPLETED" if success else "HALTED",
            "identity": identity,
            "first_failure": first,
            "secondary_errors": secondary,
            "requests_reserved": reserved,
            "http_dispatches": calls,
            "retries": 0,
            "signature_verified": bool(proof),
            "historical_not_latest": True,
            "audit": audit_proof,
            "checkpoint": checkpoint,
            "restore": restored,
            "preservation_verified": unchanged,
            "cleanup": "OWNED_SUBPROCESSES_REAPED",
            "bridge_candidates": index_proof["bridge_candidates"] if index_proof else [],
            "dependency_analysis": index_proof["dependency_analysis"] if index_proof else None,
            "verdicts": {
                "ROS_PACKAGES_INDEX_VERIFIED": success,
                "ROS_GZ_BRIDGE_DEPENDENCY_ANALYZED": bool(
                    success and index_proof["bridge_candidates"]
                ),
                "ROS_GZ_BRIDGE_DEPENDENCIES_LOCKED": False,
            },
            "dependency_lock": "BLOCKED_TRANSITIVE_CLOSURE_FINAL_OCI_STATE_AND_ABI_UNVERIFIED",
            "phase6a": "BLOCKED / INCONCLUSIVE",
        }
        save("final-report.json", report)
    return report


def main() -> int:
    """Grants must be supplied by the trusted operator, never promoted from REQUESTED."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--review-sha256", required=True)
    parser.add_argument("--grants", type=Path, required=True)
    args = parser.parse_args()
    raw, _ = read_regular(args.grants.parent, args.grants.name, 1024**2, reject_hardlinks=True)
    grants = [IntegrationApproval.model_validate(row) for row in json.loads(raw)]
    report = execute_packages_session(args.review, args.review_sha256, grants)
    print(json.dumps(report))
    return 0 if report["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
