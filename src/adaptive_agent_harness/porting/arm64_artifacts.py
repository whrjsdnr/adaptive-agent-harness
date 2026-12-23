"""Pinned R5 publisher evidence -> R6 acquisition inputs, without network/imports."""

import hashlib
import json
import zipfile
from email.parser import BytesParser
from pathlib import Path

from packaging.utils import canonicalize_name, parse_wheel_filename

from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DistributionMetadata,
    WheelArtifact,
)
from adaptive_agent_harness.porting.arm64_closure import ARM64_ROOTS, metadata_candidates
from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver, LocalWheel
from adaptive_agent_harness.porting.vision_bindings import verify_static_lock

EVIDENCE = Path("artifacts/phase17-r5-arm64-porting-20261029/prepared-final/review-metadata")
LOCK = Path(
    "artifacts/phase16-k-final-dependency-binding-20261028/vision-static-dependency-lock.json"
)
LOCK_SHA = "cd874310bfd5d8b34c3afd872238332dc95a7d756739ee393f8ae7205734c538"
OPERATION = "ARM64_NINE_PINNED_WHEELS_ACQUISITION_AND_STATIC_AUDIT"
RECOVERY_OPERATION = "ARM64_FOUR_REMAINING_WHEELS_WITH_PINNED_FIVE_REUSE_V1"
RECOVERY_ROOT = Path("artifacts/phase17-r6-arm64-artifacts-20261029/review-final/execution")
ORIGIN_SOURCE = Path(
    "artifacts/phase17-r6-arm64-artifacts-20261029/review-prefix-recovery-final/execution"
)
PANDAS_SOURCE = Path("artifacts/phase17-r6-opencv-rpath-recovery-20261029/review-final/execution")
PILLOW_SOURCE = Path("artifacts/phase17-r6b-pandas-recovery-20261029/review-final/execution")


def pillow_recovery_inputs() -> tuple[list[dict], list[dict], list[Path], dict, dict, dict]:
    """Bind the eighth original, new Pillow-only scope and final one-request plan."""
    from scripts.vision_wheel_acquisition import inspect, restore

    from adaptive_agent_harness.porting.arm64_rpath import analyze

    _, cached, bound, origin_scope, pandas_scope = pandas_recovery_inputs()
    proof = restore(PILLOW_SOURCE)
    ledger = json.loads((PILLOW_SOURCE / "ledger.json").read_bytes())
    result = json.loads((PILLOW_SOURCE / "final-report.json").read_bytes())
    if (
        ledger["status"] != "HALTED"
        or proof["requests_used"] != 1
        or result["secondary_errors"]
        or result["first_failure"]
        != {"type": "ValueError", "reason": "WHEEL_CONTENT_OR_STATIC_ABI_BLOCKED_QUARANTINED"}
    ):
        raise ValueError("ARM64_PILLOW_SOURCE_STATE")
    rows = requests_from_evidence()
    row = rows[7]
    source = PILLOW_SOURCE / "quarantine"
    original = inspect(source, row, architecture="aarch64")
    if (
        not original["record"]["record_valid"]
        or original["static_artifact_verified"]
        or original["policy_findings"] != ["NATIVE_STATIC_CONTRACT_UNKNOWN"]
        or len(original["native_files"]) != 26
    ):
        raise ValueError("ARM64_PILLOW_SOURCE_NOT_RPATH_ONLY")
    blocked = [n for n in original["native_files"] if n["elf"]["status"] != "STATIC_PARSED"]
    if len(blocked) != 8 or any(
        n["elf"].get("machine") != 183 or n["elf"].get("reason") != "PX4_DYNAMIC_UNSAFE_SEARCH_PATH"
        for n in blocked
    ):
        raise ValueError("ARM64_PILLOW_SOURCE_ADDITIONAL_STATIC_FAILURE")
    pillow_scope = analyze(source, row, package="pillow")
    cached.append({"path": str((source / row["filename"]).absolute()), "artifact": row})
    bound.extend(
        PILLOW_SOURCE / n
        for n in (
            "receipt.json",
            "ledger.json",
            "audit.sqlite3",
            "final-report.json",
            "wheel-0.json",
        )
    )
    bound.append(Path(cached[-1]["path"]))
    remaining = rows[8:]
    if (
        len(remaining) != 1
        or remaining[0]["name"] != "pydantic-core"
        or remaining[0]["size_bytes"] != 1951772
    ):
        raise ValueError("ARM64_PILLOW_LAST_REQUEST_BUDGET")
    return remaining, cached, bound, origin_scope, pandas_scope, pillow_scope


