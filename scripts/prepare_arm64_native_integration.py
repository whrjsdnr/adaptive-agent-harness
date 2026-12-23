"""R11 offline integration: reuse sealed evidence; never start foreign code or Docker."""

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

from scripts.arm64_foundation_acquisition import restore
from scripts.prepare_arm64_foundation import LOCK_SHA, R8, restore_existing
from scripts.prepare_arm64_runtime import SOURCE, SOURCE_INDEX_SHA, load_json, verify_snapshot
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.arm64_closure import (
    native_base_inventory,
    native_root_requirements,
)
from adaptive_agent_harness.porting.arm64_readiness import emulation_preparation_observation
from adaptive_agent_harness.porting.vision_packaging import verify_pandas_runtime_payload
from adaptive_agent_harness.porting.wheel_policy import credential_matches, credential_scanner_hash

R10 = Path("artifacts/phase17-r10-base-qemu-acquisition-20261029/review-final-r2")
INDEX_SHA = "714e059fcc9906e5f77e5dc935f3ce2f1c87748790cfb96fb88cef389decbaa7"


def host_supplier_hints(sonames: list[str], sources: dict) -> dict:
    """Installed amd64 file lists are search hints, never target Artifact provenance."""
    root = Path("/var/lib/dpkg/info")
    found = {name: [] for name in sonames}
    for path in sorted(root.glob("*:amd64.list")):
        raw, _ = read_regular(root, path.name, 8 * 1024**2, reject_hardlinks=True)
        matches = [(line, Path(line).name) for line in raw.decode().splitlines()]
        selected = [(line, name) for line, name in matches if name in found]
        if selected:
            sources[str(path)] = hashlib.sha256(raw).hexdigest()
            for line, name in selected:
                found[name].append(
                    {
                        "host_package": path.name.removesuffix(".list"),
                        "host_listed_path": line,
                        "source_list_sha256": sources[str(path)],
                        "target_provider_verified": False,
                        "scope": "HOST_AMD64_UBUNTU_HINT_NOT_DEBIAN_ARM64_ARTIFACT",
                    }
                )
    return found


