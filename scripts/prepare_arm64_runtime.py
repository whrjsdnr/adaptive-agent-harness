"""R7 offline lock/runtime preparation. Never download, invoke Docker/QEMU or import payloads."""

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

from packaging.utils import parse_wheel_filename
from scripts.prepare_arm64_porting import LOCK, LOCK_SHA, PRIOR
from scripts.vision_dependency_metadata import save, sha
from scripts.vision_wheel_acquisition import inspect, restore

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.profiles import TargetProfile
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.arm64_readiness import emulation_preparation_observation
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.vision_bindings import bind_local_record, verify_static_lock
from adaptive_agent_harness.porting.wheel_policy import credential_matches
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

SOURCE = Path("artifacts/phase17-r6c-pillow-recovery-20261029/review-final")
SOURCE_INDEX_SHA = "fb233d5a46eba4d1816b5c9c027fd48260d4e14a6a5255714453fc570158d116"
BINDINGS = LOCK.parent
PROVENANCE = Path("artifacts/phase16-j-vision-packaging-20261028/wheel-provenance.json")
LOCAL_SITE = Path(
    "/home/geonug/kdt-linux/team_project/team_project/.venv/lib/python3.10/site-packages"
)


def load_json(path: Path, expected: str | None = None) -> dict:
    raw, _ = read_regular(path.absolute().parent, path.name, 64 * 1024**2, reject_hardlinks=True)
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("ARM64_PREPARATION_INPUT_CHANGED")
    return json.loads(raw)


def verify_snapshot(root: Path, digest: str) -> dict:
    """Restore evidence only; never consume old sessions as new authority."""
    index = load_json(root / "live-final-report.json", digest)
    for relative, expected in index["evidence_sha256"].items():
        name = Path(relative)
        if name.is_absolute() or ".." in name.parts:
            raise ValueError("ARM64_SNAPSHOT_PATH")
        no_symlink_ancestors(root / name)
        if sha(root / name) != expected:
            raise ValueError("ARM64_SNAPSHOT_EVIDENCE_CHANGED")
    proof = restore(root / "execution")
    report = load_json(root / "execution/final-report.json")
    if report["status"] != "COMPLETED_WHEEL_STATIC_AUDIT_ONLY" or not proof["verified"]:
        raise ValueError("ARM64_SNAPSHOT_NOT_COMPLETE")
    receipt = load_json(root / "execution/receipt.json")
    paths = {row["artifact"]["name"]: row["path"] for row in receipt["reused_artifacts"]}
    paths.update(
        {
            row["name"]: str((root / "execution" / n).absolute())
            for n, row in receipt["artifacts"].items()
        }
    )
    reports = [
        {**r, "artifact_source_path": paths[r["artifact"]["name"]]} for r in report["reports"]
    ]
    return {"index": index, "restore": proof, "reports": reports}


def verify_virtual_binding(binding: dict, entries: dict, checked: dict) -> None:
    """Recheck the existing virtual inventory; no claim of newly materialized source bytes."""
    for name, item in binding["files"].items():
        actual, prior = entries.get(name, {}), checked.get(name, {})
        if (
            item.get("elf")
            or actual.get("kind") != "regular"
            or item["sha256"] != actual.get("sha256")
            or item["bytes"] != actual.get("size")
            or item["sha256"] != prior.get("sha256")
            or item["bytes"] != prior.get("bytes")
        ):
            raise ValueError("ARM64_PURE_VIRTUAL_BINDING_CHANGED")
    if not binding["files"]:
        raise ValueError("ARM64_EMPTY_SOURCE_BINDING")


