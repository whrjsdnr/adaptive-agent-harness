"""Pinned R14 DEB adapter over existing HTTPS/session/Audit/restore machinery."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts import arm64_system_metadata as metadata
from scripts import vision_dependency_metadata as session
from scripts.arm64_foundation_acquisition import restore as restore_foundation
from scripts.arm64_foundation_acquisition import system_ca_file
from scripts.prepare_arm64_foundation import LOCK_SHA as PYTHON_LOCK_SHA

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.apt_repository import parse_deb822
from adaptive_agent_harness.porting.arm64_debs import inspect_system_deb, merge_system_files
from adaptive_agent_harness.porting.arm64_system import (
    inspect_arm64_system_index,
    package_candidate,
    system_dependency_plan,
)
from adaptive_agent_harness.runtime.managed import implementation_hash

OPERATION = "ARM64_41_PINNED_SYSTEM_DEBS_STATIC_V1"
R13 = Path("artifacts/phase17-r13-overnight-20261029/review-metadata-final-r2")
PLAN = R13 / "post-metadata-analysis/next-deb-acquisition-plan.json"
PLAN_SHA = "ae5fe40b4b3b926729ab8c11b3bea1dd334d97db283e3bd17a9447b33cd02c87"
BASE = Path(
    "artifacts/phase17-r10-base-qemu-acquisition-20261029/review-final-r2/execution/base-static-report.json"
)
BASE_STATUS = Path("artifacts/phase17-r12-system-qemu-20261029/prepared-final-r2/base-status")
R12 = BASE_STATUS.parent
PYTHON_LOCK = Path(
    "artifacts/phase17-r8-arm64-runtime-20261029/closure-final-r2/arm64-dependency-lock.pending.json"
)
LIMITS = {
    "maximum_requests": 41,
    "maximum_artifact_bytes": 44707596,
    "maximum_seconds": 28800,
    "request_timeout_seconds": 60,
    "minimum_disk_bytes": 4 * 1024**3,
    "maximum_expanded_package_bytes": 512 * 1024**2,
    "maximum_expanded_total_bytes": 1024**3,
    "concurrency": 1,
    "retries": 0,
    "redirects": 0,
}


def pinned_plan() -> dict:
    raw, _ = read_regular(PLAN.parent, PLAN.name, 1024**2, reject_hardlinks=True)
    if session.sha(PLAN) != PLAN_SHA:
        raise ValueError("ARM64_DEB_PLAN_SHA")
    plan = json.loads(raw)
    rows = plan["artifacts"]
    if (
        len(rows) != 41
        or len({r["package"] for r in rows}) != 41
        or sum(r["size_bytes"] for r in rows) != LIMITS["maximum_artifact_bytes"]
        or sum(r["architecture"] == "arm64" for r in rows) != 37
        or sum(r["architecture"] == "all" for r in rows) != 4
        or plan["freshness_accepted"] is not False
    ):
        raise ValueError("ARM64_DEB_PLAN_COUNTS_OR_FRESHNESS")
    return plan


def recheck_metadata(plan: dict) -> dict:
    root = R13 / "execution"
    session.restore(root)
    key = metadata.TRUST / "base-debian-archive-keyring.pgp"
    proof = inspect_arm64_system_index(
        root / "metadata-0.partial",
        root / "metadata-1.partial",
        key,
        keyring_sha256=metadata.KEY_SHA,
        fingerprint=metadata.FINGERPRINT,
    )
    if (
        proof["index_sha256"] != plan["Packages_xz_sha256"]
        or proof["decoded_sha256"] != plan["Packages_decoded_sha256"]
        or proof["release_proof"]["inrelease_sha256"] != plan["InRelease_sha256"]
        or proof["freshness"] != plan["metadata_freshness"]
    ):
        raise ValueError("ARM64_DEB_SIGNED_METADATA_BINDING")
    rows = {(r.get("Package"), r.get("Version")): r for r in proof.pop("rows")}
    for pin in plan["artifacts"]:
        actual = package_candidate(rows[(pin["package"], pin["version"])])
        for key in (
            "package",
            "version",
            "architecture",
            "filename",
            "sha256",
            "size_bytes",
            "official_url",
            "Depends",
            "Pre-Depends",
            "Conflicts",
            "Breaks",
        ):
            if actual[key] != pin[key]:
                raise ValueError("ARM64_DEB_PIN_NOT_IN_SIGNED_INDEX:" + pin["package"])
    return proof


def request_for(scope: dict, root: Path, index: int) -> dict:
    pin = scope["artifacts"][index]
    return {
        "name": pin["package"],
        "version": pin["version"],
        "url": pin["official_url"],
        "maximum_bytes": pin["size_bytes"],
    }


def prepare(root: Path) -> dict:
    project = Path.cwd()
    root = root.absolute()
    no_symlink_ancestors(root)
    if not root.is_relative_to(project / "artifacts"):
        raise ValueError("ARM64_DEB_REVIEW_LOCATION")
    plan = pinned_plan()
    proof = recheck_metadata(plan)
    restore_foundation(BASE.parent)
    if session.sha(PYTHON_LOCK) != PYTHON_LOCK_SHA:
        raise ValueError("ARM64_DEB_PYTHON_LOCK_CHANGED")
    package_lock = json.loads(PYTHON_LOCK.read_bytes())
    if len(package_lock["packages"]) != 20:
        raise ValueError("ARM64_DEB_PYTHON_EVIDENCE_COUNT")
    reused_sources = []
    for package in package_lock["packages"]:
        source = Path(package["source"])
        if session.sha(source) != package["artifact_sha256"]:
            raise ValueError("ARM64_DEB_PYTHON_SOURCE_CHANGED:" + package["name"])
        reused_sources.append(source)
    ca = system_ca_file()
    sources = [
        PLAN,
        BASE,
        BASE_STATUS,
        BASE.parent / "receipt.json",
        Path(__file__),
        Path(session.__file__),
        Path(metadata.__file__),
        Path("scripts/arm64_foundation_acquisition.py"),
        Path("scripts/prepare_arm64_foundation.py"),
        Path("scripts/analyze_arm64_system_metadata.py"),
        Path("/usr/bin/dpkg-deb"),
        Path("/usr/bin/gpgv"),
        Path(sys.executable).resolve(),
        ca,
        metadata.TRUST / "base-debian-archive-keyring.pgp",
        Path("AGENTS.md"),
        Path("docs/PHASE17_R14_ARM64_SYSTEM_DEBS.md"),
        Path("tests/unit/test_arm64_debs.py"),
        PYTHON_LOCK,
        R12 / "qemu-child-binding.pending.json",
        R12 / "runtime-command-plan.pending.json",
        R12 / "pydantic-content.pending.json",
        R13 / "post-metadata-analysis/solver-r2/selected-package-rows.json",
        R13 / "post-metadata-analysis/solver-r2/static-constraint-analysis.json",
        R13 / "execution/metadata-0.partial",
        R13 / "execution/metadata-1.partial",
        R13 / "execution/receipt.json",
        Path(
            "artifacts/phase18-acceptance-20261030/recovery-r2/acceptance-final/final-live-acceptance-report.json"
        ),
    ] + reused_sources
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    session.save(root, "signed-metadata-recheck.json", proof)
    now = datetime.now(UTC)
    scope = {
        "operation": OPERATION,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=24)).isoformat(),
        "implementation_sha256": implementation_hash(),
        "execution_root": str(root / "execution"),
        "python_executable": str(Path(sys.executable).resolve()),
        "ca_file": str(ca),
        **LIMITS,
        "artifacts": plan["artifacts"],
        "requests": [
            {
                "name": p["package"],
                "version": p["version"],
                "url": p["official_url"],
                "maximum_bytes": p["size_bytes"],
            }
            for p in plan["artifacts"]
        ],
        "bound_files": {str(p.absolute()): session.sha(p) for p in sources},
        "metadata_freshness": proof["freshness"],
        "freshness_accepted": False,
        "freshness_scope": "EXACT_AUTHENTICATED_HISTORICAL_ARTIFACT_STATIC_ACQUISITION_ONLY_NOT_INSTALL_OR_RUNTIME",
        "minimum_available_bytes": metadata.LIMITS["minimum_available_bytes"],
        "maximum_memory_full_avg10": 10,
        "maximum_swap_growth_bytes": 256 * 1024**2,
        "runtime_network": "none",
        "installations": 0,
        "Docker_runs": 0,
        "QEMU_runs": 0,
    }
    digest = content_hash(scope)
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "scope_sha256": digest,
        "approvals": [{"action": a, "subject_sha256": digest} for a in sorted(session.ACTIONS)],
        "commands": [["HTTPS_GET", p["official_url"]] for p in scope["artifacts"]],
        "next_runtime_stage": {
            "status": "BLOCKED_NOT_REQUESTED",
            "proposed_ABI_probes": 10,
            "proposed_Agent_E2E": 5,
            "cpu_cores": 2,
            "ram_bytes": 3221225472,
            "pids": 128,
            "network": "none",
            "base_image_id": "sha256:ce9a404c2c0138e747a43e6ea022d2f7e670ed868df35d627a663ba7fb940ea9",
            "python_lock_pending_sha256": session.sha(PYTHON_LOCK),
            "retained_python_sources": 20,
            "qemu_child_plan": {
                "path": str((R12 / "qemu-child-binding.pending.json").absolute()),
                "sha256": session.sha(R12 / "qemu-child-binding.pending.json"),
            },
            "pydantic11_pending": {
                "path": str((R12 / "pydantic-content.pending.json").absolute()),
                "sha256": session.sha(R12 / "pydantic-content.pending.json"),
                "approval_inherited": False,
            },
            "mount_plan": {
                "path": str((R12 / "runtime-command-plan.pending.json").absolute()),
                "sha256": session.sha(R12 / "runtime-command-plan.pending.json"),
                "actual_mount_hashes": None,
            },
            "blockers": [
                "41 actual DEBs and file collision/SONAME/symbol proof missing",
                "Exact assembled Runtime payload, image/mount hashes not available",
                "Pydantic11 and RPATH approvals require actual ARM64 Runtime environment",
                "Historical metadata freshness not accepted for Runtime installation",
            ],
            "execution_authority": False,
        },
        "preserve": {
            "X86_CORE_ACCEPTED": "PHASE18_PINNED_BASELINE_ONLY",
            "Phase6A": "BLOCKED / INCONCLUSIVE",
            "OPTIMIZATION_VERIFIED": "HOLD",
        },
    }
    session.save(root, "execution-approval-request.json", review)
    return {
        "review": str(root / "execution-approval-request.json"),
        "sha256": session.sha(root / "execution-approval-request.json"),
    }


def validate(review: dict, path: Path, digest: str, grants: list[dict]) -> dict:
    s = review["scope"]
    plan = pinned_plan()
    if (
        review["status"] != "REQUESTED_NOT_AUTHORIZED"
        or s["operation"] != OPERATION
        or s["mode"] != "DEV_TEST"
        or s["artifacts"] != plan["artifacts"]
        or s["requests"] != [request_for(s, path.parent, i) for i in range(41)]
        or any(s.get(k) != v for k, v in LIMITS.items())
        or s["implementation_sha256"] != implementation_hash()
        or content_hash(s) != review["scope_sha256"]
        or datetime.now(UTC) >= datetime.fromisoformat(s["expires_at"])
        or Path(s["execution_root"]) != path.absolute().parent / "execution"
        or s.get("freshness_accepted") is not False
        or s.get("metadata_freshness") != "UNKNOWN_NO_SIGNED_EXPIRY"
        or any(s.get(k) != 0 for k in ("installations", "Docker_runs", "QEMU_runs"))
    ):
        raise ValueError("ARM64_DEB_EXACT_SCOPE_REQUIRED")
    for name, expected in s["bound_files"].items():
        p = Path(name)
        raw, _ = read_regular(p.parent, p.name, 256 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("ARM64_DEB_BOUND_FILE_CHANGED:" + name)
    if s["ca_file"] not in s["bound_files"]:
        raise ValueError("ARM64_DEB_TLS_TRUST_UNBOUND")
    mandatory = {
        str(PLAN.absolute()): PLAN_SHA,
        str((R13 / "execution/metadata-0.partial").absolute()): plan["InRelease_sha256"],
        str((R13 / "execution/metadata-1.partial").absolute()): plan["Packages_xz_sha256"],
        str((R13 / "execution/receipt.json").absolute()): plan["metadata_receipt_sha256"],
        str((metadata.TRUST / "base-debian-archive-keyring.pgp").absolute()): metadata.KEY_SHA,
    }
    if any(s["bound_files"].get(n) != value for n, value in mandatory.items()):
        raise ValueError("ARM64_DEB_SIGNED_PROVENANCE_UNBOUND")
    parsed = [IntegrationApproval.model_validate(g) for g in grants]
    if len(parsed) != 4 or {g.action.value for g in parsed} != session.ACTIONS:
        raise ValueError("ARM64_DEB_EXACT_GRANTS_REQUIRED")
    for g in parsed:
        if g.review_sha256 != digest or g.expires_at > datetime.fromisoformat(s["expires_at"]):
            raise ValueError("ARM64_DEB_GRANT_BINDING")
        g.require(g.action, review["scope_sha256"])
    return review


class Transport(metadata.Transport):
    def __init__(self, scope: dict, root: Path):
        super().__init__(scope, root)
        self.started = time.monotonic()

    def check(self):
        super().check()
        if (
            time.monotonic() - self.started >= self.scope["maximum_seconds"] - 60
            or datetime.now(UTC) >= datetime.fromisoformat(self.scope["expires_at"])
            or shutil.disk_usage(self.root).free < self.scope["minimum_disk_bytes"]
        ):
            raise ValueError("ARM64_DEB_RESOURCE_OR_DEADLINE")


def process(scope: dict, root: Path, index: int, *, check=lambda: None) -> dict:
    pin = scope["artifacts"][index]
    path = root / f"metadata-{index}.partial"
    try:
        proof = inspect_system_deb(path, pin, check)
    except Exception as exc:
        session.save(
            root,
            f"quarantined-{index}.json",
            {
                "artifact": str(path),
                "reusable": False,
                "package": pin["package"],
                "reason": str(exc),
                "raw_bytes_preserved": path.exists(),
            },
        )
        raise
    session.save(root, f"deb-{index}-static.json", proof)
    return {
        "package": pin["package"],
        "metadata_sha256": session.sha(path),
        "artifact_bytes": path.stat().st_size,
        "report": f"deb-{index}-static.json",
        "report_sha256": session.sha(root / f"deb-{index}-static.json"),
        "native_files": len(proof["native_files"]),
        "runtime_verified": False,
    }


def finalize(scope: dict, root: Path, candidates: list[dict], *, check=lambda: None) -> None:
    if len(candidates) != 41 or sum(c["artifact_bytes"] for c in candidates) != 44707596:
        raise ValueError("ARM64_DEB_INCOMPLETE_ACQUISITION")
    check()
    if any(session.sha(root / c["report"]) != c["report_sha256"] for c in candidates):
        raise ValueError("ARM64_DEB_STATIC_REPORT_CHANGED")
    base = json.loads(BASE.read_bytes())["entries"]
    packages = [json.loads((root / c["report"]).read_bytes()) for c in candidates]
    if sum(sum(v.get("size", 0) for v in p["files"].values()) for p in packages) > 1024**3:
        raise ValueError("ARM64_DEB_TOTAL_EXPANSION_LIMIT")
    merged = merge_system_files(base, packages)
    pins = {p["control"]["Package"]: p["control"]["Version"] for p in packages}
    signed = {p["package"]: p for p in scope["artifacts"]}
    actual_rows = [
        dict(
            p["control"],
            Filename=signed[p["package"]]["official_url"].removeprefix(
                "https://deb.debian.org/debian/"
            ),
            Size=str(signed[p["package"]]["size_bytes"]),
            SHA256=signed[p["package"]]["sha256"],
        )
        for p in packages
    ]
    constraints = system_dependency_plan(
        parse_deb822(BASE_STATUS.read_bytes()),
        actual_rows,
        tuple(pinned_plan()["root_pins"]),
        pins,
    )
    session.save(root, "actual-control-constraints.json", constraints)
    if constraints["blockers"]:
        raise ValueError("ARM64_DEB_ACTUAL_DEPENDENCY_CONFLICT")
    session.save(root, "system-files-static.json", merged)
    from scripts.analyze_arm64_system_metadata import SONAMES

    providers = {
        soname: [
            {"package": p["package"], "path": n["path"], "sha256": n["sha256"]}
            for p in packages
            for n in p["native_files"]
            if n["dynamic"].get("soname") == soname
        ]
        for soname in SONAMES
    }
    session.save(
        root,
        "soname-providers-static.json",
        {
            "providers": providers,
            "unresolved": [s for s, rows in providers.items() if not rows],
            "symbol_versions_verified": False,
            "dynamic_loader_executed": False,
        },
    )
    session.save(
        root,
        "dependency-lock.pending.json",
        {
            "status": "BLOCKED_SYMBOL_LOADER_FRESHNESS_AND_RUNTIME_BINDING_REQUIRED",
            "artifact_packages": [p["package"] for p in packages],
            "actual_artifacts_static_verified": True,
            "dependency_lock_verified": False,
            "runtime_verified": False,
            "freshness_accepted": False,
        },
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
            parser.error("execute requires exact SHA and external approval records")
        provided = json.loads(args.approvals.read_bytes())
        if provided["review_sha256"] != args.review_sha256:
            raise ValueError("ARM64_DEB_APPROVAL_FILE_BINDING")
        print(
            json.dumps(
                session.execute(args.path.absolute(), args.review_sha256, provided["grants"])
            )
        )