def prepare(output: Path) -> dict:
    output = output.absolute()
    no_symlink_ancestors(output)
    if output.exists() or not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_R11_NEW_OUTPUT_REQUIRED")
    index_path = R10 / "post-live-diagnostics/offline-evidence-index.json"
    index = load_json(index_path, INDEX_SHA)
    sources = {str(index_path): INDEX_SHA}
    for group in ("artifacts", "evidence", "preserved_original_records"):
        for name, expected in index[group].items():
            no_symlink_ancestors(Path(name).absolute())
            if sha(Path(name)) != expected:
                raise ValueError("ARM64_R11_PRIOR_EVIDENCE_CHANGED:" + name)
            sources[name] = expected
    base_restore = restore(R10 / "execution")
    prior_restore = restore_existing()
    snapshot = verify_snapshot(SOURCE, SOURCE_INDEX_SHA)
    base_path = R10 / "execution/base-static-report.json"
    receipt = load_json(R10 / "execution/receipt.json")
    base = load_json(base_path, receipt["evidence_sha256"][base_path.name])
    sources[str(base_path)] = sha(base_path)
    for report in snapshot["reports"]:
        path = Path(report["artifact_source_path"])
        if sha(path) != report["artifact"]["sha256"]:
            raise ValueError("ARM64_R11_WHEEL_CHANGED")
        sources[str(path)] = report["artifact"]["sha256"]
    lock = load_json(R8 / "arm64-dependency-lock.pending.json", LOCK_SHA)
    sources[str(R8 / "arm64-dependency-lock.pending.json")] = LOCK_SHA
    for package in lock["packages"]:
        path = Path(package["source"])
        if sha(path) != package["artifact_sha256"]:
            raise ValueError("ARM64_R11_PACKAGE_SOURCE_CHANGED:" + package["name"])
        sources[str(path)] = package["artifact_sha256"]
    pandas = next(r for r in snapshot["reports"] if r["artifact"]["name"] == "pandas")
    projection = pandas["projection_scope"]
    for item in projection["source_files"]:
        path = Path(item["path"])
        if sha(path) != item["sha256"]:
            raise ValueError("ARM64_R11_PANDAS_PROJECTION_CHANGED")
        sources[str(path)] = item["sha256"]
    pandas_root = Path(projection["source_files"][0]["path"]).parent
    pandas_proof = verify_pandas_runtime_payload(pandas_root, projection["manifest_sha256"])
    inventory = native_base_inventory(tuple(snapshot["reports"]), base["entries"])
    cv2_requirements = native_root_requirements(
        inventory, (("opencv-contrib-python", "cv2/cv2.abi3.so"),)
    )
    loader = load_json(R10 / "post-live-diagnostics/base-loader-static-analysis.json")
    qemu = load_json(R10 / "post-live-diagnostics/qemu-offline-recovery-verified.json")
    pending_content = load_json(R8 / "pydantic-content-review.pending.json")
    pydantic = next(p for p in lock["packages"] if p["name"] == "pydantic")
    wheel = Path(pydantic["source"])
    if sha(wheel) != pydantic["artifact_sha256"]:
        raise ValueError("ARM64_R11_PYDANTIC_WHEEL_CHANGED")
    sources[str(wheel)] = pydantic["artifact_sha256"]
    review = pending_content["reviews"][0]["review"]
    with zipfile.ZipFile(wheel) as archive:
        body = archive.read(review["member"])
    matches = credential_matches(body)
    keys = ("rule_id", "start", "end", "line", "matched_sha256")
    if (
        hashlib.sha256(body).hexdigest() != review["member_sha256"]
        or credential_scanner_hash() != review["scanner_sha256"]
        or [{k: m.model_dump()[k] for k in keys} for m in matches]
        != [{k: m[k] for k in keys} for m in review["matches"]]
    ):
        raise ValueError("ARM64_R11_PYDANTIC_CONTENT_BINDING_CHANGED")
    digest = "sha256:" + sources[str((R10 / "execution/manifest").absolute())]
    native_files = [
        {
            "package": r["artifact"]["name"],
            "artifact_sha256": r["artifact"]["sha256"],
            "source_member": n["path"],
            "target": "/opt/aah/packages/" + n["path"],
            "sha256": n["sha256"],
            "file_mode": "0444",
            "read_only": True,
            "noexec": False,
            "mount_approval": "REQUIRED",
        }
        for r in snapshot["reports"]
        for n in r["native_files"]
    ]
    mount = {
        "status": "DRAFT_NOT_MATERIALIZED_OR_APPROVED",
        "base_manifest_digest": digest,
        "rootfs": {"read_only": True, "source": "VERIFIED_OCI_LAYERS_NOT_EXTRACTED"},
        "uid": 65532,
        "gid": 65532,
        "work": {"target": "/work", "noexec": True, "maximum_bytes": 64 * 1024**2},
        "packages": {"target": "/opt/aah/packages", "read_only": True, "noexec": True},
        "native_overlays": native_files,
        "emulator": {
            "source_deb": str(R10 / "execution/qemu.deb"),
            "member": "usr/bin/qemu-aarch64-static",
            "sha256": qemu["report"]["binary"]["sha256"],
            "read_only": True,
            "file_mode": "0555",
            "materialized": False,
        },
        "agent_and_input": {"read_only": True, "noexec": True},
        "temporary_files": {"target": "/tmp", "noexec": True, "maximum_bytes": None},
        "host_sources_inodes_traverse_mountinfo": "UNBOUND_REQUIRES_STAGING_APPROVAL",
        "global_binfmt_changes": False,
    }
    content = {
        "review": review,
        "rechecked_matches": len(matches),
        "environment": {
            "base_manifest_digest": digest,
            "architecture": "aarch64",
            "python": "3.12.15",
            "uid": 65532,
            "gid": 65532,
            "member_target": "/opt/aah/packages/pydantic/networks.py",
            "purpose": "UNMODIFIED_MOG2_QEMU_STANDALONE_ABI_AND_AVI",
        },
        "status": "BLOCKED_EXACT_ARM64_RUNTIME_CONTENT_APPROVAL_REQUIRED",
        "approval": None,
        "x86_approval_inherited": False,
    }
    # Names, versions, URLs and hashes cannot be invented from an amd64 APT cache.
    supplier_hints = host_supplier_hints(inventory["missing_sonames"], sources)
    missing = [
        {
            "soname": name,
            "consumers": [r for r in inventory["dependencies"] if r["needed"] == name],
            "provider_package": None,
            "host_supplier_hints_not_target_evidence": supplier_hints[name],
            "required_architecture": "arm64",
            "required_distribution": "Debian 13 trixie compatible with bound Base",
            "official_url": None,
            "package_version": None,
            "sha256": None,
            "bytes": None,
            "symbol_versions": "UNKNOWN",
            "status": "PROVIDER_METADATA_AND_ACTUAL_ARM64_FILES_REQUIRED",
        }
        for name in inventory["missing_sonames"]
    ]
    blockers = [
        "MISSING_SYSTEM_SONAME_PROVIDERS:" + ",".join(inventory["missing_sonames"]),
        "GLIBC_GLIBCXX_SYMBOL_VERSIONS_AND_NUMPY_IMPORT_NOT_RUN",
        "PYDANTIC_11_ARM64_CONTENT_APPROVAL_REQUIRED",
        "RPATH_STATIC_APPROVAL_NOT_RUNTIME_SEARCH_PATH_APPROVAL",
        "HOST_QEMU_AND_GUEST_ROOTFS_NOT_MATERIALIZED_OR_MOUNT_APPROVED",
        "FOREIGN_SUBPROCESS_REQUIRES_EXPLICIT_HOST_QEMU_DISPATCH",
        "EXACT_RUNTIME_COMMANDS_TIMEOUTS_WATCHDOG_AND_FRESH_SESSION_UNBOUND",
    ]
    output.mkdir(parents=True, mode=0o700)
    save(output, "existing-read-only-restore.json", {"R10": base_restore, "R8_R6C": prior_restore})
    save(output, "native-provider-inventory.json", inventory)
    save(output, "opencv-linked-root-requirements.json", cv2_requirements)
    save(output, "pandas-projection-recheck.json", pandas_proof)
    save(output, "missing-library-acquisition.pending.json", {"libraries": missing})
    save(output, "mount-contract.pending.json", mount)
    save(output, "pydantic-content.pending.json", content)
    save(output, "runtime-observation.json", emulation_preparation_observation())
    stages = {
        "status": "BLOCKED_NOT_EXECUTABLE",
        "proposed_sequence": [
            "QEMU_HOST_BINARY_AND_EXACT_ARM64_LOADER",
            "PYTHON_3_12_15_AND_GLIBC_LIBSTDCXX",
            "NUMPY_OPENCV_PANDAS_MATPLOTLIB_PYDANTIC_CORE_IMPORTS_INDEPENDENT_RECORDS",
            "FFMPEG_AVI_384_288_30FPS_120_FRAMES_PIXEL_AND_SCHEMA_VALIDATION",
            "STRICT_DEPENDENCIES_THEN_ORIGINAL_MOG2_VIA_HOST_QEMU_DISPATCH",
            "COLLECTOR_SQLITE_SEPARATE_PROCESS_RESTORE_STOP_DRAIN_CLEANUP",
        ],
        "reuse": [
            "Generated Harness and original Agent unchanged",
            "vision_standalone_guest independent step records and strict pins",
            "existing Host reservations, Runtime runner, Collector and PersistentAttemptAudit",
        ],
        "foreign_exec_boundary": {
            "existing_call": "vision_standalone_guest.agent subprocess.Popen(plan['agent_argv'])",
            "problem": "QEMU parent does not emulate a guest execve automatically without binfmt",
            "selected_direction": "HOST_SUPERVISOR_EXPLICIT_QEMU_FOR_EACH_GUEST_PYTHON_PROCESS",
            "implemented_runtime_dispatch": False,
            "agent_source_change": False,
        },
        "commands": [],
        "proposed_budget": {"seconds": 28800, "ABI": 10, "Agent": 5, "concurrency": 1},
        "proposed_resources": {"cpu": 2, "ram_bytes": 3 * 1024**3, "pids": 128, "network": "none"},
        "active_session": None,
        "blockers": blockers,
        "loader_static_evidence": loader,
        "runtime_verified": False,
        "execution_authority": False,
    }
    save(output, "runtime-integration.pending.json", stages)
    save(
        output,
        "arm64-dependency-lock.pending.json",
        {
            "source_lock_sha256": LOCK_SHA,
            "packages": lock["packages"],
            "resolver": lock["resolver"],
            "base_manifest_digest": digest,
            "python": loader["python_version_from_header"],
            "native_inventory_sha256": sha(output / "native-provider-inventory.json"),
            "blockers": blockers,
            "status": "STATIC_PACKAGE_EVIDENCE_BOUND_RUNTIME_LOCK_BLOCKED",
            "dependency_lock_verified": False,
            "runtime_verified": False,
        },
    )
    for path in (
        R10 / "execution/ledger.json",
        R10 / "execution/receipt.json",
        R10 / "execution/audit.sqlite3",
    ):
        sources[str(path)] = sha(path)
    save(output, "preserved-source-hashes.json", sources)
    bound = {str(p): sha(p) for p in output.iterdir() if p.is_file()}
    implementation = [
        "AGENTS.md",
        "docs/PHASE17_R11_NATIVE_INTEGRATION.md",
        "src/adaptive_agent_harness/porting/arm64_closure.py",
        "scripts/prepare_arm64_native_integration.py",
        "tests/unit/test_arm64_native_inventory.py",
    ]
    bound.update({p: sha(Path(p)) for p in implementation})
    save(
        output,
        "execution-approval-request.json",
        {
            "status": "BLOCKED_NOT_REQUESTED",
            "purpose": "ARM64_NATIVE_RUNTIME_INTEGRATION_PENDING_PROVIDER_AND_DISPATCH_BINDINGS",
            "bound_files": bound,
            "blockers": blockers,
            "proposed_budget": stages["proposed_budget"],
            "proposed_resources": stages["proposed_resources"],
            "approved_actions": [],
            "commands": [],
            "session_id": None,
            "expires_at": None,
            "execution_authority": False,
        },
    )
    return {
        "output": str(output),
        "missing_sonames": inventory["missing_sonames"],
        "runtime_runs": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(prepare(parser.parse_args().output), indent=2))
