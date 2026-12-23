"""Exact two-document PyPI review/controller; no Wheel download or Agent execution."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.advisor.acquisition import select_vision_pypi_wheel
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.arm64_closure import ARM64_ROOTS, metadata_candidates
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.managed import implementation_hash

ROOTS = (("pandas", "2.2.2"), ("matplotlib", "3.8.4"))
ACTIONS = {"SESSION_OPEN", "CONNECT_NETWORK", "INVOKE_TOOL", "TERMINATE_AGENT"}


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(root, name, value):
    with (root / name).open("x") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def curl_arguments(url):
    return [
        "/usr/bin/curl",
        "--disable",
        "--proto",
        "=https",
        "--max-redirs",
        "0",
        "--retry",
        "0",
        "--connect-timeout",
        "15",
        "--max-time",
        "45",
        "--max-filesize",
        str(4 * 1024**2),
        "--fail",
        "--silent",
        "--show-error",
        "--url",
        url,
    ]


def prepare(root, *, arm64=False, evidence=()):
    project = Path.cwd()
    root = root.absolute()
    if not root.is_relative_to(project / "artifacts"):
        raise ValueError("VISION_METADATA_ARTIFACT_ROOT")
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700, parents=True)
    roots = ARM64_ROOTS if arm64 else ROOTS
    scope = {
        "operation": "ARM64_EXACT_PYPI_METADATA_ONLY"
        if arm64
        else "VISION_EXACT_PYPI_ROOT_METADATA_ONLY",
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "execution_root": str(root / "execution"),
        "maximum_seconds": 600 if arm64 else 300,
        "maximum_requests": len(roots),
        "body_limit_bytes": 4 * 1024**2,
        "requests": [
            {"name": n, "version": v, "url": f"https://pypi.org/pypi/{n}/{v}/json"}
            for n, v in roots
        ],
        "commands": [curl_arguments(f"https://pypi.org/pypi/{n}/{v}/json") for n, v in roots],
        "implementation_sha256": implementation_hash(),
        "curl_sha256": sha("/usr/bin/curl"),
        "bound_files": {
            str(p.absolute()): sha(p)
            for p in [
                Path(__file__),
                project / "src/adaptive_agent_harness/advisor/acquisition.py",
                *(
                    [project / "src/adaptive_agent_harness/porting/arm64_closure.py"]
                    if arm64
                    else []
                ),
                project / "artifacts/phase16-k-vision-standalone-20261028/dependency-gap.json",
                project
                / "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/standalone-plan.json",
                *evidence,
            ]
        },
        "exclusions": [
            "Wheel/sdist downloads",
            "installations",
            "Docker",
            "Agent/Camera Live",
            "proxy/DNS/CA changes",
        ],
        "resource_scope": "Host bounded metadata files only; no OCI CPU/RAM enforcement claimed",
    }
    save(
        root,
        "prepared-ledger.json",
        {"status": "PREPARED", "requests_used": 0, "session_id": scope["session_id"]},
    )
    scope["bound_files"][str(root / "prepared-ledger.json")] = sha(root / "prepared-ledger.json")
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "approvals": [
            IntegrationApproval(
                action=a,
                subject_sha256=content_hash(scope),
                approved_by="USER_APPROVAL_REQUIRED",
                expires_at=scope["expires_at"],
                status="REQUESTED",
            ).model_dump(mode="json")
            for a in sorted(ACTIONS)
        ],
    }
    save(root, "execution-approval-request.json", review)
    return {
        "review": str(root / "execution-approval-request.json"),
        "sha256": sha(root / "execution-approval-request.json"),
        "status": review["status"],
    }


def validate(review_path, expected_sha, grants):
    raw, _ = read_regular(review_path.parent, review_path.name, 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("VISION_METADATA_REVIEW_SHA")
    review = json.loads(raw)
    scope = review["scope"]
    if scope["operation"] == "DRONE_X86_EXACT_ROOT_METADATA_ONLY_V1":
        from scripts.drone_runtime_metadata import validate as validate_drone

        return validate_drone(review, review_path, expected_sha, grants)
    if scope["operation"] == "ARM64_41_PINNED_SYSTEM_DEBS_STATIC_V1":
        from scripts.arm64_system_debs import validate as validate_debs

        return validate_debs(review, review_path, expected_sha, grants)
    if scope["operation"] == "DEBIAN_TRIXIE_ARM64_SIGNED_METADATA_ONLY_V1":
        from scripts.arm64_system_metadata import validate as validate_debian

        return validate_debian(review, review_path, expected_sha, grants)
    arm64 = scope["operation"] == "ARM64_EXACT_PYPI_METADATA_ONLY"
    if arm64 and Path(scope["execution_root"]) != review_path.absolute().parent / "execution":
        raise ValueError("ARM64_METADATA_OUTPUT_SCOPE")
    if (
        scope["operation"]
        not in {"VISION_EXACT_PYPI_ROOT_METADATA_ONLY", "ARM64_EXACT_PYPI_METADATA_ONLY"}
        or scope["mode"] != "DEV_TEST"
    ):
        raise ValueError("VISION_METADATA_SCOPE")
    if content_hash(scope) != review["scope_sha256"] or datetime.now(UTC) >= datetime.fromisoformat(
        scope["expires_at"]
    ):
        raise ValueError("VISION_METADATA_SCOPE_OR_EXPIRY")
    roots = ARM64_ROOTS if arm64 else ROOTS
    expected = [
        {"name": n, "version": v, "url": f"https://pypi.org/pypi/{n}/{v}/json"} for n, v in roots
    ]
    if (
        scope["requests"] != expected
        or scope["commands"] != [curl_arguments(r["url"]) for r in expected]
        or scope["maximum_requests"] != len(roots)
        or scope["maximum_seconds"] != (600 if arm64 else 300)
        or scope["body_limit_bytes"] != 4 * 1024**2
    ):
        raise ValueError("VISION_METADATA_REQUEST_CONTRACT")
    if scope["implementation_sha256"] != implementation_hash() or scope["curl_sha256"] != sha(
        "/usr/bin/curl"
    ):
        raise ValueError("VISION_METADATA_IMPLEMENTATION_TOOL_CHANGED")
    for name, digest in scope["bound_files"].items():
        path = Path(name)
        no_symlink_ancestors(path)
        if path.stat().st_nlink != 1 or sha(path) != digest:
            raise ValueError("VISION_METADATA_BOUND_INPUT_CHANGED")
    approvals = [IntegrationApproval.model_validate(g) for g in grants]
    if len(approvals) != 4 or {g.action.value for g in approvals} != ACTIONS:
        raise ValueError("VISION_METADATA_APPROVAL_COVERAGE")
    for grant in approvals:
        if grant.review_sha256 != expected_sha or grant.expires_at > datetime.fromisoformat(
            scope["expires_at"]
        ):
            raise ValueError("VISION_METADATA_APPROVAL_BINDING")
        grant.require(grant.action, review["scope_sha256"])
    return review


def fetch(url, target, timeout):
    with target.open("xb") as output:
        argv = curl_arguments(url) + [
            "--output",
            f"/proc/self/fd/{output.fileno()}",
            "--write-out",
            "%{http_code}\n%{url_effective}\n%{size_download}\n%{remote_ip}\n",
        ]
        result = subprocess.run(
            argv,
            cwd=target.parent,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            pass_fds=(output.fileno(),),
            timeout=timeout,
            check=False,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        )
        output.flush()
        os.fsync(output.fileno())
    fields = result.stdout.decode(errors="replace").splitlines()
    return {
        "command": argv,
        "exit_code": result.returncode,
        "stdout": result.stdout.decode(errors="replace"),
        "stderr": result.stderr.decode(errors="replace")[:16384],
        "http_status": fields[0] if len(fields) == 4 else None,
        "effective_url": fields[1] if len(fields) == 4 else None,
        "TLS_verification": "DEFAULT_ENABLED_NO_INSECURE_OR_REDIRECT",
    }


def restore(root):
    receipt = json.loads((root / "receipt.json").read_bytes())
    ledger = json.loads((root / "ledger.json").read_bytes())
    claim = json.loads((root / "claim.json").read_bytes())
    if receipt["ledger_sha256"] != sha(root / "ledger.json") or receipt["audit_sha256"] != sha(
        root / "audit.sqlite3"
    ):
        raise ValueError("VISION_METADATA_RECEIPT_CHANGED")
    if receipt["pending_queue"] != 0 or not receipt["checkpoint"]["verified"]:
        raise ValueError("VISION_METADATA_DURABILITY_INCOMPLETE")
    if len(list(root.glob("reservation-*.json"))) != ledger["requests_used"]:
        raise ValueError("VISION_METADATA_REQUEST_COUNT_CHANGED")
    maximum = (
        9
        if claim.get("operation")
        in {
            "ARM64_EXACT_PYPI_METADATA_ONLY",
            "DRONE_X86_EXACT_ROOT_METADATA_ONLY_V1",
            "ARM64_NINE_PINNED_WHEELS_ACQUISITION_AND_STATIC_AUDIT",
        }
        else 2
    )
    if claim.get("operation") == "VISION_MATPLOTLIB_ONLY_ACQUISITION_AND_STATIC_AUDIT":
        maximum = 1
    if claim.get("operation") == "ARM64_FOUR_REMAINING_WHEELS_WITH_PINNED_FIVE_REUSE_V1":
        maximum = 4
    if claim.get("operation") == "ARM64_THREE_REMAINING_WITH_EXACT_OPENCV_STATIC_ORIGIN_V1":
        maximum = 3
    if claim.get("operation") == "ARM64_TWO_REMAINING_WITH_PINNED_PANDAS_PROJECTION_V1":
        maximum = 2
    if claim.get("operation") == "ARM64_FINAL_CORE_WITH_EXACT_PILLOW_STATIC_ORIGIN_V1":
        maximum = 1
    if claim.get("operation") == "ARM64_41_PINNED_SYSTEM_DEBS_STATIC_V1":
        maximum = 41
    if claim.get("operation") == "REAL_DRONE_37_WHEELS_ACQUISITION_STATIC_ONLY_V1":
        maximum = 37
    if (
        claim.get("operation")
        == "REAL_DRONE_34_REMAINING_WITH_LOCAL_PACKAGING_EXACT_CERTIFI_STATIC_V1"
    ):
        maximum = 34
    if claim.get("operation") == "REAL_DRONE_26_PINNED_WHEELS_QUARANTINE_DIAGNOSTICS_V1":
        maximum = 26
    if claim.get("operation") == "REAL_DRONE_15_REMAINING_METADATA_DIAGNOSTICS_V1":
        maximum = 15
    legacy_budget = claim.get("operation") is None and ledger["maximum_requests"] in {1, 2}
    if (
        (not legacy_budget and ledger["maximum_requests"] != maximum)
        or not 0 <= ledger["requests_used"] <= maximum
        or any(
            receipt[k] != ledger[k] or ledger[k] != claim[k]
            for k in ("session_id", "run_id", "review_sha256")
        )
    ):
        raise ValueError("VISION_METADATA_IDENTITY_CHANGED")
    for name, digest in receipt["evidence_sha256"].items():
        raw, _ = read_regular(
            root,
            name,
            (
                256
                if claim.get("operation")
                in {
                    "DEBIAN_TRIXIE_ARM64_SIGNED_METADATA_ONLY_V1",
                    "ARM64_41_PINNED_SYSTEM_DEBS_STATIC_V1",
                }
                else 8
            )
            * 1024**2,
            reject_hardlinks=True,
        )
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("VISION_METADATA_EVIDENCE_CHANGED")
    return {
        "verified": True,
        "read_only": True,
        "audit": verify_attempt_audit(root / "audit.sqlite3", receipt["audit_events"]),
        "requests_used": ledger["requests_used"],
    }


def execute(review_path, expected_sha, grants, *, transport=fetch):
    review = validate(review_path, expected_sha, grants)
    scope = review["scope"]
    root = Path(scope["execution_root"])
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700)
    start = time.monotonic()
    deadline = start + scope["maximum_seconds"]
    identity = {
        "session_id": scope["session_id"],
        "run_id": scope["run_id"],
        "review_sha256": expected_sha,
        "operation": scope["operation"],
    }
    save(root, "claim.json", identity)
    save(root, "grants.json", grants)
    sink = PersistentAttemptAudit(
        root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy()
    )
    count = used = 0
    failure = None
    secondary = []
    candidates = []

    def event(kind, payload):
        nonlocal count
        begin = time.monotonic()
        result = sink(
            [
                {
                    **identity,
                    "kind": kind,
                    "audit_class": "CRITICAL",
                    "audit_event_id": f"{scope['run_id']}:{count}:{kind}",
                    "review_sha256": expected_sha,
                    "payload": payload,
                }
            ]
        )
        count += result["committed"]
        if result["committed"] != 1 or time.monotonic() - begin >= 5:
            raise ValueError("VISION_METADATA_CRITICAL_AUDIT")

    checkpoint = None
    system_debs = scope["operation"] == "ARM64_41_PINNED_SYSTEM_DEBS_STATIC_V1"
    debian = scope["operation"] == "DEBIAN_TRIXIE_ARM64_SIGNED_METADATA_ONLY_V1" or system_debs
    adapter = None
    try:
        if debian:
            if system_debs:
                from scripts import arm64_system_debs as adapter
            else:
                from scripts import arm64_system_metadata as adapter

            adapter_transport = adapter.Transport(scope, root)
        event("SESSION_OPEN", {"scope_sha256": review["scope_sha256"]})
        for i, request in enumerate(scope["requests"]):
            validate(review_path, expected_sha, grants)
            if time.monotonic() >= deadline:
                raise TimeoutError("VISION_METADATA_SESSION_DEADLINE")
            if debian:
                request = adapter.request_for(scope, root, i)
            used += 1
            save(
                root,
                f"reservation-{i}.json",
                {"request": request, "requests_used": used, "retry": False},
            )
            event("CONNECT_NETWORK", request)
            partial = root / f"metadata-{i}.partial"
            begin = time.monotonic()
            try:
                result = (
                    adapter_transport.fetch(request, partial, min(65, deadline - begin))
                    if debian and transport is fetch
                    else transport(
                        request["url"], partial, min(65 if debian else 50, deadline - begin)
                    )
                )
            except Exception as exc:
                save(
                    root,
                    f"transport-{i}.json",
                    {
                        "command": ["HTTPS_GET", request["url"]]
                        if debian
                        else curl_arguments(request["url"]),
                        "exit_code": None,
                        "stdout": None,
                        "stderr": None,
                        "elapsed_seconds": time.monotonic() - begin,
                        "exception": {"type": type(exc).__name__, "reason": str(exc)},
                    },
                )
                raise
            result["elapsed_seconds"] = time.monotonic() - begin
            save(root, f"transport-{i}.json", result)
            if time.monotonic() >= deadline or datetime.now(UTC) >= datetime.fromisoformat(
                scope["expires_at"]
            ):
                raise TimeoutError("VISION_METADATA_SESSION_DEADLINE")
            if (
                result["exit_code"] != 0
                or result["http_status"] != "200"
                or result["effective_url"] != request["url"]
            ):
                raise ValueError("VISION_METADATA_HTTPS_FAILURE")
            if debian:
                candidate = (
                    adapter.process(scope, root, i, check=adapter_transport.check)
                    if system_debs
                    else adapter.process(scope, root, i)
                )
            else:
                raw, _ = read_regular(root, partial.name, 4 * 1024**2, reject_hardlinks=True)
                select = (
                    metadata_candidates
                    if scope["operation"] == "ARM64_EXACT_PYPI_METADATA_ONLY"
                    else select_vision_pypi_wheel
                )
                if scope["operation"] == "DRONE_X86_EXACT_ROOT_METADATA_ONLY_V1":
                    from scripts.drone_runtime_metadata import select as select_drone

                    select = select_drone
                candidate = select(raw, request["name"], request["version"])
                partial.rename(root / f"metadata-{i}.json")
            if debian and (
                time.monotonic() >= deadline
                or datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"])
            ):
                raise TimeoutError("VISION_METADATA_SESSION_DEADLINE")
            candidates.append(candidate)
            save(root, f"candidate-{i}.json", candidate)
            event(
                "INVOKE_TOOL",
                {"artifact_sha256": candidate["metadata_sha256"], "static_only": True}
                if system_debs
                else {"metadata_sha256": candidate["metadata_sha256"], "Wheel_downloaded": False},
            )
        if system_debs:
            adapter.finalize(scope, root, candidates, check=adapter_transport.check)
    except Exception as exc:
        failure = {"type": type(exc).__name__, "reason": str(exc)}
    finally:
        try:
            event("TERMINATE_AGENT", {"subprocesses_reaped": True, "first_failure": failure})
        except Exception as exc:
            secondary.append({"stage": "TERMINATE_AUDIT", "reason": str(exc)})
        try:
            checkpoint = sink.finish_storage()
            verify_attempt_audit(root / "audit.sqlite3", count)
            if not checkpoint["verified"]:
                raise ValueError("VISION_METADATA_CHECKPOINT_FAILED")
        except Exception as exc:
            secondary.append({"stage": "AUDIT_FINALIZER", "reason": str(exc)})
        try:
            unchanged = all(sha(Path(n)) == digest for n, digest in scope["bound_files"].items())
        except OSError:
            unchanged = False
        if not unchanged:
            secondary.append({"stage": "PRESERVATION", "reason": "BOUND_INPUT_CHANGED"})
        evidence = {
            p.name: sha(p)
            for p in root.iterdir()
            if p.is_file() and (p.suffix == ".json" or (debian and p.suffix == ".partial"))
        }
        save(
            root,
            "ledger.json",
            {
                **identity,
                "requests_used": used,
                "maximum_requests": scope["maximum_requests"],
                "status": "HALTED" if failure or secondary else "PENDING_INDEPENDENT_RESTORE",
                "first_failure": failure,
                "secondary_errors": secondary,
                "retries": 0,
            },
        )
        save(
            root,
            "receipt.json",
            {
                **identity,
                "ledger_sha256": sha(root / "ledger.json"),
                "audit_sha256": sha(root / "audit.sqlite3"),
                "audit_events": count,
                "pending_queue": 0,
                "checkpoint": checkpoint,
                "evidence_sha256": evidence,
                "scope": "SYSTEM_DEBS_STATIC_NO_INSTALL_OR_RUNTIME"
                if system_debs
                else "METADATA_ONLY_NO_WHEEL_OR_EXECUTION",
            },
        )
    restored = None
    try:
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                "import json,sys;from pathlib import Path;from scripts.vision_dependency_metadata import restore;print(json.dumps(restore(Path(sys.argv[1]))))",
                str(root),
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
        restored = {**json.loads(child.stdout), "independent_process": True}
        save(root, "separate-process-restore.json", restored)
    except Exception as exc:
        secondary.append({"stage": "RESTORE", "reason": str(exc)})
    result = {
        "status": "HALTED"
        if failure or secondary
        else "COMPLETED_SYSTEM_DEBS_STATIC_ONLY"
        if system_debs
        else "COMPLETED_METADATA_ONLY",
        "requests_used": used,
        "first_failure": failure,
        "secondary_errors": secondary,
        "candidates": candidates,
        "restore": restored,
        "dependency_lock_verified": False,
        "Agent_runs": 0,
    }
    save(root, "final-report.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "execute"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--review-sha256")
    parser.add_argument("--approvals", type=Path)
    parser.add_argument(
        "--arm64", action="store_true", help="Prepare the exact nine ARM64 metadata documents only"
    )
    args = parser.parse_args()
    if args.mode == "prepare":
        print(json.dumps(prepare(args.path, arm64=args.arm64)))
    else:
        if not args.review_sha256 or not args.approvals:
            parser.error("execute requires exact review SHA and explicit approvals file")
        provided = json.loads(args.approvals.read_bytes())
        if provided["review_sha256"] != args.review_sha256:
            raise ValueError("VISION_METADATA_GRANT_FILE_BINDING")
        print(json.dumps(execute(args.path.absolute(), args.review_sha256, provided["grants"])))
