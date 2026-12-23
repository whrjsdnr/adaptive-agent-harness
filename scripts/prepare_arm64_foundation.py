"""R9 offline foundation review; no network, Docker, installation or foreign execution."""

import argparse
import json
from pathlib import Path

from scripts.prepare_arm64_runtime import SOURCE, SOURCE_INDEX_SHA, load_json, verify_snapshot
from scripts.prepare_arm64_runtime_closure import cached_qemu_metadata
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_readiness import emulation_preparation_observation
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.vision_packaging import verify_pure_runtime_payload

R8 = Path("artifacts/phase17-r8-arm64-runtime-20261029/closure-final-r2")
HISTORICAL = Path("artifacts/phase12-docker-live-recovery-20261021")
LOCK_SHA = "a4880503739752bb45dbe43bfe8236b1b19a7400d2408bd1db1bded2de55bd6f"
PAYLOAD_SHA = "ccf8127f4e34b39e29464aa978e0af49f3f91975fe8644a281b2ef6b4de0ba08"
RECEIPT_SHA = "0a355a0bd3710cf7991bd4803e6d936cae9be867b02e3053387ffef583758b9d"
ROS = Path("artifacts/phase12-ros2-native-20261021/ros-image-metadata.json")
ROS_SHA = "7acecbb602f662127fbfaae0ec8dc29d82c2af5ceaef5fe741bd75363a9018e8"


def historical_base_candidates() -> tuple[tuple[dict, ...], dict]:
    """Recover descriptor inventories without reviving their expired authority."""
    receipt = load_json(HISTORICAL / "receipt.json", RECEIPT_SHA)
    review = load_json(
        HISTORICAL / "arm64-acquisition-review-final.json",
        receipt["arm64"]["acquisition_review_sha256"],
    )
    plan = load_json(HISTORICAL / "arm64-static-plan.json", receipt["arm64"]["static_plan_sha256"])
    if (
        review["manifest_digest"] != plan["base_registry_manifest_digest"]
        or review["manifest_digest"] != receipt["arm64"]["base_manifest_digest"]
        or review["config"]["digest"] != plan["base_config_digest"]
        or review["compressed_blob_bytes"] != receipt["arm64"]["compressed_base_blob_bytes"]
    ):
        raise ValueError("ARM64_HISTORICAL_BASE_CHAIN_MISMATCH")
    ros = load_json(ROS, ROS_SHA)
    candidates = [review]
    for image in ros["images"]:
        for platform in image["platforms"]:
            if platform["platform"].get("architecture") != "arm64":
                continue
            candidates.append(
                {
                    **platform,
                    "repository": image["repository"],
                    "tag_metadata_only": image["tag_metadata_only"],
                    "manifest_bytes": platform["manifest_size"],
                }
            )
    files = [
        HISTORICAL / "receipt.json",
        HISTORICAL / "arm64-acquisition-review-final.json",
        HISTORICAL / "arm64-static-plan.json",
        ROS,
    ]
    return tuple(candidates), {str(path): sha(path) for path in files}


def restore_existing() -> dict:
    """Read-only restore; neither create a session nor rebuild any payload."""
    lock = load_json(R8 / "arm64-dependency-lock.pending.json", LOCK_SHA)
    payloads = load_json(R8 / "payload-final-verification.json", PAYLOAD_SHA)
    proofs = {}
    for name, row in payloads.items():
        proof = verify_pure_runtime_payload(Path(row["path"]), row["manifest_sha256"])
        if proof["payload_sha256"] != row["payload_sha256"] or proof["files"] != row["files"]:
            raise ValueError("ARM64_R9_PAYLOAD_CHANGED")
        proofs[name] = proof
    snapshot = verify_snapshot(SOURCE, SOURCE_INDEX_SHA)
    return {
        "lock_sha256": LOCK_SHA,
        "package_count": len(lock["packages"]),
        "payloads": proofs,
        "original_files": sum(row["files"] for row in proofs.values()),
        "R6C_restore": snapshot["restore"],
        "new_sessions": 0,
        "payloads_rebuilt": 0,
    }