def pure_wheel(path: Path, row: dict, provenance: dict) -> tuple[dict, dict]:
    """Reuse the unchanged Wheel inspector; reject native/platform-specific 'pure' claims."""
    tags = parse_wheel_filename(path.name)[3]
    if not tags or any(t.platform != "any" or t.abi != "none" for t in tags):
        raise ValueError("ARM64_PURE_WHEEL_TAG_REQUIRED")
    report = inspect(path.parent, row)
    if report["native_files"]:
        raise ValueError("ARM64_PURE_WHEEL_HAS_NATIVE")
    artifact = report["artifact"]
    binding = {
        "name": artifact["name"],
        "version": artifact["version"],
        "architecture": "pure_python",
        "artifact_sha256": artifact["sha256"],
        "digest_kind": "WHEEL_SHA256",
        "requires_python": report["requires_python"],
        "requirements": report["requirements"],
        "supplier": "HISTORICAL_PYPI_RECEIPT"
        if provenance["previous_acquisition_evidence"]
        else "LOCAL_PROVENANCE_UNCONFIRMED",
        "source": str(path),
        "metadata_sha256": artifact["metadata_sha256"],
        "content_policy": "PASS_STATIC" if report["static_artifact_verified"] else "BLOCKED",
        "static_scope": "PURE_WHEEL_RECORD_CONTENT_SCAN_NO_RUNTIME_AUTHORITY",
        "wheel_tags": sorted(map(str, tags)),
        "source_provenance": provenance,
    }
    return binding, report


