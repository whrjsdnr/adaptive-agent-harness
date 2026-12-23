"""Prepare or consume exact R10 acquisition approval; never execute acquired code."""

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from scripts.prepare_arm64_foundation import historical_base_candidates
from scripts.prepare_arm64_runtime import load_json
from scripts.prepare_arm64_runtime_closure import cached_qemu_metadata
from scripts.vision_dependency_metadata import ACTIONS, save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_readiness import cached_base_candidate
from adaptive_agent_harness.porting.foundation_artifacts import (
    inspect_base,
    inspect_qemu_deb,
    verify_manifest,
    verify_oci_documents,
)
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.managed import implementation_hash

OPERATION = "ARM64_BASE_AND_HOST_QEMU_ACQUISITION_STATIC_ONLY_V1"
TOKEN = (
    "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull"
)
CDN = {"production.cloudflare.docker.com", "production.cloudfront.docker.com"}
R9 = Path("artifacts/phase17-r9-arm64-foundation-20261029/prepared-final")
R9_SHA = "a4d67dcfee83cf8e2f80cc5ac59ae5805b8ee1f6f779640ae04314b155b60e2e"


def system_ca_file(fallback: Path = Path("/etc/ssl/certs/ca-certificates.crt")) -> Path:
    """Pin the OS trust bundle when a standalone Python has no default CA file."""
    advertised = ssl.get_default_verify_paths().cafile
    path = Path(advertised).resolve(strict=True) if advertised else fallback.resolve(strict=True)
    if not path.is_file():
        raise ValueError("FOUNDATION_SYSTEM_CA_BUNDLE_REQUIRED")
    # Validate the trust bundle now; never defer a malformed/empty CA to live.
    context = ssl.create_default_context(cafile=str(path))
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise ValueError("FOUNDATION_TLS_VERIFICATION_REQUIRED")
    return path


def requests(candidate: dict, qemu: dict) -> list[dict]:
    rows = [
        {
            "name": "manifest",
            "url": candidate["manifest_url"],
            "sha256": candidate["manifest"]["digest"][7:],
            "size_bytes": candidate["manifest"]["size_bytes"],
            "redirect": False,
        }
    ]
    for index, blob in enumerate(candidate["blobs"]):
        rows.append(
            {
                "name": "config" if index == 0 else f"layer-{index - 1}",
                "url": blob["url"],
                "sha256": blob["digest"][7:],
                "size_bytes": blob["size_bytes"],
                "redirect": True,
            }
        )
    rows.append(
        {
            "name": "qemu.deb",
            "url": qemu["url"],
            "sha256": qemu["sha256"],
            "size_bytes": qemu["size_bytes"],
            "redirect": False,
        }
    )
    return rows


def execution_command(review: Path) -> list[str]:
    return [
        str(Path(sys.executable)),
        "-B",
        str(Path(__file__).absolute()),
        "execute",
        str(review.absolute()),
        "--review-sha256",
        "EXACT_APPROVED_REVIEW_SHA256",
        "--grants",
        "OPERATOR_APPROVAL_GRANTS_JSON",
    ]