def pandas_recovery_inputs() -> tuple[list[dict], list[dict], list[Path], dict, dict]:
    """Reuse seven immutable sources and one inert projection; fresh two-request scope."""
    from scripts.vision_wheel_acquisition import inspect, restore

    from adaptive_agent_harness.porting.arm64_pandas import PAYLOAD_ROOT, inspect_projection

    _, cached, bound, origin_scope = origin_recovery_inputs()
    proof = restore(PANDAS_SOURCE)
    ledger = json.loads((PANDAS_SOURCE / "ledger.json").read_bytes())
    result = json.loads((PANDAS_SOURCE / "final-report.json").read_bytes())
    if (
        ledger["status"] != "HALTED"
        or proof["requests_used"] != 1
        or result["secondary_errors"]
        or result["first_failure"]
        != {"type": "ValueError", "reason": "WHEEL_CONTENT_OR_STATIC_ABI_BLOCKED_QUARANTINED"}
    ):
        raise ValueError("ARM64_PANDAS_SOURCE_STATE")
    rows = requests_from_evidence()
    row = rows[6]
    source = PANDAS_SOURCE / "quarantine"
    report = inspect(source, row, architecture="aarch64")
    payload_scope, _ = inspect_projection(source, report)
    cached.append({"path": str((source / row["filename"]).absolute()), "artifact": row})
    bound.extend(
        PANDAS_SOURCE / n
        for n in (
            "receipt.json",
            "ledger.json",
            "audit.sqlite3",
            "final-report.json",
            "wheel-0.json",
        )
    )
    bound.extend(
        [
            Path(cached[-1]["path"]),
            Path("src/adaptive_agent_harness/porting/arm64_pandas.py"),
            *[PAYLOAD_ROOT / n for n in ("manifest.json", "runtime.zip", "original-RECORD.csv")],
        ]
    )
    remaining = rows[7:]
    if len(remaining) != 2 or sum(r["size_bytes"] for r in remaining) != 8218610:
        raise ValueError("ARM64_PANDAS_REMAINING_BUDGET")
    return remaining, cached, bound, origin_scope, payload_scope


def origin_recovery_inputs() -> tuple[list[dict], list[dict], list[Path], dict]:
    """Bind both halted sessions; no old authority or request budget is reused."""
    from scripts.vision_wheel_acquisition import restore

    from adaptive_agent_harness.porting.arm64_rpath import analyze

    _, cached, bound = recovery_inputs()
    proof = restore(ORIGIN_SOURCE)
    ledger = json.loads((ORIGIN_SOURCE / "ledger.json").read_bytes())
    result = json.loads((ORIGIN_SOURCE / "final-report.json").read_bytes())
    if (
        ledger["status"] != "HALTED"
        or proof["requests_used"] != 1
        or result["first_failure"] != {"type": "ValueError", "reason": "WHEEL_NATIVE_ARCHITECTURE"}
        or result["secondary_errors"]
    ):
        raise ValueError("ARM64_ORIGIN_SOURCE_STATE")
    rows = requests_from_evidence()
    opencv = rows[5]
    cached.append(
        {
            "path": str((ORIGIN_SOURCE / "quarantine" / opencv["filename"]).absolute()),
            "artifact": opencv,
        }
    )
    bound.extend(
        ORIGIN_SOURCE / n
        for n in ("receipt.json", "ledger.json", "audit.sqlite3", "final-report.json")
    )
    bound.append(Path(cached[-1]["path"]))
    bound.append(Path("src/adaptive_agent_harness/porting/arm64_rpath.py"))
    remaining = rows[6:]
    if len(remaining) != 3 or sum(r["size_bytes"] for r in remaining) != 23422956:
        raise ValueError("ARM64_ORIGIN_REMAINING_BUDGET")
    return remaining, cached, bound, analyze(ORIGIN_SOURCE / "quarantine", opencv)


