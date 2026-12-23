"""Freeze historical acceptance evidence and remaining gates, without execution.

This is a procedure/evidence package, never an execution grant or an attestation
of current Docker resources, target hardware, or ARM64 runtime success.
"""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from scripts.vision_dependency_metadata import save

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

EVIDENCE = {
    "hardware_requirements_compatibility_generation": "artifacts/phase17-edge-adaptation-20261029/final-report.md",
    "standalone": "artifacts/phase16-k-integrated-standalone-20261028/standalone-live-final-report.json",
    "camera": "artifacts/phase16-l-cfr-continuation-20261029/approval-final/camera-e2e-final-report.md",
    "benchmark": "artifacts/phase17-r1-validation-20261029/review-procfs-recovery-r3/live-final-report.md",
    "scheduler_start_stop": "artifacts/phase17-r2-r3-lifecycle-porting-20261029/review-final-r2/live-final-report.md",
    "scheduler_processing_stop": "artifacts/phase17-r4-mid-processing-20261029/review-final/live-final-report.md",
    "arm64_foundation": "artifacts/phase17-r10-base-qemu-acquisition-20261029/review-final-r2/live-final-report.md",
    "arm64_system_preparation": "artifacts/phase17-r12-system-qemu-20261029/prepared-final-r2/final-report.md",
    "arm64_prior_evidence_index": "artifacts/phase17-r12-system-qemu-20261029/prepared-final-r2/final-evidence-index.json",
}

STEPS = (
    (
        "source_preservation",
        "Verify source, input, lock, image and support hashes; retain original Agent/maps and old session states.",
        "Exact hashes agree; any mutation blocks Live.",
    ),
    (
        "hardware_profile",
        "Load provided target using existing HardwareRegistration/TargetProfile; label CPU2/RAM3GiB reference RESOURCE_SIMULATION.",
        "Unknown minimums, kernel, sensors, power and real-device properties stay UNKNOWN.",
    ),
    (
        "requirements",
        "Run existing read-only AgentAnalyzer; bind original source and declared/estimated requirements.",
        "No Agent import/execution; distinguish declarations, estimates and UNKNOWN.",
    ),
    (
        "compatibility",
        "Use existing six-dimensional CompatibilityEngine and Generator gates.",
        "CORE/DATA/ABI/RESOURCE/RUNTIME/PORTABILITY reported separately; required INCOMPATIBLE blocks; UNKNOWN never PASS.",
    ),
    (
        "generation",
        "Reuse existing Generated Harness and PortingManager; compare manifest/entrypoint/resource/sensor/audit contracts.",
        "Container plan is reviewable; VM/ARM execution is not inferred from plan generation.",
    ),
    (
        "standalone",
        "Review Phase16-K original MOG2 evidence; rerun only if changed inputs or explicit acceptance run requires it.",
        "AVI384x288/30FPS/120frames<=64MiB; strict dependencies; actual src/main.py; schema/frame/exit/hash proof.",
    ),
    (
        "camera",
        "Review actual Phase16-L discovery, Image/CameraInfo, Bridge, Adapter and MOG2 evidence.",
        "Real camera frames; header/host clocks distinct; approved CFR error<=20ms and source gap<=40ms; no duplicate or invented frames.",
    ),
    (
        "scheduler",
        "Review startup and active frame-loop Stop evidence separately; use existing Host Manager if a new accepted run is authorized.",
        "Live PID/starttime/SIGTERM/-15; interrupted partial output not COMPLETED; reserve/release/descendant/cgroup evidence.",
    ),
    (
        "benchmark",
        "Reuse R1 22-run warmup2+ABBA5-block comparison and functional projection.",
        "Baseline/Adapted10 each, bootstrap95%CI; raw outputs can differ by run ID; OPTIMIZATION HOLD unless improvement proven.",
    ),
    (
        "porting",
        "Report x86 historical evidence and ARM64 static preparation independently.",
        "ARM64 DEB/loader/import/MOG2/device success absent => BLOCKED/NOT_RUN; no x86 Wheel substitution.",
    ),
    (
        "durability_cleanup",
        "Restore SQLite/Receipt/Ledger/Audit in separate read-only process; check Drain/Checkpoint and owned resources.",
        "No missing audit or altered chain; active ownership known before cleanup; unknown termination retains reservation.",
    ),
    (
        "acceptance_signoff",
        "Assemble evidence plus any newly authorized run receipts; apply project acceptance criteria.",
        "Procedure ready is not product acceptance; Phase6A BLOCKED/INCONCLUSIVE and optimization HOLD remain explicit.",
    ),
)