def prepare(root: Path) -> dict:
    root = root.absolute()
    no_symlink_ancestors(root)
    if root.exists() or not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("FOUNDATION_NEW_REVIEW_ROOT_REQUIRED")
    prior = load_json(R9 / "review-pending/execution-approval-request.json", R9_SHA)
    rows, provenance = historical_base_candidates()
    chosen = cached_base_candidate(
        next(r for r in rows if r["repository"] == "docker.io/library/python")
    )
    qemu = next(r for r in cached_qemu_metadata() if r["version"] == "1:8.2.2+ds-0ubuntu1.18")
    if not qemu["official_cached_metadata_verified"]:
        raise ValueError("FOUNDATION_QEMU_METADATA_SIGNATURE")
    ca = system_ca_file()
    files = [
        Path(__file__),
        Path("src/adaptive_agent_harness/porting/foundation_artifacts.py"),
        Path("src/adaptive_agent_harness/porting/arm64_readiness.py"),
        Path("src/adaptive_agent_harness/porting/runtime_build_session.py"),
        Path("scripts/vision_dependency_metadata.py"),
        Path("scripts/prepare_arm64_runtime.py"),
        Path("AGENTS.md"),
        Path("docs/PHASE17_R10_FOUNDATION_ACQUISITION.md"),
        Path("tests/unit/test_foundation_acquisition.py"),
        Path(qemu["index_path"]),
        Path(qemu["release_path"]),
        Path("/usr/bin/gpgv"),
        Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg"),
        Path(sys.executable).resolve(),
        ca,
    ]
    for path in (
        R9 / "execution-foundation.pending.json",
        R9 / "pydantic-content-review.pending.json",
        R9 / "review-pending/execution-approval-request.json",
    ):
        files.append(path)
    items = requests(chosen, qemu)
    scope = {
        "operation": OPERATION,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
        "execution_root": str(root / "execution"),
        "maximum_seconds": 600,
        "cleanup_reserve_seconds": 45,
        "maximum_requests": 13,
        "primary_requests": 8,
        "maximum_redirect_requests": 5,
        "concurrent_requests": 1,
        "automatic_retry": False,
        "artifact_bytes": sum(row["size_bytes"] for row in items),
        "maximum_response_body_bytes": sum(row["size_bytes"] for row in items) + 65536 + 13,
        "token_url": TOKEN,
        "token_body_limit": 65536,
        "redirect_hosts": sorted(CDN),
        "redirect_scope": "One redirect per config/layer; exact digest path suffix; no Authorization forwarding",
        "items": items,
        "base": chosen,
        "qemu": qemu,
        "request_timeout_seconds": 60,
        "read_timeout_seconds": 5,
        "ca_file": str(ca),
        "minimum_free_bytes": 2 * 1024**3,
        "protection": {
            "minimum_available_bytes": 1024**3,
            "maximum_memory_full_avg10": 10.0,
            "maximum_swap_growth_bytes": 256 * 1024**2,
            "oom_increase": "HALT",
            "sample_scope": "BEFORE_REQUEST_AND_BETWEEN_READS_NO_BACKGROUND_RUNTIME_WATCHDOG_CLAIM",
        },
        "static_limits": {
            "expanded_base_bytes": 1024**3,
            "expanded_deb_bytes": 768 * 1024**2,
            "entries": 100000,
            "file_bytes": 256 * 1024**2,
        },
        "implementation_sha256": implementation_hash(),
        "bound_files": {**provenance, **{str(p.absolute()): sha(p) for p in files}},
        "runtime_lock_sha256": prior["bound_files"][
            str(
                Path(
                    "artifacts/phase17-r8-arm64-runtime-20261029/closure-final-r2/arm64-dependency-lock.pending.json"
                )
            )
        ],
        "exclusions": [
            "Docker",
            "QEMU execution",
            "package installation",
            "image assembly",
            "global binfmt changes",
            "ARM64 Mount/Import",
            "Pydantic content exception",
            "Agent execution",
            "Wheel re-download",
        ],
        "resource_scope": "HOST_BOUNDED_STREAMING_FILES_ONLY_NO_CONTAINER_CPU_RAM_PID_LIMIT_CLAIM",
    }
    scope["command"] = execution_command(root / "execution-approval-request.json")
    scope["command_sha256"] = content_hash(scope["command"])
    root.mkdir(parents=True, mode=0o700)
    save(
        root,
        "base-candidates-comparison.json",
        {
            "candidates": [cached_base_candidate(row) for row in rows],
            "selection": chosen["immutable_reference"],
            "reason": "SMALLEST_PINNED_CPYTHON_3_12_STANDALONE_BASE_ROS2_RUNTIME_NOT_IN_SCOPE",
            "base_contents_python_loader_glibc_libstdcxx_entrypoint": "UNKNOWN_UNTIL_ACQUIRED_CONFIG_AND_ROOTFS_STATIC_INSPECTION",
        },
    )
    save(
        root,
        "host-preparation.json",
        {
            "free_bytes": shutil.disk_usage(root).free,
            "minimum_free_bytes": scope["minimum_free_bytes"],
            "host_sample": LinuxBuildHostSampler((root,), observe_oom=True)
            .sample()
            .model_dump(mode="json"),
            "execution_created": False,
        },
    )
    for name in ("base-candidates-comparison.json", "host-preparation.json"):
        scope["bound_files"][str(root / name)] = sha(root / name)
    save(
        root,
        "prepared-ledger.json",
        {"status": "PREPARED", "session_id": scope["session_id"], "requests_used": 0},
    )
    scope["bound_files"][str(root / "prepared-ledger.json")] = sha(root / "prepared-ledger.json")
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "approvals": [
            IntegrationApproval(
                action=action,
                subject_sha256=content_hash(scope),
                approved_by="USER_APPROVAL_REQUIRED",
                expires_at=scope["expires_at"],
                status="REQUESTED",
            ).model_dump(mode="json")
            for action in sorted(ACTIONS)
        ],
    }
    save(root, "execution-approval-request.json", review)
    return {
        "path": str(root / "execution-approval-request.json"),
        "sha256": sha(root / "execution-approval-request.json"),
        "status": review["status"],
    }