def recovery_inputs() -> tuple[list[dict], list[dict], list[Path]]:
    """Authenticate halted raw bytes; never resume the old execution authority."""
    from scripts.vision_wheel_acquisition import restore

    proof = restore(RECOVERY_ROOT)
    ledger = json.loads((RECOVERY_ROOT / "ledger.json").read_bytes())
    result = json.loads((RECOVERY_ROOT / "final-report.json").read_bytes())
    if ledger["status"] != "HALTED" or proof["requests_used"] != 5 or result["secondary_errors"]:
        raise ValueError("ARM64_RECOVERY_SOURCE_STATE")
    rows = requests_from_evidence()
    for i in range(5):
        report = json.loads((RECOVERY_ROOT / f"wheel-{i}.json").read_bytes())
        if (
            report["artifact"]["sha256"] != rows[i]["sha256"]
            or not report["record"]["record_valid"]
            or report["static_artifact_verified"] is not (i < 4)
            or report["policy_findings"] != (["NATIVE_STATIC_CONTRACT_UNKNOWN"] if i == 4 else [])
        ):
            raise ValueError("ARM64_RECOVERY_SOURCE_NOT_PREFIX_ONLY")
        if any(
            n["elf"]["status"] not in {"STATIC_PARSED", "UNKNOWN_STRING_PREFIX_LIMIT"}
            for n in report["native_files"]
        ):
            raise ValueError("ARM64_RECOVERY_NOT_A_PREFIX_LIMIT")
    cached = [
        {"path": str((RECOVERY_ROOT / "quarantine" / r["filename"]).absolute()), "artifact": r}
        for r in rows[:5]
    ]
    bound = [
        RECOVERY_ROOT / n
        for n in [
            "receipt.json",
            "ledger.json",
            "audit.sqlite3",
            "final-report.json",
            *[f"wheel-{i}.json" for i in range(5)],
        ]
    ]
    bound.extend(Path(c["path"]) for c in cached)
    remaining = rows[5:]
    if len(remaining) != 4 or sum(r["size_bytes"] for r in remaining) != 70807451:
        raise ValueError("ARM64_RECOVERY_REMAINING_BUDGET")
    return remaining, cached, bound


def requests_from_evidence() -> list[dict]:
    # The old receipt/Audit hashes and response evidence remain immutable; no
    # execution grants, current-code revision or old session are resumed here.
    from scripts.vision_dependency_metadata import restore

    proof = restore(EVIDENCE / "execution")
    if proof["requests_used"] != 9:
        raise ValueError("ARM64_METADATA_NINE_REQUESTS_REQUIRED")
    plan = json.loads((EVIDENCE / "next-arm64-artifact-acquisition-plan.json").read_bytes())
    rows = []
    for i, (name, version) in enumerate(ARM64_ROOTS):
        raw = (EVIDENCE / "execution" / f"metadata-{i}.json").read_bytes()
        result = metadata_candidates(raw, name, version)
        candidates = [
            c for c in result["candidates"] if not all(t.endswith("-any") for t in c["tags"])
        ]
        if len(candidates) != 1:
            raise ValueError("ARM64_UNIQUE_NATIVE_CANDIDATE_REQUIRED")
        c = candidates[0]
        pinned = next(r for r in plan["primary_candidate_set"] if r["name"] == name)
        for field in ("filename", "url", "sha256", "size_bytes", "version"):
            actual = version if field == "version" else c[field]
            if actual != pinned[field]:
                raise ValueError("ARM64_ACQUISITION_PLAN_CHANGED")
        rows.append(
            {
                "name": name,
                "version": version,
                "filename": c["filename"],
                "sha256": c["sha256"],
                "size_bytes": c["size_bytes"],
                "source_url": c["url"],
            }
        )
    if len(rows) != 9 or sum(r["size_bytes"] for r in rows) != 103146198:
        raise ValueError("ARM64_ACQUISITION_BUDGET_CHANGED")
    return rows