def prepare_runtime(root: Path) -> dict:
    root = root.absolute()
    no_symlink_ancestors(root)
    if root.resolve() != root or not root.is_relative_to(Path.cwd() / "artifacts") or root.exists():
        raise ValueError("ARM64_NEW_ARTIFACT_OUTPUT_REQUIRED")
    snapshot = verify_snapshot(SOURCE, SOURCE_INDEX_SHA)
    verify_static_lock(LOCK, LOCK_SHA)
    lock = load_json(LOCK)
    source_files = {str(LOCK): LOCK_SHA, str(SOURCE / "live-final-report.json"): SOURCE_INDEX_SHA}
    source_files.update(
        {r["artifact_source_path"]: r["artifact"]["sha256"] for r in snapshot["reports"]}
    )
    root.mkdir(parents=True, mode=0o700)
    save(root, "acquisition-read-only-restore.json", snapshot["restore"])
    pure, pure_reports, content_review = [], [], []
    for provenance in load_json(PROVENANCE)["wheels"]:
        if provenance["name"] == "pydantic-core":
            continue  # The ARM64 replacement is already in the nine verified native reports.
        path = Path(provenance["path"])
        row = {k: provenance[k] for k in ("name", "version", "sha256", "size_bytes")}
        row["filename"] = path.name
        for receipt in provenance["previous_acquisition_evidence"]:
            load_json(Path(receipt["path"]), receipt["sha256"])
            source_files[receipt["path"]] = receipt["sha256"]
        binding, report = pure_wheel(path, row, provenance)
        pure.append(binding)
        pure_reports.append(report)
        save(root, provenance["name"] + "-wheel-static.json", report)
        source_files[str(path)] = row["sha256"]
        if report["policy_findings"]:
            with regular_file(path.parent, path.name) as stream, zipfile.ZipFile(stream) as archive:
                for finding in report["policy_findings"]:
                    prefix = "CONTENT_POLICY_REJECTED:"
                    if finding.startswith(prefix):
                        name = finding[len(prefix) :]
                        body = archive.read(name)
                        content_review.append(
                            {
                                "package": provenance["name"],
                                "wheel_sha256": row["sha256"],
                                "member": name,
                                "member_sha256": hashlib.sha256(body).hexdigest(),
                                "matches": [
                                    m.model_dump(mode="json") for m in credential_matches(body)
                                ],
                                "environment": "ARM64_CPYTHON312_RUNTIME_NOT_YET_BOUND",
                                "approval": "REQUIRED_NOT_INHERITED",
                                "content_policy": "BLOCKED",
                            }
                        )
    image = load_json(BINDINGS / "selected-image-bindings.json")
    index_path = Path("artifacts/phase16-i-load-bypass-20261028/virtual-rootfs/rootfs-index.json")
    entries = load_json(index_path, image["index_sha256"])["entries"]
    source_files[str(index_path)] = image["index_sha256"]
    source_files[str(BINDINGS / "selected-image-bindings.json")] = sha(
        BINDINGS / "selected-image-bindings.json"
    )
    candidates = [
        p
        for p in lock["packages"]
        if p["architecture"] == "pure_python" and p["name"] != "packaging"
    ]
    candidates.append(
        {"name": "six", "binding_path": lock["supplemental_Debian_six_binding"]["path"]}
    )
    for item in candidates:
        path = Path(item["binding_path"])
        old = load_json(path)
        source_files[str(path)] = sha(path)
        if old["kind"] == "LOCAL_RECORD_SUBSET":
            info = next(
                n.rsplit("/", 1)[0] for n in old["files"] if n.endswith(".dist-info/METADATA")
            )
            binding = bind_local_record(LOCAL_SITE, info)
            if any(
                binding["files"].get(n, {}).get("sha256") != row["sha256"]
                for n, row in old["files"].items()
            ) or set(binding["files"]) != set(old["files"]):
                raise ValueError("ARM64_LOCAL_SUBSET_CHANGED")
            source = str(LOCAL_SITE)
            static_scope = "CURRENT_READONLY_LOCAL_RECORD_SUBSET_NOT_WHOLE_VENV"
        else:
            verify_virtual_binding(old, entries, image["checked"])
            binding, source = old, str(path)
            static_scope = "HISTORICAL_OCI_INVENTORY_NOT_NEW_TARGET_BYTES"
        save(root, item["name"] + "-source-binding.json", binding)
        pure.append(
            {
                "name": binding["name"],
                "version": binding["version"],
                "architecture": "pure_python",
                "artifact_sha256": content_hash(binding),
                "digest_kind": "FILE_INVENTORY_MANIFEST_SHA256",
                "requires_python": binding["requires_python"],
                "requirements": binding["requirements"],
                "supplier": binding.get("dpkg_package", {}).get(
                    "Maintainer", "HISTORICAL_SOURCE_BINDING"
                ),
                "source": source,
                "metadata_sha256": binding["metadata_sha256"],
                "files": binding["files"],
                "content_policy": "BLOCKED" if binding.get("content_findings") else "PASS_STATIC",
                "static_scope": static_scope,
                "source_provenance": {
                    "binding": str(path),
                    "binding_sha256": sha(path),
                    "RECORD_sha256": binding.get("RECORD_sha256"),
                    "dpkg": binding.get("dpkg_package"),
                    "publisher_authentication": binding.get(
                        "publisher_authentication", "HISTORICAL_OCI_INVENTORY"
                    ),
                },
            }
        )
    observation = emulation_preparation_observation()
    proof_path = Path(
        "artifacts/phase16-i-docker-load-recovery-20261028/archive-verification/archive-graph-proof.json"
    )
    proof = load_json(proof_path, image["proof_sha256"])
    source_files[str(proof_path)] = image["proof_sha256"]
    observation["cached_OCI_proof"] = {
        "proof_sha256": image["proof_sha256"],
        "archive_sha256": proof["sha256"],
        "architecture": proof["config"]["architecture"],
        "source_image_id": proof["source_image_id"],
        "usable_as_ARM64_base": False,
        "scope": "EXISTING_X86_ARCHIVE_PROOF_NOT_LIVE_DOCKER_IMAGE_INVENTORY",
    }
    manager = PortingManager()
    pending = manager.prepare_arm64_dependency_lock(
        tuple(snapshot["reports"]), tuple(pure), observation, pure_reports=tuple(pure_reports)
    )
    with SQLiteHarnessStateStore((PRIOR / "state.sqlite").absolute(), read_only=True) as store:
        state = store.load()
    verify_agent(state.agent)
    target = TargetProfile.model_validate(load_json(PRIOR / "hardware-profile.json")["target"])
    harness = manager.plan_arm64_runtime(
        state.agent.analysis,
        target,
        lock_path=LOCK,
        lock_sha256=LOCK_SHA,
        hardware_profile=PRIOR / "hardware-profile.json",
    )
    harness.update(acquired_target_lock=pending, acquisition_snapshot_sha256=SOURCE_INDEX_SHA)
    save(root, "arm64-dependency-lock.pending.json", pending)
    save(root, "arm64-harness-manifest.pending.json", harness)
    save(root, "runtime-observation.json", observation)
    save(
        root,
        "content-reuse-review.pending.json",
        {
            "scope": "NO_RUNTIME_REUSE_GRANTED",
            "blocked_content": content_review,
            "all_pure_bindings": pure,
            "pandas": next(
                r["projection_scope"] for r in snapshot["reports"] if r.get("projection_scope")
            ),
        },
    )
    for n in (PROVENANCE, PRIOR / "hardware-profile.json", PRIOR / "state.sqlite"):
        source_files[str(n)] = sha(n)
    for name, digest in source_files.items():
        if sha(Path(name)) != digest:
            raise ValueError("ARM64_PREPARATION_SOURCE_CHANGED")
    save(
        root,
        "input-preservation.json",
        {
            "source_files": source_files,
            "all_unchanged": True,
            "actual_network_Docker_QEMU_Agent_runs": 0,
        },
    )
    # This is deliberately not a runnable approval. Missing executable identity
    # cannot be filled by an unpinned image tag, a host loader or an old grant.
    review_root = root / "review-pending"
    review_root.mkdir(mode=0o700)
    implementation = [
        Path(__file__),
        Path("src/adaptive_agent_harness/contracts/arm64.py"),
        Path("src/adaptive_agent_harness/porting/arm64_closure.py"),
        Path("src/adaptive_agent_harness/porting/arm64_readiness.py"),
        Path("src/adaptive_agent_harness/porting/manager.py"),
    ]
    save(
        review_root,
        "execution-approval-request.json",
        {
            "status": "BLOCKED_MISSING_EXECUTION_BINDINGS_NOT_REQUESTED",
            "approvals": [],
            "execution_authority": False,
            "mode": "DEV_TEST",
            "maximum_seconds_proposed": 28800,
            "maximum_ABI_probes_proposed": 5,
            "maximum_emulated_Agent_runs_proposed": 5,
            "resources_proposed": {
                "cpu_cores": 2,
                "ram_bytes": 3 * 1024**3,
                "pids": 128,
                "network": "none",
                "concurrency": 1,
            },
            "commands": [],
            "mounts": None,
            "image_digest": None,
            "emulator_sha256": observation["qemu_sha256"],
            "expires_at": None,
            "session_id": None,
            "reason": "A complete exact-SHA execution review cannot be activated until Base/loader/emulator/mount/content bindings exist",
            "blocking_gates": pending["blockers"],
            "bound_files": {
                **source_files,
                **{str(f): sha(f) for f in implementation},
                **{str(f): sha(f) for f in root.glob("*.json")},
            },
            "proposed_workflow": [
                "preflight and new session reservation",
                "exact ARM64 imports and native loader probes",
                "strict MOG2 Agent and fixed AVI",
                "Collector and SQLite independent restore",
                "Audit drain/checkpoint and cleanup",
            ],
            "audit": "Reuse existing WAL/FULL writer, critical5s/finalizer30s, receipt/ledger/hash chain and independent restore",
            "cleanup": "Only newly owned resources; preserve all existing images, source and COMPLETE/HALTED records",
            "prohibited_now": [
                "network",
                "download",
                "installation",
                "Docker",
                "QEMU",
                "ARM64 runtime import",
                "image creation",
            ],
        },
    )
    return {
        "packages": len(pending["packages"]),
        "blockers": pending["blockers"],
        "status": pending["status"],
        "actual_network_Docker_QEMU_Agent_runs": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare_runtime(parser.parse_args().output)))
