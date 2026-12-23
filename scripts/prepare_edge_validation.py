"""Offline Phase17-R1 binding and readiness; never issue execution grants."""

import argparse
import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.benchmark.paired import schedule
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.vision_standalone_review import (
    LOCK_SHA256,
    save_once,
    verify_tree,
)
from adaptive_agent_harness.runtime.edge_validation import COUNTERS


def pin(path: Path, expected=None) -> dict:
    no_symlink_ancestors(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError("EDGE_INPUT_NOT_REGULAR")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())

    def identity(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns

    if identity(before) != identity(after) or identity(path.lstat()) != identity(after):
        raise ValueError("EDGE_INPUT_REPLACED")
    if expected and digest != expected:
        raise ValueError("EDGE_INPUT_HASH_CHANGED")
    return {"path": str(path.absolute()), "sha256": digest, "bytes": after.st_size}


def prepare(root: Path) -> dict:
    project = Path.cwd()
    root = root.absolute()
    no_symlink_ancestors(root)
    # Exclusive output. No ledger or execution marker is created.
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    prior = project / "artifacts/phase17-edge-adaptation-20261029"
    review_path = project / (
        "artifacts/phase16-k-integrated-standalone-20261028/approval-final/"
        "execution-approval-request.json"
    )
    review = json.loads(review_path.read_bytes())
    old = review["scope"]
    reports = {
        "phase17": prior / "final-report.md",
        "standalone": project
        / ("artifacts/phase16-k-integrated-standalone-20261028/standalone-live-final-report.json"),
        "camera": project
        / (
            "artifacts/phase16-l-cfr-continuation-20261029/approval-final/camera-e2e-final-report.md"
        ),
        "old_review_reference_only": review_path,
    }
    bound = {name: pin(path) for name, path in reports.items()}
    lock_path = Path(old["static_lock_path"])
    bound["static_lock"] = pin(lock_path, LOCK_SHA256)
    video = project / "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/input/input.avi"
    bound["input"] = pin(video, "e9fa7ef1a4c79fc54e2ebdcbf060961898e40fefd0b9d63eadebb7689a4d6234")
    if bound["input"]["bytes"] != 39816232:
        raise ValueError("EDGE_INPUT_SIZE_CHANGED")
    registration_path = Path(old["original_manifest"])
    bound["agent_registration"] = pin(registration_path)
    registration = AgentRegistration.model_validate_json(registration_path.read_bytes())
    verify_agent(registration)
    generated = ContainerHarnessBuilder().verify(Path(old["harness_package"]))
    bound["generated_manifest"] = pin(Path(old["harness_package"]) / "manifest.json")
    if str(generated.harness_id) != old["harness_id"]:
        raise ValueError("EDGE_GENERATED_HARNESS_CHANGED")
    runtime = verify_tree(Path(old["runtime_root"]), review["runtime_manifest"])
    lock = json.loads(lock_path.read_bytes())
    packages = [
        {"name": p["name"], "version": p["version"], "architecture": p.get("architecture")}
        for p in lock["packages"]
    ]
    profiles, compatibility = {}, {}
    for arch in ("x86_64", "aarch64"):
        profiles[arch] = pin(prior / arch / "hardware-profile.json")
        compatibility[arch] = json.loads((prior / arch / "compatibility.json").read_bytes())
        bound[arch + "_compatibility"] = pin(prior / arch / "compatibility.json")
    implementation = {}
    for path in (
        Path(__file__),
        project / "scripts/run_vision_integrated_review.py",
        project / "scripts/vision_standalone_guest.py",
        project / "src/adaptive_agent_harness/contracts/edge_validation.py",
        project / "src/adaptive_agent_harness/runtime/edge_validation.py",
        project / "src/adaptive_agent_harness/runtime/child_measurement.py",
        project / "src/adaptive_agent_harness/benchmark/vision_paired.py",
        project / "src/adaptive_agent_harness/benchmark/paired.py",
    ):
        implementation[str(path.absolute())] = pin(path)["sha256"]
    result = {
        "status": "BLOCKED_NOT_EXECUTION_APPROVAL_REQUEST",
        "created_at": datetime.now(UTC).isoformat(),
        "execution_authority": False,
        "bindings": bound,
        "implementation_hashes": implementation,
        "hardware_profiles": profiles,
        "compatibility": compatibility,
        "input": {
            "provenance": "RETAINED_SYNTHETIC_STANDALONE_AVI_NOT_CAMERA_CAPTURE",
            "binding": bound["input"],
            "resolution": [384, 288],
            "fps": 30,
            "frames": 120,
            "decoder_verified_scope": "HISTORICAL_PHASE16_NOT_NEW_PHASE17_RUNTIME",
        },
        "reuse": {
            "runtime_root": old["runtime_root"],
            "runtime_proof": runtime,
            "manifest_sha256": content_hash(review["runtime_manifest"]),
            "packages": packages,
            "old_content_approval_not_transferred": True,
            "pandas_files": 396,
            "pydantic_findings": 11,
            "image_id": old["image_id"],
            "image_config_accepted": False,
            "image_inspect_sha256_reference_only": old["image_inspect_sha256"],
        },
        "proposed_budget": {
            "seconds": 28800,
            "operation_counters": COUNTERS,
            "maximum_total_operations": sum(COUNTERS.values()),
            "concurrency": 1,
            "cpu_cores": 2,
            "ram_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
            "downloads": 0,
            "installations": 0,
            "image_operations": 0,
            "failed_reservations_count": True,
        },
        "benchmark_schedule": [
            dict(order=i, arm=a, block=b, warmup=w) for i, (a, b, w) in enumerate(schedule(5))
        ],
        "candidate": {
            "status": "NOT_SELECTED_NO_NEW_MEASURED_BASELINE",
            "planner": "Existing CandidatePlanner.plan after context-bound baseline",
            "source_changes": False,
            "verified": False,
        },
        "metrics": dict.fromkeys(
            (
                "latency_p50_seconds",
                "latency_p95_seconds",
                "throughput",
                "cpu_seconds_final",
                "peak_rss_swap_bytes",
                "queue_drops",
                "storage_bytes",
                "oom",
                "timeouts",
            )
        ),
        "blockers": [
            "R1 host adapter not connected: legacy dispatcher auto-completes after one Standalone execution",
            "Reviewed guest does not yet emit final wait4 measurements; MeasuredChild has only inert-process tests",
            "Collector functional-equivalence projection must be frozen without discarding meaningful output differences",
            "New measured Baseline and CandidatePlanner context required before freezing Adapted configuration",
            "Scheduler actual runner Handle, reservation release and separate-process restore must be joined",
            "Six mandatory compatibility dimensions remain UNKNOWN; no promotion from historical successes",
            "Exact new Mount/environment/content approval and fresh exact-SHA execution grants absent",
            "ARM64 native artifacts, loader/GLIBC/ROS evidence and actual device unavailable",
        ],
        "live_counts": {key: 0 for key in COUNTERS},
        "new_session_created": False,
        "phase6a": "BLOCKED / INCONCLUSIVE",
    }
    save_once(root / "execution-readiness.json", result)
    return {
        "path": str(root / "execution-readiness.json"),
        "sha256": pin(root / "execution-readiness.json")["sha256"],
        "status": result["status"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(prepare(parser.parse_args().output), indent=2))
