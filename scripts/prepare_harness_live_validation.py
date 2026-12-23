"""Freeze previously selected Harness pairs for review; never materialize or execute them."""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts import (
    AgentProfile,
    CompatibilityReport,
    ContainerHarnessRequest,
    HostProfile,
    TargetProfile,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.adaptation_campaign import pin_campaign_selection
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

PRIOR = Path("artifacts/phase21-autonomous-harness-adaptation")
RUNTIME = Path("artifacts/phase20g-runtime-materialization-20261103/prepared-final-r3")


def sha(path: Path) -> str:
    no_symlink_ancestors(path.absolute())
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path: Path) -> dict:
    no_symlink_ancestors(path.absolute())
    return json.loads(path.read_bytes())


def save(path: Path, value: object) -> None:
    with path.open("x") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def prepare(output: Path) -> dict:
    output = output.absolute()
    no_symlink_ancestors(output)
    if not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("LIVE_PREPARATION_PRIVATE_OUTPUT_REQUIRED")
    output.mkdir(mode=0o700)
    for name in ("manifests", "reports", "pairs", "metrics"):
        (output / name).mkdir(mode=0o700)
    data = PRIOR / "final-backend/campaigns"
    manifest = load(data / "evidence-manifest.json")
    for row in manifest["files"]:
        relative = Path(row["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("CAMPAIGN_MANIFEST_PATH_ESCAPE")
        if sha(data / relative) != row["sha256"]:
            raise ValueError("CAMPAIGN_PRIOR_EVIDENCE_CHANGED")
    selected, holds, restore = [], [], []
    for name in ("lightweight_python", "existing_mog2", "real_drone"):
        path = (data / name / "campaign.sqlite").absolute()
        before = sha(path)
        with SQLiteHarnessStateStore(path, read_only=True) as store:
            state = store.load()
        for cycle in state.cycles:
            if cycle.decision["disposition"] == "ADOPT_OFFLINE":
                pair = pin_campaign_selection(cycle)
                row = {"agent": name, "kind": cycle.problem.kind, **pair}
                selected.append(row)
                if name == "real_drone":
                    save(output / "pairs" / (cycle.problem.kind + ".json"), row)
            else:
                holds.append(
                    {"agent": name, "cycle_id": cycle.cycle_id, "decision": cycle.decision}
                )
        if sha(path) != before:
            raise ValueError("CAMPAIGN_READ_ONLY_RESTORE_CHANGED")
        restore.append({"agent": name, "cycles": len(state.cycles), "database_sha256": before})
    save(output / "manifests/prior-selected-pairs.json", {"selected": selected, "holds": holds})
    save(output / "manifests/read-only-campaign-restore.json", {"restored": restore})
    agent = load(data / "real_drone/agent-profile.json")
    source = AgentAnalyzer().analyze(Path(agent["source"]["root"]))
    if source.source.content_sha256 != agent["source"]["content_sha256"]:
        raise ValueError("LIVE_PREPARATION_AGENT_CHANGED")
    models = load(data / "real_drone/model-artifacts.json")
    for name, digest in models["files"].items():
        if sha(Path(models["root"]) / name) != digest:
            raise ValueError("LIVE_PREPARATION_MODEL_CHANGED")
    runtime = load(RUNTIME / "manifests/runtime-execution-contract.PROPOSED.json")
    environment = load(RUNTIME / "manifests/environment.PROPOSED.json")
    base = load(
        Path("artifacts/phase20e-runtime-closure-20261103/manifests/base-virtual-rootfs.json")
    )
    initial = load(data / "real_drone/initial-harness.json")
    interpreter = initial["argv"][0].lstrip("/")
    candidate_interpreter = runtime["entrypoint_candidate"][0].lstrip("/")
    blockers = [
        "FULL_PAYLOAD_MANIFEST_NOT_MATERIALIZED",
        "EXACT_RUNTIME_CONTENT_RPATH_AND_ENVIRONMENT_APPROVAL_REQUIRED",
        "EFFECTIVE_MOUNTS_UID_AND_NOEXEC_NOT_ATTESTED",
        "NATIVE_LOADER_MODEL_LOAD_AND_INFERENCE_NOT_EXECUTED",
        "REAL_AGENT_MEMORY_REQUIREMENT_UNKNOWN_FIXTURE_RAM_NOT_PROMOTABLE",
        "RUNTIME_CONTROL_APPLICATION_AND_NEW_AGENT_DISPATCH_NOT_VERIFIED",
        "NO_JOINT_RUNTIME_VALIDATION_OF_INDIVIDUAL_SCENARIOS",
    ]
    if interpreter not in base["entries"]:
        blockers.append("PHASE21_ARGV_INTERPRETER_ABSENT_FROM_BASE_INDEX")
    if candidate_interpreter not in base["entries"]:
        raise ValueError("LIVE_PREPARATION_REPAIR_INTERPRETER_UNPROVEN")
    hardware = load(data / "hardware-profile.json")
    assessment = load(data / "real_drone/assessment.json")
    request = ContainerHarnessRequest.model_validate(
        {
            **{
                k: v
                for k, v in initial.items()
                if k in ContainerHarnessRequest.model_fields
                and k not in {"schema_version", "created_at"}
            },
            "argv": runtime["entrypoint_candidate"],
        }
    )
    profile = AgentProfile.model_validate(agent)
    repaired = HarnessSpecificationGenerator().generate(
        profile,
        TargetProfile.model_validate(hardware["target"]),
        HostProfile.model_validate(hardware["host"]),
        CompatibilityReport.model_validate(assessment["compatibility"]["report"]),
        request,
    )
    binding = PortingManager().bind_agent(
        repaired, profile, model_files=models["files"], model_root=Path(models["root"])
    )
    save(
        output / "manifests/interpreter-repair.PROPOSED.json",
        {
            "generation": "AAH_EXISTING_GENERATOR_AND_PORTING_BINDING",
            "configuration_source": "EXISTING_BASE_BOUND_PHASE20G_PROPOSAL_NOT_NEW_OPTIMUM",
            "status": "REVIEW_REQUIRED_NOT_EXECUTABLE",
            "specification": repaired.model_dump(mode="json"),
            "binding": binding.model_dump(mode="json"),
            "warning": "FIXTURE_RAM_RETAINED_FOR_TRACEABILITY_NOT_REAL_INFERENCE_BUDGET",
            "original_offline_pairs_changed": False,
        },
    )
    runtime["entrypoint_provenance"] = {
        "phase21_argv": initial["argv"],
        "phase21_interpreter_in_base": interpreter in base["entries"],
        "proposed_interpreter_in_base": candidate_interpreter in base["entries"],
        "proposal_source": str(RUNTIME / "manifests/runtime-execution-contract.PROPOSED.json"),
        "automatic_rebind": False,
        "original_pair_argv_preserved": True,
    }
    runtime["status"] = "BLOCKED_NOT_REQUESTED"
    runtime["blockers"] = blockers
    runtime["materialization_prerequisite"] = "SEPARATE_EXACT_INERT_PAYLOAD_REVIEW"
    save(output / "manifests/runtime-contract.PENDING.json", runtime)
    save(
        output / "manifests/base-identities.json",
        {
            "manifest_digest": environment["base_manifest_digest"],
            "config_digest_local_image_id": environment["base_config_digest"],
            "daemon_image_presence": "UNKNOWN_NOT_INSPECTED_OR_STARTED",
            "interpreter_evidence": base["entries"].get(candidate_interpreter),
            "scope": "EXISTING_ARCHIVE_INDEX_NOT_RUNTIME_LOADER_PROOF",
        },
    )
    video = Path("AI_DRONE_TEAM_HANDOFF_V2/00_QUICK_START/assets/offline_sample.mp4")
    save(
        output / "manifests/agent-input-model-binding.json",
        {
            "agent_source_sha256": source.source.content_sha256,
            "model_files": models,
            "input_path": str(video.absolute()),
            "input_sha256": sha(video),
            "input_bytes": video.stat().st_size,
            "input_origin": "PROVIDED_OFFLINE_VIDEO_NOT_NEW_GAZEBO_CAPTURE",
            "input_content_not_decoded": True,
            "execution_authority": False,
        },
    )
    save(
        output / "manifests/benchmark-protocol.PROPOSED.json",
        {
            "status": "BLOCKED_NOT_REQUESTED",
            "input_sha256": sha(video),
            "design": "5_ABBA_BLOCKS_PLUS_2_WARMUPS_PROPOSAL_NOT_AUTHORIZED",
            "blocks": 5,
            "measured_trials": 20,
            "warmups": 2,
            "confidence_interval": "REUSE_EXISTING_BLOCK_BOOTSTRAP_95_PERCENT_AFTER_REAL_DATA",
            "gates": [
                "same_input",
                "output_equivalence",
                "required_model_analysis_completed",
                "audit",
                "cleanup",
            ],
            "p50_p95_unit": "ms_per_inference_not_ui_loop",
            "actual_trials": 0,
            "optimization_verified": False,
        },
    )
    save(
        output / "metrics/live-results.json",
        {
            "actual_runs": 0,
            "model_load_ms": None,
            "latency_p50_ms": None,
            "latency_p95_ms": None,
            "inference_fps": None,
            "rss_peak_bytes": None,
            "pss_peak_bytes": None,
            "confidence_interval": None,
            "scope": "UNKNOWN_NOT_EXECUTED",
        },
    )
    summary = {
        "at": datetime.now(UTC).isoformat(),
        "implementation_sha256": implementation_hash(),
        "prior_implementation_sha256": load(data / "implementation-revision.json")[
            "implementation_sha256"
        ],
        "prior_manifest_sha256": sha(data / "evidence-manifest.json"),
        "cycles_restored": sum(r["cycles"] for r in restore),
        "existing_selections_rechecked": len(selected),
        "holds_preserved": len(holds),
        "drone_baseline_adapted_pairs": 10,
        "new_candidates_generated": 0,
        "new_agent_executions": 0,
        "new_materializations": 0,
        "runtime_status": "BLOCKED_NOT_REQUESTED",
        "blockers": blockers,
    }
    save(output / "manifests/preparation-summary.json", summary)
    save(
        output / "evidence-manifest.json",
        {
            "scope": "READ_ONLY_PRIOR_EVIDENCE_AND_OFFLINE_REVIEW",
            "files": [
                {"path": str(p.relative_to(output)), "sha256": sha(p), "bytes": p.stat().st_size}
                for p in sorted(output.rglob("*"))
                if p.is_file()
            ],
        },
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare(parser.parse_args().output), indent=2))