def reuse_inventory() -> dict:
    verify_static_lock(LOCK, LOCK_SHA)
    lock = json.loads(LOCK.read_bytes())
    rows = []
    for row in lock["packages"]:
        if row["architecture"] != "pure_python":
            continue
        rows.append(
            {
                k: row.get(k)
                for k in (
                    "name",
                    "version",
                    "requires_python",
                    "artifact_sha256",
                    "artifact_digest_kind",
                    "binding_path",
                    "artifact_path",
                    "RECORD_sha256",
                    "content_policy",
                    "ABI",
                )
            }
        )
    return {
        "source_lock_sha256": LOCK_SHA,
        "pure_python_source_bindings": rows,
        "source_files_reverified": True,
        "new_environment_reuse_approved": False,
        "source_hashes_are_original_Wheel_hashes": False,
        "fonttools_universal": {
            "status": "NO_LOCAL_UNIVERSAL_WHEEL_BOUND",
            "sha256": "3060b8c1fc2329fa20265b7c138614143ea7c1624e26c5c180c76aeb74deae6f",
            "download_in_this_review": False,
        },
    }


def dependency_review(reports=(), *, bindings: tuple[dict, ...] = ()) -> dict:
    """Keep exact acquired evidence separate from the unresolved full target lock."""
    from adaptive_agent_harness.porting.arm64_closure import project_source_constraints
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    with SQLiteHarnessStateStore(
        Path("artifacts/phase17-edge-adaptation-20261029/aarch64/state.sqlite").absolute(),
        read_only=True,
    ) as store:
        state = store.load()
    lock = json.loads(LOCK.read_bytes())
    projection = project_source_constraints(state.agent.analysis, lock)
    metadata, versions, local = {}, {}, []
    for row in lock["packages"]:
        versions[row["name"]] = row["version"]
        if row.get("binding_path"):
            b = json.loads(Path(row["binding_path"]).read_bytes())
            requirements, digest = b["requirements"], b["metadata_sha256"]
        else:
            with zipfile.ZipFile(row["artifact_path"]) as archive:
                names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
                if len(names) != 1 or archive.getinfo(names[0]).file_size > 1024**2:
                    raise ValueError("ARM64_SOURCE_METADATA_LIMIT")
                raw = archive.read(names[0])
                requirements, digest = (
                    BytesParser().parsebytes(raw).get_all("Requires-Dist", []),
                    hashlib.sha256(raw).hexdigest(),
                )
        metadata[row["name"]] = DistributionMetadata(
            name=row["name"],
            version=row["version"],
            requires_python=row.get("requires_python"),
            requirements=tuple(requirements),
            sha256=digest,
            reference="PRIOR_X86_SOURCE_METADATA_ONLY",
            origin="UNBOUND_CACHE",
        )
    for path in support_metadata():
        raw = path.read_bytes()
        msg = BytesParser().parsebytes(raw)
        name = canonicalize_name(msg["Name"])
        versions[name] = msg["Version"]
        metadata[name] = DistributionMetadata(
            name=name,
            version=msg["Version"],
            requires_python=msg.get("Requires-Python"),
            requirements=tuple(msg.get_all("Requires-Dist", [])),
            sha256=hashlib.sha256(raw).hexdigest(),
            reference=str(path),
            origin="UNBOUND_CACHE",
        )
    b = json.loads(Path(lock["supplemental_Debian_six_binding"]["path"]).read_bytes())
    versions["six"] = b["version"]
    metadata["six"] = DistributionMetadata(
        name="six",
        version=b["version"],
        requires_python=b["requires_python"],
        requirements=tuple(b["requirements"]),
        sha256=b["metadata_sha256"],
        reference="PRIOR_X86_DEBIAN_ALL_NOT_TARGET_PROVIDER",
        origin="UNBOUND_CACHE",
    )
    tags = {"py3-none-any"}
    for r in reports:
        if not r["static_artifact_verified"]:
            continue
        artifact = WheelArtifact.model_validate(r["artifact"])
        projected = r.get("artifact_form") == "PANDAS_RUNTIME_PROJECTION"
        name = canonicalize_name(artifact.name)
        versions[name] = artifact.version
        metadata[name] = DistributionMetadata(
            name=name,
            version=artifact.version,
            requires_python=r["requires_python"],
            requirements=tuple(r["requirements"]),
            sha256=artifact.metadata_sha256,
            reference=artifact.filename,
            origin="UNBOUND_CACHE" if projected else "WHEEL",
        )
        if not projected:
            local.append(LocalWheel(artifact, tuple(r["requirements"]), r["requires_python"]))
        tags.update(map(str, parse_wheel_filename(artifact.filename)[3]))
    target = CompatibilityTarget(
        python_version="3.12.3", architecture="aarch64", compatible_tags=tuple(sorted(tags))
    )
    if bindings:
        from adaptive_agent_harness.porting.vision_bindings import bound_metadata

        seen = set()
        for binding in bindings:
            name = canonicalize_name(binding["name"])
            if (
                name in seen
                or name not in metadata
                or versions[name] != binding["version"]
                or binding.get("content_findings")
                or metadata[name].sha256 != binding["metadata_sha256"]
            ):
                raise ValueError("ARM64_BOUND_PAYLOAD_METADATA_MISMATCH")
            seen.add(name)
            metadata[name] = bound_metadata(binding, "VERIFIED_INERT_PAYLOAD_STATIC_BINDING_ONLY")
    raw_lock = "\n".join(
        "[[package]]\nname=" + json.dumps(n) + "\nversion=" + json.dumps(v) + "\n"
        for n, v in sorted(versions.items())
    ).encode()
    reconciled = EnvironmentDependencyResolver().reconcile(
        state.agent.analysis,
        locks=(raw_lock,),
        python_version=target.python_version,
        compatible_tags=target.compatible_tags,
        metadata=tuple(metadata.values()),
        local_wheels=tuple(local),
        static_target=target,
        # Explicit payload roots include OS-owned six without fabricating an
        # upstream Wheel Requires-Dist edge for Debian python-dateutil.
        extra_requirements=("pydantic==2.13.5", "pydantic-core==2.46.5")
        + tuple(f"{b['name']}=={b['version']}" for b in bindings),
    )
    return {
        "acquired_target_reports": list(reports),
        "source_constraint_projection": projection,
        "target_reconciliation": reconciled.model_dump(mode="json"),
        "reuse": reuse_inventory(),
        "installable_lock_verified": False,
        "runtime_ABI_verified": False,
        "reason": "Full target transitive artifacts, content/reuse approval and target GLIBC/loader remain unbound",
        "harness_materialization": "BLOCKED_NO_PINNED_ARM_IMAGE_AND_COMPLETE_TARGET_LOCK",
    }