def prepare(output: Path) -> dict:
    output = output.absolute()
    no_symlink_ancestors(output)
    if output.exists() or not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_R9_NEW_ARTIFACT_OUTPUT_REQUIRED")
    restored = restore_existing()
    rows, sources = historical_base_candidates()
    qemu = cached_qemu_metadata()
    chosen = [r for r in qemu if r["version"] == "1:8.2.2+ds-0ubuntu1.18"]
    if len(chosen) != 1 or not chosen[0]["official_cached_metadata_verified"]:
        raise ValueError("ARM64_R9_SIGNED_QEMU_CANDIDATE_REQUIRED")
    lock = load_json(R8 / "arm64-dependency-lock.pending.json", LOCK_SHA)
    foundation = PortingManager().prepare_arm64_execution_foundation(lock, rows, chosen[0])
    content = load_json(R8 / "pydantic-content-review.pending.json")
    content["R9_environment_binding"] = {
        "architecture": "aarch64",
        "python": "3.12",
        "base_candidates": [b["immutable_reference"] for b in foundation["base_candidates"]],
        "selected_base": None,
        "mount_design": foundation["mount_design"],
        "purpose": "Unmodified MOG2 standalone ABI/AVI validation under explicit QEMU",
        "approval": None,
        "scope": "DRAFT_ONLY_NOT_AN_ARM64_CONTENT_EXCEPTION",
    }
    observation = emulation_preparation_observation()
    for candidate in qemu:
        sources[candidate["index_path"]] = candidate["index_sha256"]
        sources[candidate["release_path"]] = candidate["release_sha256"]
    for name in (
        "arm64-dependency-lock.pending.json",
        "payload-final-verification.json",
        "pydantic-content-review.pending.json",
        "arm64-harness-manifest.pending.json",
    ):
        sources[str(R8 / name)] = sha(R8 / name)
    output.mkdir(parents=True, mode=0o700)
    save(output, "existing-evidence-restore.json", restored)
    save(output, "execution-foundation.pending.json", foundation)
    save(output, "pydantic-content-review.pending.json", content)
    save(output, "runtime-observation.json", observation)
    save(output, "source-preservation.json", {"inputs": sources, "preserved": True})
    implementation = [
        "AGENTS.md",
        "docs/PHASE17_R9_ARM64_FOUNDATION.md",
        "src/adaptive_agent_harness/porting/arm64_readiness.py",
        "src/adaptive_agent_harness/porting/manager.py",
        "scripts/prepare_arm64_foundation.py",
        "tests/unit/test_arm64_foundation.py",
    ]
    bound = {name: sha(Path(name)) for name in implementation}
    bound.update(sources)
    for path in output.iterdir():
        bound[str(path)] = sha(path)
    review = {
        **foundation,
        "purpose": "ARM64_EXECUTION_FOUNDATION_UNIFIED_BLOCKED_PREPARATION",
        "bound_files": bound,
        "implementation_revision_kind": "WORKTREE_FILES_SHA256_NOT_GIT_HEAD_ALONE",
        "source_head": "ee2af0376fea257efcde3e99c5fb2c854d737424",
        "proposed_resources": {"cpu": 2, "ram_bytes": 3 * 1024**3, "pids": 128, "network": "none"},
        "budgets_timeouts_expiry_and_watchdog": "UNISSUED_REQUIRES_EXACT_EXECUTABLE_REVIEW",
        "acquisition_plan": {
            "base": "CHOOSE_ONE_CANDIDATE_THEN_VERIFY_RAW_MANIFEST_CONFIG_LAYERS",
            "qemu_deb": chosen[0],
            "minimal_system_dependencies": "UNKNOWN_UNTIL_ARM64_ROOTFS_PROVIDER_AUDIT",
            "network": "REGISTRY_AUTH_BLOB_REDIRECT_ALLOWLIST_AND_REQUEST_BUDGET_UNBOUND",
        },
        "cleanup": {
            "scope": "ONLY_NEW_SESSION_OWNED_RESOURCES",
            "stop_drain_checkpoint_independent_restore_required": True,
            "retain_original_artifacts_and_previous_sessions": True,
        },
        "phase6a": "BLOCKED / INCONCLUSIVE",
    }
    (output / "review-pending").mkdir(mode=0o700)
    save(output / "review-pending", "execution-approval-request.json", review)
    for name, digest in sources.items():
        if sha(Path(name)) != digest:
            raise ValueError("ARM64_R9_SOURCE_CHANGED")
    return {
        "status": foundation["status"],
        "base_candidates": len(rows),
        "packages": restored["package_count"],
        "pure_files": restored["original_files"],
        "review_sha256": sha(output / "review-pending/execution-approval-request.json"),
        "execution_authority": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--restore-only", action="store_true")
    args = parser.parse_args()
    if not args.restore_only and args.output is None:
        parser.error("output required for preparation")
    print(json.dumps(restore_existing() if args.restore_only else prepare(args.output), indent=2))
