"""R16 virtual RootFS/trust closure. Never stage, install, mount or execute a runtime."""

import argparse
import hashlib
import json
import os
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.arm64_system_debs import pinned_plan, recheck_metadata
from scripts.prepare_arm64_final_lock import SYSTEM, SYSTEM_SHA, bind_file
from scripts.prepare_arm64_runtime import load_json
from scripts.verify_arm64_system_recovery import restore
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_runtime_trust import (
    exact_docstring_matches,
    join_virtual_rootfs,
    virtual_native_suppliers,
)
from adaptive_agent_harness.porting.wheel_policy import credential_matches, credential_scanner_hash
from adaptive_agent_harness.runtime.managed import implementation_hash

PREVIOUS = Path("artifacts/phase17-r15-final-arm64-lock-20261030/prepared-final-r7")
LOCK_SHA = "9b852e98643cd7e48d04f68c2ff875de4c4dd57a3f9d4e4c83e31d0096e6de0a"


def prepare(output: Path) -> dict:
    no_symlink_ancestors(output.absolute())
    if output.exists() or not output.absolute().is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_NEW_TRUST_OUTPUT_REQUIRED")
    inputs = {}
    lock_path = PREVIOUS / "arm64-final-dependency-lock.pending.json"
    bind_file(lock_path, LOCK_SHA, inputs)
    lock = load_json(lock_path, LOCK_SHA)
    manifest_path = PREVIOUS / "combined-python-payload-manifest.json"
    bind_file(manifest_path, lock["payload_manifest_sha256"], inputs)
    manifest = load_json(manifest_path, lock["payload_manifest_sha256"])
    system_path = SYSTEM / "arm64-system-static-artifact-lock.json"
    bind_file(system_path, SYSTEM_SHA, inputs)
    system = load_json(system_path, SYSTEM_SHA)
    old_review_path = Path(
        "artifacts/phase16-k-integrated-standalone-20261028/approval-final/execution-approval-request.json"
    )
    bind_file(
        old_review_path, "430ff650a5141a0e47b3bc71794734792a85ed7886958d1de2a5092890470693", inputs
    )
    old_scope = load_json(old_review_path)["scope"]
    original_path = Path(old_scope["original_manifest"])
    bind_file(
        original_path, "b2c12355c8d871081e0e8eaf1e40b8228b092118c27765baf44caff199adb384", inputs
    )
    original = load_json(original_path)
    agent_root = Path(old_scope["harness_package"]) / "agent"
    for member, digest in {
        **original["analysis"]["source"]["file_hashes"],
        **original["supplemental_files"],
    }.items():
        bind_file(Path(original["source_root"]) / member, digest, inputs)
        bind_file(agent_root / member, digest, inputs)
    avi = Path("artifacts/phase16-k-vision-standalone-20261028/prepared-r2/input/input.avi")
    input_identity = bind_file(
        avi, "e9fa7ef1a4c79fc54e2ebdcbf060961898e40fefd0b9d63eadebb7689a4d6234", inputs
    )
    for path, digest in load_json(PREVIOUS / "preservation.json")["inputs"].items():
        bind_file(Path(path), digest, inputs)
    execution = Path(system["packages"][0]["static_report"]).parent
    system_files = execution / "system-files-static.json"
    bind_file(execution / "receipt.json", system["receipt_sha256"], inputs)
    receipt = load_json(execution / "receipt.json", system["receipt_sha256"])
    bind_file(system_files, receipt["evidence_sha256"][system_files.name], inputs)
    system_entries = load_json(system_files)["entries"]
    virtual = join_virtual_rootfs(system_entries, manifest["files"], lock["packages"])
    roots = tuple(
        sorted(
            {"usr/local/bin/python3.12", "usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1"}
            | {
                "opt/vision-runtime/" + n["path"]
                for p in lock["packages"]
                for n in p["native_files"]
            }
        )
    )
    suppliers = virtual_native_suppliers(virtual["entries"], roots)
    # Verify each archive referenced by the joined inventory against its pinned lock identity.
    for package in lock["packages"]:
        bind_file(Path(package["source"]), package["artifact_sha256"], inputs)
    pydantic = next(p for p in lock["packages"] if p["name"] == "pydantic")
    content = load_json(PREVIOUS / "pydantic-arm64-content-review.pending.json")
    with zipfile.ZipFile(pydantic["source"]) as archive:
        raw = archive.read("pydantic/networks.py")
    matches = [
        m.model_dump(mode="json", exclude={"created_at", "schema_version"})
        for m in credential_matches(raw)
    ]
    old = [
        {k: v for k, v in m.items() if k not in {"created_at", "schema_version"}}
        for m in content["review"]["matches"]
    ]
    if (
        matches != old
        or content["review"]["distribution"] != pydantic["name"]
        or content["review"]["version"] != pydantic["version"]
        or content["review"]["wheel_sha256"] != pydantic["artifact_sha256"]
        or content["review"]["member"] != "pydantic/networks.py"
        or len(matches) != 11
        or hashlib.sha256(raw).hexdigest() != content["review"]["member_sha256"]
        or credential_scanner_hash() != content["review"]["scanner_sha256"]
    ):
        raise ValueError("ARM64_CONTENT_SUBJECT_CHANGED")
    docstrings = exact_docstring_matches(raw, matches)
    if not all(m["inside_docstring_token"] for m in docstrings):
        raise ValueError("ARM64_DOCSTRING_TOKEN_SCOPE_CHANGED")
    signature = recheck_metadata(pinned_plan())
    output.mkdir(mode=0o700, parents=True)
    save(output, "joined-rootfs.virtual.json", virtual)
    save(output, "native-supplier-join.json", suppliers)
    staging = {
        "execution_scope": "CPU_MOG2_HEADLESS_ONLY_NO_TK_GUI_SUPPORT",
        "MPLBACKEND": "Agg",
        "agent_display_argument": "--no-display",
        "rootfs_source": str((output / "future-staging/rootfs").absolute()),
        "payload_source": str((output / "future-staging/native-packages").absolute()),
        "qemu_source": str((output / "future-staging/qemu-aarch64-static").absolute()),
        "support_source": str((output / "future-staging/support").absolute()),
        "agent_source": str(agent_root),
        "agent_target": "/opt/agent",
        "agent_read_only": True,
        "agent_source_sha256": original["analysis"]["source"]["content_sha256"],
        "input_source": str(avi.absolute()),
        "input_target": "/work/input/input.avi",
        "input_read_only": True,
        "input_sha256": input_identity["sha256"],
        "input_bytes": input_identity["bytes"],
        "input_contract": {
            "width": 384,
            "height": 288,
            "fps": 30,
            "frames": 120,
            "scope": "Existing standalone AVI fixture, not Gazebo live input",
        },
        "output_target": "/work/results",
        "output_limit_bytes": 8 * 1024**2,
        "capture_limit_bytes": 8 * 1024**2,
        "sources_exist": False,
        "actual_source_inodes": None,
        "expected_host_owner": {"uid": os.getuid(), "gid": os.getgid()},
        "guest_user": {"uid": 65532, "gid": 65532},
        "rootfs": "read-only; original system library and symlink paths retained",
        "payload_target": "/opt/vision-runtime",
        "payload_read_only": True,
        "emulator_target": "/opt/aah/emulator/qemu-aarch64-static",
        "native_mount_noexec": False,
        "work": {
            "target": "/work",
            "type": "tmpfs",
            "noexec": True,
            "nosuid": True,
            "nodev": True,
            "size_bytes": 16 * 1024**2,
        },
        "storage_limit_bytes": 64 * 1024**2,
        "storage_policy": "Sealed input + work tmpfs + bounded capture <=64MiB; output is inside work, immutable runtime archives excluded",
        "storage_worst_case_bytes": input_identity["bytes"] + 24 * 1024**2,
        "system_library_path": "/opt/aah/system-libs",
        "system_library_path_contract": "Empty read-only directory; retain original RootFS system suppliers; never flatten LLVM here",
        "directory_mode": "0555",
        "package_file_mode": "0444",
        "qemu_mode": "0555",
        "native_RO_mounts_required": True,
        "actual_mount_verified": False,
        "cleanup": "Only new session-owned staging/container/descendants; preserve all input archives",
    }
    subject = {
        "protocol": "ARM64_RUNTIME_TRUST_SUBJECT_V1",
        "architecture": "aarch64",
        "python": "3.12.15",
        "glibc": "2.41",
        "network": "none",
        "source_python_lock_sha256": LOCK_SHA,
        "system_lock_sha256": SYSTEM_SHA,
        "base_manifest_sha256": lock["runtime_environment"]["base_manifest_sha256"],
        "loader_path": lock["runtime_environment"]["loader_path"],
        "loader_sha256": lock["runtime_environment"]["loader_sha256"],
        "qemu_sha256": lock["runtime_environment"]["qemu_binary_sha256"],
        "payload_manifest_sha256": lock["payload_manifest_sha256"],
        "joined_rootfs_manifest_sha256": sha(output / "joined-rootfs.virtual.json"),
        "mount_plan_sha256": content_hash(staging),
        "image_id": None,
        "image_state": "BASE_ARCHIVES_ONLY_NO_IMAGE_ASSEMBLY_OR_IMPORT",
        "implementation_sha256": implementation_hash(),
        "runtime_authorized": False,
        "agent_child_argv": [
            "/opt/aah/emulator/qemu-aarch64-static",
            "-L",
            "/",
            "/usr/local/bin/python3.12",
            *old_scope["agent_argv"][1:],
        ],
    }
    environment_sha = content_hash(subject)
    content.update(
        {
            "environment": subject,
            "environment_sha256": environment_sha,
            "mount_contract": staging,
            "exact_docstring_token_evidence": docstrings,
            "approval": None,
            "status": "PENDING_EXACT_ARM64_ENVIRONMENT_APPROVAL",
        }
    )
    save(output, "pydantic-content-review.pending.json", content)
    release = signature["release_proof"]
    freshness = {
        "status": signature["freshness"],
        "accepted": False,
        "signature_verified": release["signature_verified"],
        "fingerprint": release["fingerprint"],
        "signer_fingerprint": release["signer_fingerprint"],
        "keyring_sha256": release["keyring_sha256"],
        "InRelease_sha256": release["inrelease_sha256"],
        "Packages_xz_sha256": signature["index_sha256"],
        "Packages_decoded_sha256": signature["decoded_sha256"],
        "release_date": release["release"]["Date"],
        "suite": release["release"]["Suite"],
        "component": "main",
        "architecture": "arm64",
        "valid_until": release["release"].get("Valid-Until"),
        "environment_sha256": environment_sha,
        "proposed_acceptance_scope": "One exact 41-DEB signed-snapshot DEV_TEST reproducibility trial, not repository currency",
        "maximum_session_seconds": 28800,
        "approval": None,
        "must_reject": [
            "different key/digest/date/environment",
            "extra package selection",
            "runtime networking",
            "host APT changes",
            "missing exact user grant/expiry",
        ],
        "freshness_verified": False,
    }
    save(output, "freshness-acceptance-review.pending.json", freshness)
    rpath = load_json(PREVIOUS / "runtime-search-path-review.pending.json")
    expected_paths = {
        (p["name"], n["path"]): (p["artifact_sha256"], n)
        for p in lock["packages"]
        for n in p["native_files"]
        if n["elf"].get("rpath") or n["elf"].get("runpath")
    }
    seen = set()
    for row in rpath["wheel_search_paths"]:
        key = (row["package"], row["member"])
        if key in seen or key not in expected_paths:
            raise ValueError("ARM64_RPATH_SUBJECT_SET")
        seen.add(key)
        artifact_sha, native = expected_paths[key]
        if (
            row["artifact_sha256"] != artifact_sha
            or row["sha256"] != native["sha256"]
            or row["DT_RPATH"] != native["elf"].get("rpath", [])
            or row["DT_RUNPATH"] != native["elf"].get("runpath", [])
            or row["DT_NEEDED"] != native["elf"]["needed"]
            or row["planned_target"] != "/opt/vision-runtime/" + native["path"]
        ):
            raise ValueError("ARM64_RPATH_SUBJECT_CHANGED")
    if seen != set(expected_paths) or rpath["LLVM"] != system["LLVM_scoped_static_approval"]:
        raise ValueError("ARM64_RPATH_STATIC_APPROVAL_CHANGED")
    exception_subjects = [
        row
        for row in rpath["wheel_search_paths"]
        if row["package"] in {"opencv-contrib-python", "pillow"} and row["DT_RPATH"] == ["$ORIGIN"]
    ]
    if (
        sum(row["package"] == "opencv-contrib-python" for row in exception_subjects) != 5
        or sum(row["package"] == "pillow" for row in exception_subjects) != 8
    ):
        raise ValueError("ARM64_EXACT_RUNTIME_RPATH_EXCEPTION_COUNT")
    rpath.update(
        {
            "environment_sha256": environment_sha,
            "mount_plan_sha256": content_hash(staging),
            "joined_rootfs_sha256": subject["joined_rootfs_manifest_sha256"],
            "approval": None,
            "limited_exception_subjects": exception_subjects,
            "LLVM_limited_exception_subject": system["LLVM_scoped_static_approval"],
            "limited_exception_count": 14,
            "all_search_path_count": len(rpath["wheel_search_paths"]) + 1,
            "loader_semantics": {
                "DT_RPATH": "When no DT_RUNPATH, legacy search precedes LD_LIBRARY_PATH and can inherit ancestor RPATH",
                "DT_RUNPATH": "After LD_LIBRARY_PATH for direct DT_NEEDED only; not inherited by grandchildren",
                "assessment": "Catalog and planned direct search only; ld.so behavior remains unexecuted",
            },
        }
    )
    save(output, "runtime-rpath-review.pending.json", rpath)
    save(output, "mount-contract.pending.json", staging)
    save(output, "runtime-trust-subject.json", subject)
    blockers = [
        "EXACT_ARM64_PYDANTIC_APPROVAL_REQUIRED",
        "SIGNED_SNAPSHOT_ACCEPTANCE_REQUIRED",
        "RUNTIME_RPATH_APPROVAL_REQUIRED",
        "ROOTFS_PAYLOAD_QEMU_SUPPORT_NOT_STAGED",
        "DERIVED_IMAGE_ID_UNBOUND",
        "ACTUAL_MOUNT_UID_GID_INODE_NOEXEC_UNOBSERVED",
    ]
    if suppliers["required_missing_suppliers"]:
        blockers.append("NATIVE_SUPPLIER_CATALOG_GAPS")
    if suppliers["required_unparsed_native_objects"]:
        blockers.append("REQUIRED_NATIVE_STATIC_UNKNOWN")
    final = {
        "protocol": "ARM64_FINAL_LOCK_TRUST_BINDING_V1",
        "status": "BLOCKED_NOT_INSTALLABLE",
        "source_lock_sha256": LOCK_SHA,
        "subject": subject,
        "environment_sha256": environment_sha,
        "blockers": blockers,
        "dependency_lock_verified": False,
        "runtime_verified": False,
        "content_review_sha256": sha(output / "pydantic-content-review.pending.json"),
        "freshness_review_sha256": sha(output / "freshness-acceptance-review.pending.json"),
        "rpath_review_sha256": sha(output / "runtime-rpath-review.pending.json"),
    }
    save(output, "arm64-final-lock.pending.json", final)
    now = datetime.now(UTC)
    review = {
        "status": "BLOCKED_NOT_REQUESTED",
        "environment_sha256": environment_sha,
        "final_lock_sha256": sha(output / "arm64-final-lock.pending.json"),
        "reviewed_inputs": inputs,
        "implementation_sha256": implementation_hash(),
        "script_sha256": sha(Path(__file__)),
        "source_sha256": {
            str(p): sha(p)
            for p in (
                Path(__file__),
                Path("scripts/arm64_system_debs.py"),
                Path("scripts/prepare_arm64_final_lock.py"),
                Path("scripts/prepare_arm64_runtime.py"),
                Path("scripts/verify_arm64_system_recovery.py"),
                Path("scripts/vision_dependency_metadata.py"),
                Path("scripts/run_vision_integrated_review.py"),
                Path("AGENTS.md"),
                Path(sys.executable).resolve(),
                Path("/usr/bin/gpgv"),
            )
        },
        "content_review_sha256": final["content_review_sha256"],
        "freshness_review_sha256": final["freshness_review_sha256"],
        "rpath_review_sha256": final["rpath_review_sha256"],
        "blockers": blockers,
        "commands": [],
        "session_id": None,
        "expires_at": None,
        "prepared_at": now.isoformat(),
        "candidate_approval_expiry_utc": (now + timedelta(hours=24)).isoformat(),
        "proposed_budget": {
            "seconds": 28800,
            "abi_probes": 10,
            "agent_e2e": 5,
            "concurrency": 1,
            "cpu": 2,
            "ram_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
            "container_seconds": 180,
            "agent_process_seconds": 120,
        },
        "runner": "scripts/run_vision_integrated_review.py",
        "proposed_resource_guard": DevTestBuildKitWatchdogPolicy().model_dump(mode="json"),
        "protection_actions": "OOM/PSI/Audit/cleanup/ownership/integrity/budget failure => HALT; never reopen old session",
        "child_execution": "Existing QemuPythonBinding/MeasuredChild/Scheduler SIGTERM; no global binfmt",
        "activation": "Requires separately authorized staging/image assembly, actual sources/support/image identity, then exact bounded commands and external grants; no automatic promotion",
        "execution_authorized": False,
    }
    save(output, "execution-approval-request.json", review)
    save(output, "prior-system-readonly-restore.json", restore(execution))
    for path, digest in inputs.items():
        if sha(Path(path)) != digest:
            raise ValueError("ARM64_TRUST_INPUT_CHANGED")
    save(
        output,
        "preservation.json",
        {"inputs": inputs, "preserved": True, "downloads_installs_Docker_QEMU_Agent_sessions": 0},
    )
    return {
        "environment_sha256": environment_sha,
        "final_lock_sha256": review["final_lock_sha256"],
        "review_sha256": sha(output / "execution-approval-request.json"),
        "native_objects": suppliers["native_objects"],
        "edges": len(suppliers["edges"]),
        "missing_catalog_suppliers": len(suppliers["missing_catalog_suppliers"]),
        "required_missing_suppliers": len(suppliers["required_missing_suppliers"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare(parser.parse_args().output)))
