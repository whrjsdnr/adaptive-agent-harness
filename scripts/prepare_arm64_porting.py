"""Offline R5 closure gap, existing Generator plan and metadata-only approval."""

import argparse
import json
from pathlib import Path

from scripts.vision_dependency_metadata import prepare, save, sha

from adaptive_agent_harness.contracts.profiles import TargetProfile
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.orchestration.user_incubation import verify_agent
from adaptive_agent_harness.porting.arm64_closure import project_source_constraints
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

LOCK = Path(
    "artifacts/phase16-k-final-dependency-binding-20261028/vision-static-dependency-lock.json"
)
LOCK_SHA = "cd874310bfd5d8b34c3afd872238332dc95a7d756739ee393f8ae7205734c538"
PRIOR = Path("artifacts/phase17-edge-adaptation-20261029/aarch64")
LIVE = Path("artifacts/phase17-r4-mid-processing-20261029/review-final")


def prepare_porting(root: Path) -> dict:
    root = root.absolute()
    no_symlink_ancestors(root)
    if root.resolve() != root or not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_ARTIFACT_OUTPUT_REQUIRED")
    if sha(LOCK) != LOCK_SHA:
        raise ValueError("ARM64_SOURCE_LOCK_CHANGED")
    # Read-only checkpoint; never resume a Manager or launch Agent analysis code.
    with SQLiteHarnessStateStore((PRIOR / "state.sqlite").absolute(), read_only=True) as store:
        state = store.load()
    verify_agent(state.agent)
    target = TargetProfile.model_validate(
        json.loads((PRIOR / "hardware-profile.json").read_bytes())["target"]
    )
    manager = PortingManager()
    plan = manager.plan_arm64_dependencies(LOCK, LOCK_SHA, PRIOR / "hardware-profile.json")
    runtime = manager.plan_arm64_runtime(
        state.agent.analysis,
        target,
        lock_path=LOCK,
        lock_sha256=LOCK_SHA,
        hardware_profile=PRIOR / "hardware-profile.json",
    )
    root.mkdir(parents=True, mode=0o700)
    save(root, "arm64-dependency-plan.json", plan)
    save(root, "arm64-runtime-contract.json", runtime)
    save(
        root,
        "source-marker-resolution.json",
        project_source_constraints(state.agent.analysis, json.loads(LOCK.read_bytes())),
    )
    save(
        root,
        "hardware-profile.json",
        {"target": target.model_dump(mode="json"), "scope": "RESOURCE_SIMULATION_NOT_DEVICE"},
    )
    save(
        root,
        "agent-requirement-manifest.json",
        json.loads((PRIOR / "agent-requirement-manifest.json").read_bytes()),
    )
    # A blocked manifest is not a target lock. Source digests must not be relabeled.
    save(
        root,
        "arm64-dependency-lock.pending.json",
        {
            "status": "BLOCKED_NO_TARGET_ARTIFACT_CLOSURE",
            "source_x86_lock_sha256": LOCK_SHA,
            "packages": runtime["dependencies"],
            "additional_native_support": plan["additional_native_support"],
            "ARM64_DEPENDENCY_LOCK_VERIFIED": False,
            "source_hashes_are_ARM64_artifact_hashes": False,
            "target_transitive_resolution": "UNKNOWN_TARGET_METADATA_REQUIRED",
        },
    )
    inputs = [
        LOCK,
        PRIOR / "hardware-profile.json",
        PRIOR / "state.sqlite",
        LIVE / "live-final-report.json",
        LIVE / "live-final-report.md",
    ]
    inputs.extend(
        root / n
        for n in [
            "arm64-dependency-plan.json",
            "arm64-runtime-contract.json",
            "arm64-dependency-lock.pending.json",
            "agent-requirement-manifest.json",
            "source-marker-resolution.json",
        ]
    )
    inputs.extend(
        Path(n)
        for n in [
            __file__,
            "src/adaptive_agent_harness/porting/manager.py",
            "src/adaptive_agent_harness/porting/arm64_readiness.py",
        ]
    )
    review = prepare(root / "review-metadata", arm64=True, evidence=tuple(inputs))
    save(
        root,
        "preparation-result.json",
        {
            **review,
            "actual_network_requests": 0,
            "Docker_QEMU_Agent_runs": 0,
            "ARM64_DEPENDENCY_CANDIDATES_IDENTIFIED": "PACKAGE_CONSTRAINTS_ONLY_NO_TARGET_FILES_YET",
            "ARM64_DEPENDENCY_LOCK_VERIFIED": False,
            "ARM64_HARNESS_GENERATED": False,
            "ARM64_EMULATED_RUNTIME_VERIFIED": False,
            "ARM64_REAL_DEVICE_VERIFIED": False,
            "next_stage": "Nine exact official version JSONs only; Wheel downloads require a later exact-byte review",
            "Phase6A": "BLOCKED/INCONCLUSIVE",
        },
    )
    return review


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare_porting(parser.parse_args().output)))
