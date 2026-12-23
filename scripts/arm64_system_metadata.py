"""Debian metadata adapter over the existing metadata session and HTTPS transport.

Preparation is offline. Execution requires external exact-SHA grants. No DEB,
Docker, QEMU, installation, or runtime content approval is issued here.
"""

import argparse
import hashlib
import json
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts import vision_dependency_metadata as session
from scripts.arm64_foundation_acquisition import https, system_ca_file

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.apt_repository import inspect_upstream_release_signature
from adaptive_agent_harness.porting.arm64_system import (
    inspect_arm64_system_index,
    signed_index_descriptor,
)
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.managed import implementation_hash

OPERATION = "DEBIAN_TRIXIE_ARM64_SIGNED_METADATA_ONLY_V1"
RELEASE_URL = "https://deb.debian.org/debian/dists/trixie/InRelease"
KEY_SHA = "506b815cbb32d9b6066b4a2aa524071e071761e7e7f68c3ac74f3061ba852017"
FINGERPRINT = "04B54C3CDCA79751B16BC6B5225629DF75B188BD"
R12 = Path("artifacts/phase17-r12-system-qemu-20261029/prepared-final-r2")
TRUST = Path("artifacts/phase17-r13-overnight-20261029/trust")
LIMITS = {
    "maximum_seconds": 600,
    "maximum_requests": 2,
    "maximum_response_bytes": 33 * 1024**2,
    "request_timeout_seconds": 60,
    "minimum_available_bytes": 3 * 1024**3,
    "minimum_disk_bytes": 1024**3,
    "maximum_swap_growth_bytes": 256 * 1024**2,
    "maximum_memory_full_avg10": 10,
    "concurrency": 1,
    "redirects": 0,
    "retries": 0,
}


def prepare(root: Path) -> dict:
    project = Path.cwd()
    root = root.absolute()
    no_symlink_ancestors(root)
    if not root.is_relative_to(project / "artifacts"):
        raise ValueError("ARM64_METADATA_REVIEW_LOCATION")
    key = (project / TRUST / "base-debian-archive-keyring.pgp").absolute()
    raw, _ = read_regular(key.parent, key.name, 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != KEY_SHA:
        raise ValueError("ARM64_METADATA_KEY_CHANGED")
    ca = system_ca_file()
    sources = [
        Path(__file__).absolute(),
        project / "scripts/vision_dependency_metadata.py",
        project / "scripts/arm64_foundation_acquisition.py",
        project / R12 / "base-metadata-trust.json",
        project / TRUST / "provenance.json",
        project / R12 / "final-evidence-index.json",
        key,
        ca,
        Path("/usr/bin/gpgv"),
        Path(sys.executable).resolve(),
        project / "AGENTS.md",
        project / "docs/PHASE17_R13_ACCEPTANCE.md",
    ]
    # No existing review, output marker, ledger, or session is replaced.
    root.mkdir(mode=0o700, parents=True)
    scope = {
        "operation": OPERATION,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
        "execution_root": str(root / "execution"),
        "requests": [{"stage": "InRelease"}, {"stage": "Packages.xz"}],
        "release_url": RELEASE_URL,
        "index_url_rule": "SIGNED_main/binary-arm64/Packages.xz_SHA256_BY_HASH_SAME_REPOSITORY",
        "keyring": str(key),
        "keyring_sha256": KEY_SHA,
        "fingerprint": FINGERPRINT,
        "ca_file": str(ca),
        "python_executable": str(Path(sys.executable).resolve()),
        **LIMITS,
        "implementation_sha256": implementation_hash(),
        "bound_files": {str(p): session.sha(p) for p in sources},
        "commands": [
            [
                str(project / ".venv/bin/python"),
                "-m",
                "scripts.arm64_system_metadata",
                "execute",
                str(root / "execution-approval-request.json"),
                "--review-sha256",
                "EXACT_REVIEW_SHA",
                "--approvals",
                "EXTERNAL_USER_GRANTS_JSON",
            ]
        ],
        "exclusions": [
            "DEB downloads",
            "installation",
            "Docker",
            "QEMU",
            "Agent",
            "content exceptions",
            "binfmt changes",
        ],
        "freshness": "NO_SIGNED_EXPIRY_REMAINS_UNKNOWN_NO_RUNTIME_AUTHORITY",
        "sampling": "BEFORE_REQUEST_AND_BETWEEN_64KiB_READS_NOT_CONTINUOUS_HOST_MONITORING",
    }
    session.save(
        root,
        "prepared-ledger.json",
        {"status": "PREPARED", "requests_used": 0, "session_id": scope["session_id"]},
    )
    scope["bound_files"][str(root / "prepared-ledger.json")] = session.sha(
        root / "prepared-ledger.json"
    )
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
            for a in sorted(session.ACTIONS)
        ],
    }
    session.save(root, "execution-approval-request.json", review)
    return {
        "review": str(root / "execution-approval-request.json"),
        "sha256": session.sha(root / "execution-approval-request.json"),
        "status": review["status"],
    }