def validate(path: Path, digest: str, grants: list[dict]) -> dict:
    review = load_json(path, digest)
    scope = review["scope"]
    if (
        scope["operation"] != OPERATION
        or scope["mode"] != "DEV_TEST"
        or scope["execution_root"] != str(path.absolute().parent / "execution")
    ):
        raise ValueError("FOUNDATION_SCOPE_OR_OUTPUT")
    if content_hash(scope) != review["scope_sha256"] or datetime.now(UTC) >= datetime.fromisoformat(
        scope["expires_at"]
    ):
        raise ValueError("FOUNDATION_SCOPE_OR_EXPIRED")
    if scope["implementation_sha256"] != implementation_hash():
        raise ValueError("FOUNDATION_IMPLEMENTATION_CHANGED")
    if (
        scope["maximum_requests"] != 13
        or scope["maximum_seconds"] != 600
        or scope["token_url"] != TOKEN
        or scope["token_body_limit"] != 65536
        or scope["redirect_hosts"] != sorted(CDN)
        or scope["items"] != requests(scope["base"], scope["qemu"])
        or scope["base"]["manifest"]["digest"]
        != "sha256:16bf2b5c59a08523519d3c8589deca849285dee1d62a3653e124c3dba340f15e"
        or scope["qemu"]["sha256"]
        != "5bb397f66063efa349f6fd5cb3b68cd96f29edd0994e4ba5115cf0859a716bf0"
        or scope["artifact_bytes"] != sum(row["size_bytes"] for row in scope["items"])
        or scope["command"] != execution_command(path)
        or scope["command_sha256"] != content_hash(scope["command"])
    ):
        raise ValueError("FOUNDATION_FIXED_ACQUISITION_CONTRACT")
    for name, expected in scope["bound_files"].items():
        target = Path(name)
        no_symlink_ancestors(target)
        if target.stat().st_nlink != 1 or sha(target) != expected:
            raise ValueError("FOUNDATION_BOUND_INPUT_CHANGED")
    approved = [IntegrationApproval.model_validate(g) for g in grants]
    if len(approved) != len(ACTIONS) or {g.action.value for g in approved} != ACTIONS:
        raise ValueError("FOUNDATION_APPROVAL_COVERAGE")
    for grant in approved:
        if grant.review_sha256 != digest or grant.expires_at > datetime.fromisoformat(
            scope["expires_at"]
        ):
            raise ValueError("FOUNDATION_APPROVAL_BINDING")
        grant.require(grant.action, review["scope_sha256"])
    return review


def redirect_allowed(url: str, digest: str, allowed: list[str]) -> bool:
    value = urlsplit(url)
    return bool(
        value.scheme == "https"
        and value.hostname in set(allowed) & CDN
        and value.port in {None, 443}
        and not value.username
        and not value.password
        and not value.fragment
        and value.path.startswith("/registry-v2/docker/registry/v2/blobs/sha256/")
        and value.path.endswith("/" + digest + "/data")
        and not any(c in url for c in "\r\n\\")
    )


