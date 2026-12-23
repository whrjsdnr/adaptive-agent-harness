"""Phase18 offline acceptance evidence and intake checks; never activate Live.

Reuses Analyzer/Porting/Generator verification, registered source, immutable
historical reports, and SQLite. Acceptance scope is explicit; ARM64 does not
veto x86 and historical execution is not current-revision execution.
"""

import argparse
import json
import re
from pathlib import Path

from scripts.prepare_final_acceptance import verify_files
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.user_incubation import (
    AgentRegistration,
    AgentRegistrationInput,
    HardwareRegistration,
)
from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder
from adaptive_agent_harness.orchestration import user_incubation as workflow
from adaptive_agent_harness.porting.vision_bindings import verify_static_lock
from adaptive_agent_harness.porting.vision_standalone_review import LOCK_SHA256, verify_tree
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

REQUIRED_X86 = (
    "HARDWARE_PROFILE_ACCEPTED",
    "COMPATIBILITY_ACCEPTED",
    "HARNESS_GENERATION_ACCEPTED",
    "AGENT_STANDALONE_ACCEPTED",
    "CAMERA_E2E_ACCEPTED",
    "SCHEDULER_ACCEPTED",
    "LIFECYCLE_ACCEPTED",
    "BENCHMARK_ACCEPTED",
)
INTAKE = {
    "hardware": (
        "cpu_cores",
        "ram_bytes",
        "storage_bytes",
        "architecture",
        "os",
        "kernel",
        "gpu",
        "npu",
    ),
    "sensors": (
        "camera",
        "other_sensors",
        "ros2",
        "dds",
        "qos",
        "timestamp_clock",
        "frame_id",
        "fps",
        "resolution",
        "calibration",
    ),
    "agent": (
        "repository",
        "source_path",
        "source_sha256",
        "entrypoint",
        "license",
        "python",
        "dependency_lock",
        "dependency_lock_sha256",
        "model_files",
        "input_schema",
        "output_schema",
    ),
    "resource_budget": (
        "cpu_cores",
        "ram_bytes",
        "pid_limit",
        "network",
        "timeout_seconds",
        "storage_limit_bytes",
    ),
}


def intake_template() -> dict:
    return {
        "status": "NOT_SUPPLIED",
        "real_device_verified": False,
        **{group: {key: None for key in fields} for group, fields in INTAKE.items()},
    }


def validate_intake(data: dict) -> dict:
    missing = []
    for group, fields in INTAKE.items():
        if not isinstance(data.get(group), dict) or any(k not in data[group] for k in fields):
            raise ValueError("PHASE18_INTAKE_FIELDS_REQUIRED:" + group)
        for key in fields:
            value = data[group][key]
            if (
                value is None
                or value == ""
                or (value == [] and key not in {"model_files", "other_sensors"})
            ):
                missing.append(group + "." + key)
            if (
                key
                in {
                    "cpu_cores",
                    "ram_bytes",
                    "storage_bytes",
                    "pid_limit",
                    "timeout_seconds",
                    "storage_limit_bytes",
                    "fps",
                }
                and value is not None
            ):
                if type(value) not in {int, float} or value <= 0:
                    raise ValueError("PHASE18_INTAKE_POSITIVE_QUANTITY:" + group + "." + key)
    arch = data["hardware"]["architecture"]
    if arch is not None and arch not in {"x86_64", "aarch64", "arm64"}:
        raise ValueError("PHASE18_INTAKE_ARCHITECTURE")
    for key in ("source_sha256", "dependency_lock_sha256"):
        value = data["agent"][key]
        if value is not None and (
            not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
        ):
            raise ValueError("PHASE18_INTAKE_HASH:" + key)
    models = data["agent"]["model_files"]
    if models is not None:
        if not isinstance(models, list) or any(
            not isinstance(m, dict)
            or not m.get("path")
            or not re.fullmatch(r"[a-f0-9]{64}", m.get("sha256", ""))
            for m in models
        ):
            raise ValueError("PHASE18_INTAKE_MODEL_HASH")
    resolution = data["sensors"]["resolution"]
    if resolution is not None and (
        not isinstance(resolution, list)
        or len(resolution) != 2
        or any(type(v) is not int or v <= 0 for v in resolution)
    ):
        raise ValueError("PHASE18_INTAKE_RESOLUTION")
    return {
        "schema_valid": True,
        "missing": missing,
        "hardware_fit": "UNKNOWN",
        "execution_authority": False,
        "real_device_verified": False,
        "status": "INPUTS_INCOMPLETE"
        if missing
        else "INPUTS_PRESENT_COMPATIBILITY_AND_APPROVAL_STILL_REQUIRED",
    }