def validate(review: dict, path: Path, digest: str, grants: list[dict]) -> dict:
    scope = review["scope"]
    if (
        review["status"] != "REQUESTED_NOT_AUTHORIZED"
        or scope["operation"] != OPERATION
        or scope["mode"] != "DEV_TEST"
        or scope["release_url"] != RELEASE_URL
        or scope["keyring_sha256"] != KEY_SHA
        or scope["fingerprint"] != FINGERPRINT
        or scope["requests"] != [{"stage": "InRelease"}, {"stage": "Packages.xz"}]
        or any(scope.get(k) != v for k, v in LIMITS.items())
        or Path(scope["execution_root"]) != path.absolute().parent / "execution"
        or scope["python_executable"] != str(Path(sys.executable).resolve())
        or scope["implementation_sha256"] != implementation_hash()
        or content_hash(scope) != review["scope_sha256"]
        or datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"])
    ):
        raise ValueError("ARM64_METADATA_SCOPE_REVISION_OR_EXPIRY")
    for name, expected in scope["bound_files"].items():
        p = Path(name)
        no_symlink_ancestors(p)
        if p.stat().st_nlink != 1 or session.sha(p) != expected:
            raise ValueError("ARM64_METADATA_BOUND_INPUT_CHANGED")
    if (
        scope["bound_files"].get(scope["keyring"]) != KEY_SHA
        or scope["ca_file"] not in scope["bound_files"]
    ):
        raise ValueError("ARM64_METADATA_TRUST_BINDING")
    approvals = [IntegrationApproval.model_validate(g) for g in grants]
    if len(approvals) != 4 or {g.action.value for g in approvals} != session.ACTIONS:
        raise ValueError("ARM64_METADATA_APPROVAL_COVERAGE")
    for grant in approvals:
        if grant.review_sha256 != digest or grant.expires_at > datetime.fromisoformat(
            scope["expires_at"]
        ):
            raise ValueError("ARM64_METADATA_APPROVAL_BINDING")
        grant.require(grant.action, review["scope_sha256"])
    return review


def signature(scope: dict, root: Path) -> dict:
    return inspect_upstream_release_signature(
        root / "metadata-0.partial",
        Path(scope["keyring"]),
        keyring_sha256=KEY_SHA,
        fingerprint=FINGERPRINT,
        platform_scope="DEBIAN_TRIXIE_ARM64",
    )


def request_for(scope: dict, root: Path, index: int) -> dict:
    if index == 0:
        return {"url": RELEASE_URL, "maximum_bytes": 1024**2}
    if index != 1:
        raise ValueError("ARM64_METADATA_REQUEST_BUDGET")
    descriptor = signed_index_descriptor(signature(scope, root))
    return {
        "url": descriptor["url"],
        "maximum_bytes": descriptor["size_bytes"],
        "sha256": descriptor["sha256"],
    }


def process(scope: dict, root: Path, index: int) -> dict:
    if index == 0:
        proof = signature(scope, root)
        descriptor = signed_index_descriptor(proof)
        return {
            "metadata_sha256": proof["inrelease_sha256"],
            "release_proof": proof,
            "index_descriptor": descriptor,
            "runtime_verified": False,
        }
    result = inspect_arm64_system_index(
        root / "metadata-0.partial",
        root / "metadata-1.partial",
        Path(scope["keyring"]),
        keyring_sha256=KEY_SHA,
        fingerprint=FINGERPRINT,
    )
    rows = result.pop("rows")
    if len(json.dumps(rows, ensure_ascii=True).encode()) > 256 * 1024**2:
        raise ValueError("ARM64_SERIALIZED_INDEX_LIMIT")
    session.save(root, "package-rows.json", rows)
    return {
        "metadata_sha256": result["index_sha256"],
        **result,
        "package_rows": len(rows),
        "dependency_lock_verified": False,
    }


class Transport:
    """Reuse bounded HTTPS and Linux sampler, with no proxy/redirect/retry."""

    def __init__(self, scope: dict, root: Path):
        self.scope, self.root = scope, root
        self.sampler = LinuxBuildHostSampler((root,), observe_oom=True)
        self.baseline = None
        self.samples = []

    def check(self):
        sample = self.sampler.sample()
        if self.baseline is None:
            self.baseline = sample
        self.samples.append(sample.model_dump(mode="json"))
        self.samples = self.samples[-256:]
        if (
            sample.available_bytes < LIMITS["minimum_available_bytes"]
            or sample.memory_full_avg10 > LIMITS["maximum_memory_full_avg10"]
            or sample.swap_used_bytes - self.baseline.swap_used_bytes
            > LIMITS["maximum_swap_growth_bytes"]
            or sample.oom_kill_count is None
            or sample.oom_kill_count > self.baseline.oom_kill_count
            or shutil.disk_usage(self.root).free < LIMITS["minimum_disk_bytes"]
        ):
            raise ValueError("ARM64_METADATA_RESOURCE_PROTECTION")

    def fetch(self, request: dict, target: Path, timeout: float) -> dict:
        begin = time.monotonic()
        try:
            self.check()
            code, headers, _ = https(
                request["url"],
                {"Accept-Encoding": "identity"},
                request["maximum_bytes"],
                min(timeout, 60),
                target,
                self.check,
                self.scope["ca_file"],
            )
            self.check()
            return {
                "command": ["HTTPS_GET", request["url"]],
                "exit_code": 0 if code == 200 else 1,
                "http_status": str(code),
                "effective_url": request["url"],
                "stdout": "",
                "stderr": "",
                "headers": headers,
                "elapsed_seconds": time.monotonic() - begin,
                "TLS_verification": "CERT_REQUIRED_HOSTNAME_CHECK_NO_REDIRECT",
            }
        finally:
            session.save(
                self.root,
                target.stem + "-resources.json",
                {"samples": self.samples, "continuous_observation": False},
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "execute"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--review-sha256")
    parser.add_argument("--approvals", type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        print(json.dumps(prepare(args.path)))
    else:
        if not args.review_sha256 or not args.approvals:
            parser.error("execute requires exact review SHA and external grants")
        provided = json.loads(args.approvals.read_bytes())
        if provided["review_sha256"] != args.review_sha256:
            sys.exit("ARM64_METADATA_GRANT_FILE_BINDING")
        print(
            json.dumps(
                session.execute(args.path.absolute(), args.review_sha256, provided["grants"])
            )
        )