def https(
    url: str, headers: dict, limit: int, timeout: float, target: Path | None, check, ca_file: str
) -> tuple[int, dict, bytes]:
    """One HTTPS request, default certificate/hostname verification, no proxy or redirects."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.port not in {None, 443}
        or any(c in url for c in "\r\n\\")
    ):
        raise ValueError("FOUNDATION_HTTPS_URL")
    start = time.monotonic()
    connection = http.client.HTTPSConnection(
        parsed.hostname, timeout=min(5, timeout), context=ssl.create_default_context(cafile=ca_file)
    )
    try:
        connection.request(
            "GET", parsed.path + ("?" + parsed.query if parsed.query else ""), headers=headers
        )
        response = connection.getresponse()
        meta = {k.lower(): v for k, v in response.getheaders()}
        if sum(len(k) + len(v) for k, v in meta.items()) > 65536:
            raise ValueError("FOUNDATION_RESPONSE_HEADERS_LIMIT")
        if response.status != 200:
            return response.status, meta, b""
        if "content-encoding" in meta and meta["content-encoding"] != "identity":
            raise ValueError("FOUNDATION_RESPONSE_ENCODING")
        if "content-length" in meta and int(meta["content-length"]) > limit:
            raise ValueError("FOUNDATION_RESPONSE_SIZE")
        output = target.open("xb") if target else None
        body, used = bytearray(), 0
        try:
            while True:
                check()
                if time.monotonic() - start > timeout:
                    raise TimeoutError("FOUNDATION_HTTPS_DEADLINE")
                raw = response.read(min(65536, limit - used + 1))
                if not raw:
                    break
                used += len(raw)
                if used > limit:
                    raise ValueError("FOUNDATION_RESPONSE_SIZE")
                if output:
                    output.write(raw)
                else:
                    body.extend(raw)
            if output:
                output.flush()
                os.fsync(output.fileno())
        finally:
            if output:
                output.close()
        return response.status, meta, bytes(body)
    finally:
        connection.close()


def restore(root: Path) -> dict:
    receipt = load_json(root / "receipt.json")
    if (
        sha(root / "ledger.json") != receipt["ledger_sha256"]
        or sha(root / "audit.sqlite3") != receipt["audit_sha256"]
    ):
        raise ValueError("FOUNDATION_RESTORE_STATE_SHA")
    ledger = load_json(root / "ledger.json")
    if not 0 <= ledger["requests_used"] <= 13:
        raise ValueError("FOUNDATION_RESTORE_BUDGET")
    for name, digest in receipt["evidence_sha256"].items():
        if Path(name).name != name or sha(root / name) != digest:
            raise ValueError("FOUNDATION_RESTORE_ARTIFACT_SHA")
    return {
        "verified": True,
        "read_only": True,
        "audit": verify_attempt_audit(root / "audit.sqlite3", receipt["audit_events"]),
        "status": ledger["status"],
        "requests_used": ledger["requests_used"],
    }


def execute(path: Path, digest: str, grants: list[dict], *, transport=https) -> dict:
    review = validate(path, digest, grants)
    scope, used, events = review["scope"], 0, 0
    root = Path(scope["execution_root"])
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700)  # exclusive session claim, never resume/reset
    save(root, "claim.json", {"session_id": scope["session_id"], "review_sha256": digest})
    save(root, "grants.json", grants)
    sink = PersistentAttemptAudit(
        root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy()
    )
    deadline = time.monotonic() + scope["maximum_seconds"] - scope.get("cleanup_reserve_seconds", 0)
    sampler = LinuxBuildHostSampler((root,), observe_oom=True)
    baseline = None
    samples, failure, secondary, checkpoint = [], None, [], None

    def event(kind, payload):
        nonlocal events
        result = sink(
            [
                {
                    "kind": kind,
                    "session_id": scope["session_id"],
                    "audit_class": "CRITICAL",
                    "audit_event_id": f"{scope['run_id']}:{events}",
                    "payload": payload,
                }
            ]
        )
        if result["committed"] != 1:
            raise ValueError("FOUNDATION_AUDIT_COMMIT")
        events += 1

    def check():
        nonlocal baseline
        if time.monotonic() >= deadline or datetime.now(UTC) >= datetime.fromisoformat(
            scope["expires_at"]
        ):
            raise TimeoutError("FOUNDATION_SESSION_DEADLINE")
        sample = sampler.sample()
        if baseline is None:
            baseline = sample
        if len(samples) >= 256:
            samples.pop(0)
        samples.append(sample.model_dump(mode="json"))
        if (
            sample.available_bytes < scope["protection"]["minimum_available_bytes"]
            or sample.memory_full_avg10 > 10
            or sample.swap_used_bytes - baseline.swap_used_bytes > 256 * 1024**2
            or sample.oom_kill_count is None
            or baseline.oom_kill_count is None
            or sample.oom_kill_count > baseline.oom_kill_count
            or shutil.disk_usage(root).free < scope["minimum_free_bytes"]
        ):
            raise ValueError("FOUNDATION_RESOURCE_PROTECTION")

    def request(url, headers, limit, target=None):
        nonlocal used
        validate(path, digest, grants)
        check()
        if used >= scope["maximum_requests"]:
            raise ValueError("FOUNDATION_REQUEST_BUDGET")
        used += 1
        save(
            root,
            f"reservation-{used}.json",
            {
                "request_number": used,
                "url_without_query": url.split("?", 1)[0],
                "url_sha256": hashlib.sha256(url.encode()).hexdigest(),
            },
        )
        event(
            "CONNECT_NETWORK",
            {"request_number": used, "host": urlsplit(url).hostname, "limit": limit},
        )
        return transport(
            url,
            headers,
            limit,
            min(scope["request_timeout_seconds"], deadline - time.monotonic()),
            target,
            check,
            scope["ca_file"],
        )

    try:
        event("SESSION_OPEN", {"review_sha256": digest})
        status, _, token_body = request(scope["token_url"], {}, scope["token_body_limit"])
        if status != 200:
            raise ValueError("FOUNDATION_TOKEN_HTTP")
        token = json.loads(token_body).get("token")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,32768}", token):
            raise ValueError("FOUNDATION_TOKEN_FORMAT")
        for item in scope["items"]:
            headers = {
                "Accept": "application/vnd.oci.image.manifest.v1+json",
                "Accept-Encoding": "identity",
            }
            if urlsplit(item["url"]).hostname == "registry-1.docker.io":
                headers["Authorization"] = "Bearer " + token
            target = root / (item["name"] + ".partial")
            status, meta, _ = request(item["url"], headers, item["size_bytes"], target)
            if status in {301, 302, 303, 307, 308}:
                location = meta.get("location", "")
                if not item["redirect"] or not redirect_allowed(
                    location, item["sha256"], scope["redirect_hosts"]
                ):
                    raise ValueError("FOUNDATION_UNAPPROVED_REDIRECT")
                status, meta, _ = request(location, {}, item["size_bytes"], target)
            if (
                status != 200
                or not target.is_file()
                or target.stat().st_size != item["size_bytes"]
                or sha(target) != item["sha256"]
            ):
                raise ValueError("FOUNDATION_HTTP_OR_ARTIFACT_SHA_SIZE")
            if (
                meta.get("docker-content-digest", "sha256:" + item["sha256"])
                != "sha256:" + item["sha256"]
            ):
                raise ValueError("FOUNDATION_REGISTRY_DIGEST_HEADER")
            target.rename(root / item["name"])
            (root / item["name"]).chmod(0o444)
            event(
                "ARTIFACT_VERIFIED",
                {"name": item["name"], "sha256": item["sha256"], "bytes": item["size_bytes"]},
            )
            if item["name"] == "manifest":
                verify_manifest((root / "manifest").read_bytes(), scope["base"])
            elif item["name"] == "config":
                verify_oci_documents(
                    (root / "manifest").read_bytes(), (root / "config").read_bytes(), scope["base"]
                )
        base = inspect_base(root, scope["base"], check)
        save(root, "base-static-report.json", base)
        event("BASE_STATIC_VERIFIED", {"rootfs_entries": len(base["entries"])})
        save(
            root,
            "qemu-static-report.json",
            inspect_qemu_deb(root / "qemu.deb", scope["qemu"], check),
        )
        event("QEMU_STATIC_VERIFIED", {"executed": False})
    except Exception as exc:
        failure = {"type": type(exc).__name__, "reason": str(exc)[:500]}
    finally:
        try:
            event(
                "TERMINATE_AGENT",
                {"failure": failure, "payload_executed": False, "owned_connections_closed": True},
            )
        except Exception as exc:
            secondary.append({"stage": "AUDIT_TERMINATE", "reason": str(exc)})
        try:
            checkpoint = sink.finish_storage()
            verify_attempt_audit(root / "audit.sqlite3", events)
            if not checkpoint["verified"]:
                raise ValueError("FOUNDATION_AUDIT_FINALIZE")
        except Exception as exc:
            secondary.append({"stage": "AUDIT_FINALIZER", "reason": str(exc)})
        try:
            validate(path, digest, grants)
        except Exception as exc:
            secondary.append({"stage": "FINAL_CONTRACT", "reason": str(exc)})
        save(
            root,
            "resource-samples.json",
            {
                "baseline": baseline.model_dump(mode="json") if baseline else None,
                "samples": samples,
                "host_shared_not_container_limits": True,
            },
        )
        state = "HALTED" if failure or secondary else "PENDING_INDEPENDENT_RESTORE"
        save(
            root,
            "ledger.json",
            {
                "session_id": scope["session_id"],
                "status": state,
                "requests_used": used,
                "maximum_requests": scope["maximum_requests"],
                "failure": failure,
                "secondary": secondary,
                "retry": False,
            },
        )
        files = {
            p.name: sha(p)
            for p in root.iterdir()
            if p.is_file()
            and p.name
            not in {"ledger.json", "audit.sqlite3", "audit.sqlite3-wal", "audit.sqlite3-shm"}
        }
        save(
            root,
            "receipt.json",
            {
                "ledger_sha256": sha(root / "ledger.json"),
                "audit_sha256": sha(root / "audit.sqlite3"),
                "audit_events": events,
                "checkpoint": checkpoint,
                "queue_pending": 0,
                "partial_artifacts_quarantined_not_reusable": failure is not None,
                "evidence_sha256": files,
            },
        )
    child = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).absolute()), "restore", str(root)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env={**os.environ, "PYTHONPATH": "src:."},
    )
    if child.returncode:
        save(
            root,
            "completion-report.json",
            {
                "status": "HALTED",
                "reason": "FOUNDATION_INDEPENDENT_RESTORE_FAILED",
                "requests_used": used,
            },
        )
        raise ValueError("FOUNDATION_INDEPENDENT_RESTORE_FAILED")
    restored = json.loads(child.stdout)
    save(root, "independent-restore.json", restored)
    if state == "PENDING_INDEPENDENT_RESTORE":
        state = "COMPLETED_STATIC_ACQUISITION_ONLY"
    save(
        root,
        "completion-report.json",
        {
            "status": state,
            "requests_used": used,
            "restored": restored,
            "failure": failure,
            "secondary": secondary,
        },
    )
    return {"status": state, "requests_used": used, "failure": failure, "restored": restored}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["prepare", "execute", "restore"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--review-sha256")
    parser.add_argument("--grants", type=Path)
    args = parser.parse_args()
    if args.operation == "prepare":
        result = prepare(args.path)
    elif args.operation == "restore":
        result = restore(args.path)
    else:
        if not args.review_sha256 or not args.grants:
            parser.error("execute requires exact --review-sha256 and operator --grants")
        result = execute(args.path.absolute(), args.review_sha256, load_json(args.grants))
    print(json.dumps(result, indent=2))