def verify_files(project: Path, manifest: dict[str, str]) -> dict:
    """No DB writers, symlink following, path escape, or empty evidence success."""
    if not manifest:
        raise ValueError("ACCEPTANCE_EMPTY_EVIDENCE")
    total = 0
    for name, expected in manifest.items():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("ACCEPTANCE_EVIDENCE_PATH")
        raw, _ = read_regular(project, name, 64 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("ACCEPTANCE_EVIDENCE_CHANGED:" + name)
        total += len(raw)
    return {
        "verified": True,
        "files": len(manifest),
        "bytes": total,
        "read_only": True,
        "scope": "FILE_INTEGRITY_ONLY_NOT_RUNTIME_REVALIDATION",
    }


def prepare(root: Path) -> dict:
    project = Path.cwd()
    root = root.absolute()
    no_symlink_ancestors(root)
    if not root.is_relative_to(project / "artifacts"):
        raise ValueError("ACCEPTANCE_OUTPUT_SCOPE")
    manifest = {}
    evidence = []
    for area, relative in EVIDENCE.items():
        raw, _ = read_regular(project, relative, 8 * 1024**2, reject_hardlinks=True)
        digest = hashlib.sha256(raw).hexdigest()
        manifest[relative] = digest
        evidence.append(
            {
                "area": area,
                "path": relative,
                "sha256": digest,
                "status": "HISTORICAL_REPORT_BOUND_NOT_RERUN",
                "current_runtime_verified": False,
            }
        )
    prior = json.loads((project / EVIDENCE["arm64_prior_evidence_index"]).read_bytes())
    for relative, digest in prior.items():
        if relative in manifest and manifest[relative] != digest:
            raise ValueError("ACCEPTANCE_PRIOR_INDEX_CONFLICT")
        manifest[relative] = digest
    verified = verify_files(project, manifest)
    root.mkdir(mode=0o700, parents=True)
    save(root, "preservation-manifest.json", manifest)
    save(root, "evidence-matrix.json", evidence)
    save(
        root,
        "oct30-acceptance-procedure.json",
        {
            "created_at": datetime.now(UTC).isoformat(),
            "status": "PROCEDURE_PREPARED_NOT_ACCEPTED",
            "execution_authority": False,
            "preconditions": [
                "Read AGENTS.md and docs/ACCEPTANCE_CRITERIA.md",
                "Read-only integrity check before current-state assessment",
                "Any new network/Docker/QEMU/Agent run requires exact new SHA and fresh DEV_TEST session",
                "No old COMPLETE/HALTED resume or counter reset",
            ],
            "steps": [
                {"id": key, "action": action, "criterion": criterion}
                for key, action, criterion in STEPS
            ],
            "resource_policy": {
                "cpu_cores": 2,
                "ram_bytes": 3 * 1024**3,
                "pid_limit": 128,
                "runtime_network": "none",
                "concurrency": 1,
                "status": "PROPOSED_NOT_ACTIVE",
            },
            "protection": [
                "OOM/PSI protection violation HALT",
                "Audit/Ledger or artifact integrity failure HALT",
                "Cleanup/ownership failure HALT",
                "Budget/time/bytes breach HALT",
                "Offline recovery permitted; no HALTED reactivation",
            ],
            "ARM64_SYSTEM_DEPENDENCIES_LOCKED": "BLOCKED_SIGNED_METADATA_AND_DEBS_ABSENT",
            "ARM64_NATIVE_ABI_VERIFIED": "NOT_RUN",
            "ARM64_MOG2_EMULATED_E2E_VERIFIED": "NOT_RUN",
            "X86_CORE_ACCEPTANCE_READY": "HISTORICAL_EVIDENCE_AND_PROCEDURE_PREPARED_CURRENT_PREFLIGHT_REQUIRED",
            "FINAL_INTEGRATION_ACCEPTANCE_READY": "BLOCKED_ARM64_AND_FINAL_ACCEPTANCE_NOT_RUN",
            "phase6a": "BLOCKED / INCONCLUSIVE",
            "OPTIMIZATION_VERIFIED": "HOLD",
        },
    )
    save(
        root,
        "nov02-drone-agent-intake.json",
        {
            "status": "INPUT_TEMPLATE_ONLY_TARGET_UNKNOWN",
            "required_user_inputs": {
                "hardware": [
                    "device_model",
                    "architecture",
                    "CPU",
                    "RAM",
                    "storage",
                    "OS_kernel",
                    "container_runtime",
                    "GPU_NPU_drivers",
                    "power_budget",
                ],
                "sensors": [
                    "camera_model",
                    "resolution",
                    "FPS",
                    "encoding",
                    "calibration",
                    "ROS_distribution",
                    "DDS_QoS",
                    "image_camera_info_topics",
                    "timestamp_clock",
                    "frame_id",
                    "IMU_GPS_LiDAR_requirements",
                ],
                "agent": [
                    "read_only_source_path",
                    "source_sha256",
                    "license",
                    "entrypoint",
                    "Python_version",
                    "dependency_lock",
                    "required_native_libraries",
                    "CLI",
                    "input_contract",
                    "output_schema",
                    "event_semantics",
                    "minimum_resources",
                    "network_storage_requirements",
                ],
            },
            "workflow": [
                "freeze read-only source and target profile",
                "existing Analyzer then six-dimensional CompatibilityEngine",
                "block required INCOMPATIBLE and preserve UNKNOWN",
                "existing Generator/PortingManager staging and rollback plan",
                "pin exact execution review and obtain approval",
                "fresh isolated fixture run, output validation, independent restore and cleanup",
                "separate device validation from RESOURCE_SIMULATION or QEMU",
            ],
            "real_drone_deployment_authorized": False,
        },
    )
    save(root, "offline-integrity-result.json", verified)
    return {
        "root": str(root),
        "integrity": verified,
        "procedure_prepared": True,
        "runtime_verified": False,
        "execution_authority": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "verify"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        result = prepare(args.path)
    else:
        raw, _ = read_regular(
            args.path.absolute().parent, args.path.name, 8 * 1024**2, reject_hardlinks=True
        )
        result = verify_files(Path.cwd(), json.loads(raw))
    print(json.dumps(result))