def support_metadata() -> list[Path]:
    review = json.loads(
        Path(
            "artifacts/phase17-r4-mid-processing-20261029/review-final/execution-approval-request.json"
        ).read_bytes()
    )
    return sorted(Path(review["scope"]["runtime_root"]).glob("*.dist-info/METADATA"))


def evidence_files() -> list[Path]:
    report = json.loads((EVIDENCE / "metadata-live-assessment.json").read_bytes())
    files = [EVIDENCE / n for n in report["evidence_sha256"]]
    for name, digest in report["evidence_sha256"].items():
        if hashlib.sha256((EVIDENCE / name).read_bytes()).hexdigest() != digest:
            raise ValueError("ARM64_PRIOR_EVIDENCE_CHANGED")
    lock = json.loads(LOCK.read_bytes())
    files.extend(Path(r["binding_path"]) for r in lock["packages"] if r.get("binding_path"))
    return (
        files
        + support_metadata()
        + [
            LOCK,
            EVIDENCE / "metadata-live-assessment.json",
            EVIDENCE / "next-arm64-artifact-acquisition-plan.json",
            Path(__file__),
            Path("src/adaptive_agent_harness/porting/arm64_closure.py"),
            Path("artifacts/phase17-edge-adaptation-20261029/aarch64/state.sqlite"),
        ]
    )
