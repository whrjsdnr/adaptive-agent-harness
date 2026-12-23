"""R15 read-only archive binding. No install, image creation, network or target execution."""

import argparse
import hashlib
import json
import os
import stat
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from scripts.arm64_system_debs import pinned_plan, recheck_metadata
from scripts.prepare_arm64_runtime import (
    SOURCE,
    SOURCE_INDEX_SHA,
    load_json,
    pure_wheel,
    verify_snapshot,
)
from scripts.prepare_arm64_runtime_closure import finalize_closure
from scripts.verify_arm64_system_recovery import restore
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.advisor.acquisition import audit_acquired_wheel
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_final_lock import (
    docstring_match_evidence,
    final_lock_gates,
    merge_payload_member,
    metadata_only_binding,
    payload_destination,
)
from adaptive_agent_harness.porting.arm64_pandas import (
    MANIFEST_SHA,
    PAYLOAD_ROOT,
    PAYLOAD_SHA,
    validate_partition,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.vision_packaging import verify_pandas_runtime_payload
from adaptive_agent_harness.porting.wheel_policy import credential_matches

SYSTEM = Path("artifacts/phase17-r14b-llvm-recovery-20261030/resource-recovery-live-final")
SYSTEM_SHA = "c2004d330c553cf71dd7edcc9bceda2403a30626dc9a2a413356a7a764bf613a"
PYTHON = Path("artifacts/phase17-r8-arm64-runtime-20261029/closure-final-r2")
PYTHON_SHA = "a4880503739752bb45dbe43bfe8236b1b19a7400d2408bd1db1bded2de55bd6f"


def bind_file(path: Path, expected: str, inputs: dict) -> dict:
    no_symlink_ancestors(path.absolute())
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_mode & 0o022:
        raise ValueError("ARM64_BINDING_FILE_PERMISSIONS")
    actual = sha(path)
    after = path.stat()
    # Reading can legitimately update atime; it is not an artifact mutation.
    identity_fields = (
        "st_dev",
        "st_ino",
        "st_size",
        "st_mtime_ns",
        "st_ctime_ns",
        "st_mode",
        "st_uid",
        "st_gid",
        "st_nlink",
    )
    if actual != expected or any(
        getattr(before, name) != getattr(after, name) for name in identity_fields
    ):
        raise ValueError("ARM64_BINDING_INPUT_CHANGED")
    inputs[str(path)] = actual
    return {
        "sha256": actual,
        "bytes": before.st_size,
        "uid": before.st_uid,
        "gid": before.st_gid,
        "mode": stat.S_IMODE(before.st_mode),
        "device": before.st_dev,
        "inode": before.st_ino,
    }


def prepare(output: Path) -> dict:
    no_symlink_ancestors(output.absolute())
    if output.exists() or not output.absolute().is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_NEW_OUTPUT_REQUIRED")
    inputs = {}
    lock_path = SYSTEM / "arm64-system-static-artifact-lock.json"
    bind_file(lock_path, SYSTEM_SHA, inputs)
    system = load_json(lock_path, SYSTEM_SHA)
    for name, digest in load_json(SYSTEM / "final-evidence-index.json")["sha256"].items():
        bind_file(SYSTEM / name, digest, inputs)
    previous = load_json(PYTHON / "arm64-dependency-lock.pending.json", PYTHON_SHA)
    bind_file(PYTHON / "arm64-dependency-lock.pending.json", PYTHON_SHA, inputs)
    if len(system["packages"]) != 41 or len(previous["packages"]) != 20:
        raise ValueError("ARM64_EXACT_PACKAGE_COUNTS")
    for package in system["packages"]:
        bind_file(Path(package["source_archive"]), package["sha256"], inputs)
        bind_file(Path(package["static_report"]), package["static_report_sha256"], inputs)
    for blob in system["base_blobs"]:
        bind_file(Path(blob["path"]), blob["digest"].removeprefix("sha256:"), inputs)
    foundation = Path("artifacts/phase17-r10-base-qemu-acquisition-20261029/review-final-r2")
    bind_file(
        foundation / "execution/manifest",
        system["base_manifest_sha256"].removeprefix("sha256:"),
        inputs,
    )
    qemu_path = foundation / "post-live-diagnostics/qemu-offline-recovery-verified.json"
    qemu = load_json(qemu_path)
    bind_file(qemu_path, sha(qemu_path), inputs)
    bind_file(foundation / "execution/qemu.deb", qemu["source_deb_sha256"], inputs)
    output.mkdir(mode=0o700, parents=True)
    resumed = finalize_closure(
        Path("artifacts/phase17-r8-arm64-runtime-20261029/prepared-final"),
        output / "python-revalidation",
    )
    snapshot = verify_snapshot(SOURCE, SOURCE_INDEX_SHA)
    native = {r["artifact"]["name"]: r for r in snapshot["reports"]}
    projection = load_json(PAYLOAD_ROOT / "manifest.json", MANIFEST_SHA)
    pandas_proof = verify_pandas_runtime_payload(PAYLOAD_ROOT.absolute(), MANIFEST_SHA)
    bind_file(PAYLOAD_ROOT / "runtime.zip", PAYLOAD_SHA, inputs)
    inventory, packages, records, policy = {}, [], {}, {}
    findings = []
    for package in previous["packages"]:
        path = Path(package["source"])
        identity = bind_file(path, package["artifact_sha256"], inputs)
        selected = path
        if package["digest_kind"] == "WHEEL_SHA256":
            report = native.get(package["name"])
            artifact = (
                report["artifact"]
                if report
                else {
                    "name": package["name"],
                    "version": package["version"],
                    "filename": path.name,
                    "sha256": package["artifact_sha256"],
                    "size_bytes": identity["bytes"],
                    "metadata_sha256": package["metadata_sha256"],
                }
            )
            records[package["name"]], audited = audit_acquired_wheel(
                path.parent, WheelArtifact.model_validate(artifact)
            )
            policy[package["name"]] = list(audited.policy_findings)
            expected = {
                "pandas": ["CONTENT_POLICY_REJECTED:pandas/tests/io/formats/style/test_html.py"],
                "pydantic": ["CONTENT_POLICY_REJECTED:pydantic/networks.py"],
            }.get(package["name"], [])
            if policy[package["name"]] != expected:
                raise ValueError("ARM64_WHEEL_POLICY_SCOPE_CHANGED")
        if package["name"] == "pandas":
            with zipfile.ZipFile(path) as archive:
                validate_partition(projection, archive.read("pandas-2.2.2.dist-info/RECORD"))
            selected = PAYLOAD_ROOT / "runtime.zip"
        with zipfile.ZipFile(selected) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                raw = archive.read(info)
                digest = hashlib.sha256(raw).hexdigest()
                matches = (
                    credential_matches(raw)
                    if package["name"] == "pydantic" and info.filename == "pydantic/networks.py"
                    else ()
                )
                if matches:
                    findings.append(
                        {
                            "package": package["name"],
                            "path": info.filename,
                            "sha256": digest,
                            "matches": [
                                m.model_dump(mode="json", exclude={"created_at", "schema_version"})
                                for m in matches
                            ],
                        }
                    )
                merge_payload_member(
                    inventory,
                    payload_destination(info.filename, package["name"]),
                    {
                        "package": package["name"],
                        "sha256": digest,
                        "bytes": len(raw),
                        "source_archive": str(selected),
                        "source_member": info.filename,
                        "planned_mode": "0444",
                        "planned_owner": "root:root",
                        "actual_mount_verified": False,
                    },
                )
        packages.append(
            {
                **package,
                "source_identity": identity,
                "runtime_payload": str(selected),
                "runtime_payload_sha256": sha(selected),
                "metadata_record_bound": True,
                "runtime_reuse_approved": False,
            }
        )
    if (
        len(findings) != 1
        or findings[0]["package"] != "pydantic"
        or len(findings[0]["matches"]) != 11
    ):
        raise ValueError("ARM64_CONTENT_SCOPE_CHANGED")
    old_review = load_json(PYTHON / "pydantic-content-review.pending.json")["reviews"][0]
    expected_matches = [
        {k: v for k, v in row.items() if k not in {"created_at", "schema_version"}}
        for row in old_review["review"]["matches"]
    ]
    if (
        expected_matches != findings[0]["matches"]
        or old_review["review"]["member_sha256"] != findings[0]["sha256"]
    ):
        raise ValueError("ARM64_PYDANTIC_EXACT_MATCHES_CHANGED")
    # Resolve metadata independently. The binding contains no networks.py bytes,
    # grants no content exception and cannot be used as a package runtime payload.
    bindings, pure_reports = [], []
    for package in packages:
        if package["digest_kind"] != "WHEEL_SHA256":
            bindings.append(load_json(Path(package["source"]).parent / "source-binding.json"))
        elif package["architecture"] == "pure_python":
            _, report = pure_wheel(
                Path(package["source"]),
                {
                    "name": package["name"],
                    "version": package["version"],
                    "sha256": package["artifact_sha256"],
                    "filename": Path(package["source"]).name,
                    "size_bytes": Path(package["source"]).stat().st_size,
                },
                package["source_provenance"],
            )
            pure_reports.append(report)
            if package["name"] == "pydantic":
                with zipfile.ZipFile(package["source"]) as archive:
                    member = "pydantic-2.13.5.dist-info/METADATA"
                    bindings.append(metadata_only_binding(package, member, archive.read(member)))
    pandas = native["pandas"]
    bindings.append(
        {
            "name": "pandas",
            "version": "2.2.2",
            "requires_python": pandas["requires_python"],
            "requirements": pandas["requirements"],
            "metadata_sha256": pandas["artifact"]["metadata_sha256"],
            "files": projection["files"],
            "content_findings": [],
        }
    )
    reconciliation = PortingManager().review_arm64_artifact_closure(
        tuple(snapshot["reports"]) + tuple(pure_reports), bindings=tuple(bindings)
    )["target_reconciliation"]
    save(
        output,
        "metadata-only-resolution.json",
        {
            "resolver": reconciliation,
            "bindings": bindings,
            "runtime_reuse_approved": False,
            "pydantic_content_approval": None,
        },
    )
    payload_manifest = {
        "protocol": "ARM64_COMBINED_VIRTUAL_PAYLOAD_V1",
        "files": inventory,
        "materialized": False,
        "file_count": len(inventory),
    }
    save(output, "combined-python-payload-manifest.json", payload_manifest)
    manifest_sha = sha(output / "combined-python-payload-manifest.json")
    environment = {
        "architecture": "aarch64",
        "python": "3.12.15",
        "glibc": "2.41",
        "base_manifest_sha256": system["base_manifest_sha256"],
        "qemu_binary_sha256": qemu["report"]["binary"]["sha256"],
        "loader_sha256": "1b882eddacd494b060413a8aa4f0a4754ee3f84775e68cecbf8a86092b59cca6",
        "loader_path": "/usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1",
        "python_payload_manifest_sha256": manifest_sha,
        "system_lock_sha256": SYSTEM_SHA,
        "uid": 65532,
        "gid": 65532,
        "network": "none",
        "readonly_rootfs": True,
        "mounts": [
            {
                "target": "/opt/vision-runtime",
                "read_only": True,
                "native_execution": True,
                "source": None,
                "source_inode": None,
                "owner": "root:root",
                "directories": "0555",
                "files": "0444",
            },
            {"target": "/opt/aah/emulator/qemu-aarch64-static", "read_only": True, "source": None},
            {"target": "/work", "type": "tmpfs", "noexec": True, "size_bytes": 64 * 1024**2},
        ],
        "system_overlay": "PRESERVE_ORIGINAL_ROOTFS_PATHS_NO_FLATTENING",
        "materialized": False,
        "execution_authorized": False,
    }
    pydantic = next(p for p in packages if p["name"] == "pydantic")
    with zipfile.ZipFile(pydantic["source"]) as archive:
        locations = docstring_match_evidence(
            archive.read("pydantic/networks.py"), findings[0]["matches"]
        )
    if not all(row["inside_docstring"] for row in locations):
        raise ValueError("ARM64_CONTENT_CLASSIFICATION_REQUIRES_REVIEW")
    classified = {
        **old_review["review"],
        "classification": "FALSE_POSITIVE",
        "rationale": "All eleven exact matches are Python AST docstring examples; required runtime module retained. This classification grants no reuse or execution authority.",
    }
    content_review = {
        **old_review,
        "review": classified,
        "review_sha256": content_hash(classified),
        "docstring_evidence": locations,
        "environment": environment,
        "environment_sha256": content_hash(environment),
        "approval": None,
        "payload_manifest_sha256": manifest_sha,
        "status": "PENDING_EXACT_ARM64_CONTENT_APPROVAL",
    }
    save(output, "pydantic-arm64-content-review.pending.json", content_review)
    metadata_root = Path(
        "artifacts/phase17-r13-overnight-20261029/review-metadata-final-r2/execution"
    )
    for filename, digest in {
        "metadata-0.partial": "0584fba32e13e0ab8285fb16c27adea1ec03a73669c18702821094fd6ca86675",
        "metadata-1.partial": "be16b37b2f740f066ea93d35d56f04f94d63693e5a3eb421b052bf86fae75bcd",
    }.items():
        bind_file(metadata_root / filename, digest, inputs)
    freshness = {
        "status": "UNKNOWN_NO_SIGNED_EXPIRY",
        "accepted": False,
        "release_date": "2026-09-12T07:55:41Z",
        "valid_until": None,
        "observed_at": datetime.now(UTC).isoformat(),
        "inrelease_sha256": inputs[str(metadata_root / "metadata-0.partial")],
        "packages_sha256": inputs[str(metadata_root / "metadata-1.partial")],
        "environment_sha256": content_hash(environment),
        "required_decision": "Exact signed snapshot freshness risk acceptance or separately approved refreshed metadata",
        "signature_scope": "Reused approved R14B signature verification; missing expiry is not freshness proof",
    }
    signature_proof = recheck_metadata(pinned_plan())
    save(output, "signed-metadata-revalidation.json", signature_proof)
    gate = final_lock_gates(
        content_approved=False,
        freshness_accepted=False,
        mounts_verified=False,
        system_overlay_verified=False,
        python_resolved=reconciliation["status"] == "SATISFIABLE",
        runtime_rpath_approved=False,
    )
    final = {
        "protocol": "ARM64_FINAL_DEPENDENCY_BINDING_V1",
        **gate,
        "status": "BLOCKED_NOT_INSTALLABLE",
        "packages": packages,
        "python_package_count": 20,
        "system_package_count": 41,
        "system_static_lock_sha256": SYSTEM_SHA,
        "payload_manifest_sha256": manifest_sha,
        "python_reconciliation": resumed,
        "metadata_only_resolution": reconciliation,
        "freshness": freshness,
        "runtime_environment": environment,
        "content_findings": findings,
        "wheel_content_policy": policy,
        "pandas_projection": pandas_proof,
        "original_pandas_content_status": "BLOCKED_PRESERVED",
        "RPATH_approvals": "LLVM/OpenCV/Pillow historical static scope only; runtime approval required",
    }
    save(output, "arm64-final-dependency-lock.pending.json", final)
    save(output, "wheel-record-revalidation.json", records)
    save(output, "runtime-mount-contract.pending.json", environment)
    execution_root = Path(system["packages"][0]["static_report"]).parent
    restored = restore(execution_root)
    save(output, "previous-system-readonly-restore.json", restored)
    for path, digest in inputs.items():
        if sha(Path(path)) != digest:
            raise ValueError("ARM64_INPUT_CHANGED_AFTER_BINDING")
    save(
        output,
        "preservation.json",
        {
            "inputs": inputs,
            "preserved": True,
            "actual_network_Docker_QEMU_Agent_runs": 0,
            "artifacts_regenerated": 0,
            "uid": os.getuid(),
            "gid": os.getgid(),
        },
    )
    review = {
        "status": "BLOCKED_NOT_REQUESTED",
        "execution_authorized": False,
        "lock_path": str(output / "arm64-final-dependency-lock.pending.json"),
        "lock_sha256": sha(output / "arm64-final-dependency-lock.pending.json"),
        "blockers": gate["blockers"],
        "commands": [],
        "session_id": None,
        "candidate_budget": {
            "seconds": 8 * 3600,
            "abi_probes": 10,
            "agent_e2e": 5,
            "concurrency": 1,
            "cpu": 2,
            "ram_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
        },
        "activation_requirement": "Sealed actual payload/support/rootfs/QEMU identities, runtime RPATH and content/freshness decisions, exact implementation/command hashes and expiry before REQUESTED",
    }
    save(output, "execution-approval-request.json", review)
    return {
        "output": str(output),
        "files": len(inventory),
        "wheel_records": len(records),
        "lock_sha256": review["lock_sha256"],
        "review_sha256": sha(output / "execution-approval-request.json"),
        "blockers": gate["blockers"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare(parser.parse_args().output)))