def evaluate(items: dict[str, dict]) -> dict:
    """No ARM64 coupling and no historical-to-current execution promotion."""
    outcomes = {}
    for key in REQUIRED_X86:
        row = items.get(key, {})
        outcomes[key] = row.get("status", "UNKNOWN")
        if row.get("status") == "PASS" and (
            (
                not isinstance(row.get("evidence_sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["evidence_sha256"])
            )
            or row.get("scope")
            not in {"CURRENT_OFFLINE_CONTRACT", "CURRENT_LIVE", "HISTORICAL_PINNED_LIVE"}
        ):
            outcomes[key] = "UNKNOWN"
        if key in {
            "HARDWARE_PROFILE_ACCEPTED",
            "COMPATIBILITY_ACCEPTED",
            "HARNESS_GENERATION_ACCEPTED",
        } and row.get("scope") not in {"CURRENT_OFFLINE_CONTRACT", "CURRENT_LIVE"}:
            outcomes[key] = "UNKNOWN_CURRENT_CONTRACT_REQUIRED"
        if (
            key in {"AGENT_STANDALONE_ACCEPTED", "SCHEDULER_ACCEPTED", "LIFECYCLE_ACCEPTED"}
            and row.get("scope") != "CURRENT_LIVE"
        ):
            outcomes[key] = "BLOCKED_CURRENT_REVISION_LIVE_REQUIRED"
    blockers = [k for k in REQUIRED_X86 if outcomes[k] != "PASS"]
    return {
        "items": outcomes,
        "X86_CORE_ACCEPTED": "ACCEPTED" if not blockers else "BLOCKED",
        "x86_blockers": blockers,
        "arm64_is_independent": True,
        "PORTING_SUPPORT_PARTIAL": "PARTIAL_ARM64_RUNTIME_BLOCKED",
        "Phase6A": "BLOCKED / INCONCLUSIVE",
        "OPTIMIZATION_VERIFIED": "HOLD",
        "execution_authority": False,
    }


def onboard(output: Path) -> dict:
    """Fresh static onboarding for the original MOG2; no source modification/import."""
    project = Path.cwd()
    old_review = (
        project
        / "artifacts/phase16-k-integrated-standalone-20261028/approval-final/execution-approval-request.json"
    )
    review = json.loads(old_review.read_bytes())
    scope = review["scope"]
    original = AgentRegistration.model_validate_json(Path(scope["original_manifest"]).read_bytes())
    workflow.verify_agent(original)
    request = {
        key: getattr(original, key)
        for key in AgentRegistrationInput.model_fields
        if hasattr(original, key)
    }
    request.update(
        requirements=original.analysis.requirements,
        excluded_directories=original.analysis.source.excluded_directories,
        resource_files=tuple(original.supplemental_files),
    )
    profile = HardwareRegistration.model_validate_json(
        (
            project / "artifacts/phase17-edge-adaptation-20261029/x86_64/hardware-profile.json"
        ).read_bytes()
    )
    path = workflow.create_project(
        project, output, "Phase18 CURRENT_OFFLINE onboarding only; no Agent execution"
    )
    workflow.register_agent(path, AgentRegistrationInput.model_validate(request))
    workflow.register_hardware(path, profile)
    state = workflow.prepare_adaptation(path)
    plan = workflow.load_adaptation_plan(state)
    if state.agent.analysis.source.file_hashes != original.analysis.source.file_hashes:
        raise ValueError("PHASE18_ORIGINAL_SOURCE_CHANGED")
    generated = ContainerHarnessBuilder().verify(Path(scope["harness_package"]))
    static_lock = verify_static_lock(Path(scope["static_lock_path"]), LOCK_SHA256)
    runtime = verify_tree(Path(scope["runtime_root"]), review["runtime_manifest"])
    result = {
        "scope": "CURRENT_OFFLINE_ONBOARDING_AND_ARTIFACT_VERIFICATION_NOT_LIVE",
        "state_path": str(path),
        "state_sha256": sha(path),
        "agent_source_sha256": state.agent.analysis.source.content_sha256,
        "agent_id": str(state.agent.analysis.agent_id),
        "hardware_kind": profile.target.kind,
        "requirements_source_bound": plan.requirements.agent_source_sha256
        == state.agent.analysis.source.content_sha256,
        "dimensions": {
            key: value.model_dump(mode="json") for key, value in plan.dimensions.items()
        },
        "generation": plan.generation,
        "generated_harness_verified": str(generated.harness_id),
        "generated_harness_manifest_sha256": sha(Path(scope["harness_package"]) / "manifest.json"),
        "static_dependency_lock": static_lock,
        "static_dependency_lock_sha256": LOCK_SHA256,
        "runtime_payload_integrity": runtime,
        "actual_agent_runs": 0,
        "execution_authority": False,
    }
    save(output, "phase18-onboarding-result.json", result)
    return result


def restore_onboard(output: Path) -> dict:
    result = json.loads((output / "phase18-onboarding-result.json").read_bytes())
    state = workflow.load_project(Path(result["state_path"]))
    workflow.verify_agent(state.agent)
    if sha(Path(result["state_path"])) != result["state_sha256"]:
        raise ValueError("PHASE18_OFFLINE_STATE_CHANGED")
    with SQLiteHarnessStateStore(Path(result["state_path"]), read_only=True) as store:
        if store.load().reports != state.reports:
            raise ValueError("PHASE18_OFFLINE_AUDIT_CHANGED")
    return {
        "read_only": True,
        "verified": True,
        "agent_source_verified": True,
        "source_sha256": state.agent.analysis.source.content_sha256,
        "checkpoint_artifacts": len(state.artifacts),
        "execution_authority": False,
    }


def freeze_reports(output: Path) -> dict:
    from scripts.prepare_final_acceptance import EVIDENCE

    files = {}
    for relative in EVIDENCE.values():
        files[relative] = sha(relative)
    roots = [
        (
            Path("artifacts/phase16-l-cfr-continuation-20261029/approval-final"),
            "camera-e2e-final-report.json",
            "evidence_hashes",
            "execution",
        ),
        (
            Path("artifacts/phase17-r1-validation-20261029/review-procfs-recovery-r3"),
            "live-final-report.json",
            "artifact_sha256",
            "",
        ),
        (
            Path("artifacts/phase17-r2-r3-lifecycle-porting-20261029/review-final-r2"),
            "live-final-report.json",
            "evidence_sha256",
            "",
        ),
        (
            Path("artifacts/phase17-r4-mid-processing-20261029/review-final"),
            "live-final-report.json",
            "evidence_sha256",
            "",
        ),
    ]
    for root, report, key, prefix in roots:
        path = root / report
        files[str(path)] = sha(path)
        document = json.loads(path.read_bytes())
        for name, digest in document[key].items():
            target = root / prefix / name
            if (
                report == "live-final-report.json"
                and key == "artifact_sha256"
                and name == "aggregate.json"
            ):
                target = root / "execution/aggregate/aggregate.json"
            files[str(target)] = digest
    # The newly acquired Debian metadata is a separate ARM64 evidence scope.
    index = Path(
        "artifacts/phase17-r13-overnight-20261029/review-metadata-final-r2/metadata-live-evidence-index.json"
    )
    files[str(index)] = sha(index)
    result = verify_files(Path.cwd(), files)
    save(output, "historical-evidence-manifest.json", files)
    save(output, "historical-evidence-verification.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=("onboard", "restore-onboard", "freeze-reports", "validate-intake")
    )
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.mode == "onboard":
        result = onboard(args.path.absolute())
    elif args.mode == "restore-onboard":
        result = restore_onboard(args.path.absolute())
    elif args.mode == "freeze-reports":
        result = freeze_reports(args.path.absolute())
    else:
        result = validate_intake(json.loads(args.path.read_bytes()))
    print(json.dumps(result))
