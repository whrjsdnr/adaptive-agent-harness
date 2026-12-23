"""Read saved ABI/Helper proofs and prepare an offline Camera plan; no Docker/network."""

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.camera_runtime import (
    bridge_camera_execution_plan,
    restore_camera_completion,
    verify_camera_resources,
)
from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
from adaptive_agent_harness.porting.vision_results import (
    native_zone_input_plan,
    vision_output_columns,
)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(project: Path, output: Path) -> dict:
    project = project.absolute()
    output = output.absolute()
    no_symlink_ancestors(output)
    if not output.is_relative_to(project / "artifacts"):
        raise ValueError("CAMERA_READINESS_ARTIFACT_ROOT_REQUIRED")
    artifacts = project / "artifacts"
    prior = artifacts / "phase16-i-abi-contract-recovery-20261028"
    execution = prior / "review-final/execution"
    index = json.loads((prior / "live-postflight-evidence-index.json").read_bytes())
    for item in index["files"]:
        path = Path(item["path"])
        no_symlink_ancestors(path)
        if path.stat().st_nlink != 1 or sha(path) != item["sha256"]:
            raise ValueError("BRIDGE_SAVED_EXECUTION_EVIDENCE_CHANGED")
    final = json.loads((execution / "final-report.json").read_bytes())
    receipt = json.loads((execution / "receipt.json").read_bytes())
    ledger = json.loads((execution / "ledger.json").read_bytes())
    restored = json.loads((execution / "separate-process-restore.json").read_bytes())
    if (
        final["status"] != "COMPLETED"
        or not final["verdicts"]["ROS_GZ_BRIDGE_ABI_VERIFIED"]
        or receipt["ledger_sha256"] != sha(execution / "ledger.json")
        or receipt["audit_sha256"] != sha(execution / "audit.sqlite3")
        or not restored["verified"]
        or not restored["execution_success"]
    ):
        raise ValueError("BRIDGE_DURABILITY_REQUIRED")
    for key in ("run_id", "session_id", "review_sha256", "scope_sha256", "counts"):
        if receipt[key] != ledger[key]:
            raise ValueError("BRIDGE_RECEIPT_LEDGER_BINDING")
    chain = verify_attempt_audit(execution / "audit.sqlite3", receipt["audit"]["committed"])
    helper_root = artifacts / "phase16-h-persistent-export-20261027/review-final/execution"
    helper_restore = restore_camera_completion(helper_root)
    helper = helper_root.parent / "output/gz-camera"
    source_path = next((execution / "commands").glob("*-postflight-source.stdout"))
    source = json.loads(source_path.read_bytes())[0]
    base = json.loads((execution / "preflight.json").read_bytes())["image"]
    abi = json.loads((execution / "abi-result.json").read_bytes())
    camera = json.loads(
        (artifacts / "phase16-g-camera-input-20261027/camera-runtime-plans.json").read_bytes()
    )["x500_mono_cam"]
    resource_root = (
        artifacts
        / "phase13-gst-camera-runtime-completion-20261022-caea4cb2/runtime-context/runtime"
    )
    verify_camera_resources(resource_root, camera["files_sha256"])
    manifest_path = artifacts / "phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
    agent = AgentRegistration.model_validate_json(manifest_path.read_bytes())
    verify_agent(agent)
    plan = bridge_camera_execution_plan(
        source, base, abi, abi["installed_status_sha256"], camera, helper
    )
    source_root = Path(agent.source_root)
    zones = json.loads(
        (artifacts / "phase16-h-camera-closure-20261027/native-zone-storage-plan.json").read_bytes()
    )
    # Use the original registered supplemental zone bytes, without editing geometry.
    config_bytes, _ = read_regular(source_root, "config.json", 1024**2, reject_hardlinks=True)
    zone_name = json.loads(config_bytes)["zones_path"]
    zone_plan = native_zone_input_plan(
        source_root,
        zones_path=zone_name,
        zones_sha256=zones["zones_sha256"],
        camera_width=1280,
        camera_height=960,
        policy=VisionFilePolicy(),
    )
    columns = vision_output_columns(
        source_root, agent.analysis.source.file_hashes["src/pipeline.py"]
    )
    virtual = artifacts / "phase16-i-load-bypass-20261028/virtual-rootfs/rootfs-index.json"
    proof_index = json.loads(
        (artifacts / "phase16-i-load-bypass-20261028/evidence-index.json").read_bytes()
    )
    # RootFS was fully verified previously. Its index is now only a static lookup,
    # never an assertion of import/decoder success in a new process.
    if sha(virtual) != proof_index["file_sha256"][str(virtual)]:
        raise ValueError("CAMERA_ROOTFS_INDEX_CHANGED")
    virtual_data = json.loads(virtual.read_bytes())
    names = virtual_data["entries"]
    modules = {
        name: [
            p for p in names if ("/" + name + "/" in p or "/" + name + "." in p) and "python" in p
        ][:8]
        for name in ("cv2", "pydantic", "numpy", "pandas", "matplotlib")
    }
    plan.update(
        {
            "created_at": datetime.now(UTC).isoformat(),
            "scope": "OFFLINE_READINESS_NO_NEW_EXECUTION",
            "bridge_prior_audit": chain,
            "helper_prior_restore": helper_restore,
            "resource_root": str(resource_root),
            "resource_files_reverified": len(camera["files_sha256"]),
            "agent": {
                "source_root": str(source_root),
                "source_sha256": agent.analysis.source.content_sha256,
                "source_reverified": True,
                "entrypoint": agent.entrypoint,
                "original_argv": agent.argv,
                "output_columns": columns,
                "runtime_decoder_verified": False,
                "declared_requirements": (source_root / "requirements.txt")
                .read_text()
                .splitlines(),
                "dependency_policy": "No implicit upgrade/install; original exact pins and ABI must be reconciled before Agent execution",
                "actual_processing": "NOT_TESTED",
            },
            "zones": zone_plan,
            "static_module_paths": modules,
            "static_index_SHA256": sha(virtual),
            "provenance_index_read": str(proof_index.get("scope", "Prior RootFS evidence index")),
            "remaining": [
                "cv2 and pydantic module paths absent from saved RootFS index; runtime imports not performed",
                "Selected Helper camera-service operation and EGL rendering not yet verified",
                "Multi-process camera/bridge/reader/adapter/agent packaging needs closure",
                "No executable Live review prepared while dependencies and orchestration remain unresolved",
            ],
            "verdicts": {
                "BRIDGE_RUNTIME_EXECUTION_READY": "OFFLINE_EXPLICIT_COMMAND_CONTRACT_ONLY",
                "CAMERA_RUNTIME_READY": False,
                "ROS2_IMAGE_LIVE_VERIFIED": False,
                "VISION_AGENT_INPUT_VERIFIED": False,
                "VISION_AGENT_SIMULATION_E2E_VERIFIED": False,
            },
            "new_execution_counts": {
                "Docker": 0,
                "network": 0,
                "image_changes": 0,
                "camera_live": 0,
                "vision_agent": 0,
                "helper_compiles": 0,
            },
            "phase6a": "BLOCKED / INCONCLUSIVE",
        }
    )
    output.mkdir(mode=0o700)
    with (output / "readiness-plan.json").open("x") as stream:
        json.dump(plan, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    value = prepare(Path(__file__).absolute().parents[1], args.output)
    print(json.dumps({"verdicts": value["verdicts"], "execution_authority": False}))
