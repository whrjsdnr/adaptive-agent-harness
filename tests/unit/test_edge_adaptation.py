"""Offline composition fixtures: no Agent, Docker, network or emulator execution."""

import hashlib
from pathlib import Path

import pytest
from tests.unit.test_user_incubation import project as project

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.edge_adaptation import (
    EdgeAdaptationPlan,
    EdgePreparationRequest,
    LocalDependencyInput,
)
from adaptive_agent_harness.contracts.environment import CompatibilityTarget
from adaptive_agent_harness.contracts.sensors import DroneDataProfile, SensorRequirement
from adaptive_agent_harness.contracts.user_incubation import HardwareRegistration
from adaptive_agent_harness.onboarding_cli import dispatch
from adaptive_agent_harness.orchestration import user_incubation as workflow
from adaptive_agent_harness.porting.edge_adaptation import prepare_edge_plan
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def populated(project):
    path, request, hardware, host = project
    workflow.register_agent(path, request)
    workflow.register_hardware(path, hardware)
    return path, workflow.load_project(path), host


def test_prepare_composes_existing_plans_with_unknowns_and_no_execution(project):
    path, state, _ = populated(project)
    before = Path(state.agent.source_root, state.agent.entrypoint).read_bytes()
    updated = workflow.prepare_adaptation(path)
    plan = workflow.load_adaptation_plan(updated)
    assert plan.hardware.target.kind == "RESOURCE_SIMULATION"
    assert workflow.load_project(path).hardware.target.kind == state.hardware.target.kind
    assert plan.requirements.agent_source_sha256 == state.agent.analysis.source.content_sha256
    assert plan.hardware_plan.compatibility.execution_verified is False
    assert plan.adaptation.agent_code_change_proposed is False
    assert plan.dependencies is None and plan.dimensions["ABI_FIT"].verdict == "UNKNOWN"
    assert plan.generation != "STATIC_READY"
    assert plan.benchmark["minimum_replay_runs"] == 22
    assert not plan.benchmark["budget_fit"] and all(
        v is None for v in plan.benchmark["metrics"].values()
    )
    assert not plan.execution_authority and not plan.optimization_verified
    assert not plan.porting["arm64_porting_ready"]
    assert Path(state.agent.source_root, state.agent.entrypoint).read_bytes() == before
    assert workflow.project_view(updated, "/adaptation")["data"]["generation"] == plan.generation
    with SQLiteHarnessStateStore(path, read_only=True) as store:
        assert (
            store.load().artifacts[updated.adaptation_plan_path]
            == hashlib.sha256(
                Path(updated.workspace_root, updated.adaptation_plan_path).read_bytes()
            ).hexdigest()
        )


def test_required_incompatible_data_blocks_existing_generator(project):
    path, state, host = populated(project)
    requirement = SensorRequirement(name="camera", kind="IMAGE")
    state = state.model_copy(
        update={
            "sensor_requirements": (requirement,),
            "data_profile": DroneDataProfile(inventory_complete=known(True, "fixture complete")),
        }
    )
    with SQLiteHarnessStateStore(path) as store:
        store.save(state, operation="CHECKPOINT")
    result = workflow.prepare_adaptation(path)
    assert workflow.load_adaptation_plan(result).dimensions["DATA_FIT"].verdict == "INCOMPATIBLE"
    with pytest.raises(ValueError, match="EDGE_COMPATIBILITY_HARNESS_BLOCKED"):
        workflow.generate_harness(path, cpu=2.0, ram_bytes=2**30, host=host)
    assert workflow.load_project(path).harness is None


def test_arm64_declaration_cannot_reuse_x86_agent_or_attest_device(project):
    _, state, _ = populated(project)
    target = state.hardware.target
    hw = target.hardware.model_copy(
        update={
            "platform": target.hardware.platform.model_copy(
                update={"architecture": known("aarch64", "unavailable target declaration")}
            )
        }
    )
    state = state.model_copy(
        update={"hardware": HardwareRegistration(target=target.model_copy(update={"hardware": hw}))}
    )
    result = prepare_edge_plan(state, EdgePreparationRequest())
    assert result.dimensions["CORE_FIT"].verdict == "INCOMPATIBLE"
    assert result.generation == "BLOCKED"
    assert result.porting["real_device"] == "NOT_VERIFIED"
    assert result.porting["emulated_runtime"] == "NOT_EXECUTED"


def test_dependency_context_cannot_solve_other_target(project):
    _, state, _ = populated(project)
    req = EdgePreparationRequest(
        context=CompatibilityTarget(
            python_version="3.12.14",
            architecture="aarch64",
            compatible_tags=("cp312-cp312-manylinux_2_17_aarch64",),
        )
    )
    with pytest.raises(ValueError, match="ARCHITECTURE_MISMATCH"):
        prepare_edge_plan(state, req)


def test_pinned_dependency_hash_failure_precedes_parsing(project, tmp_path):
    _, state, _ = populated(project)
    version = next(r.version.value for r in state.hardware.target.runtimes if r.name == "python")
    lock = tmp_path / "uv.lock"
    lock.write_text("not a lock")
    req = EdgePreparationRequest(
        context=CompatibilityTarget(python_version=version, compatible_tags=("py3-none-any",)),
        locks=(LocalDependencyInput(path=str(lock), sha256="a" * 64),),
    )
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        prepare_edge_plan(state, req)


def test_missing_transitive_artifacts_stay_unknown(project, tmp_path):
    _, state, _ = populated(project)
    version = next(r.version.value for r in state.hardware.target.runtimes if r.name == "python")
    # No fabricated closure for the existing Fixture's declared requirements.
    result = prepare_edge_plan(
        state,
        EdgePreparationRequest(
            context=CompatibilityTarget(python_version=version, compatible_tags=("py3-none-any",))
        ),
    )
    assert result.dependencies is not None
    if result.dependencies.missing or result.dependencies.unknowns:
        assert result.dimensions["PORTABILITY_FIT"].verdict == "UNKNOWN"


def test_plan_cannot_be_relabelled_ready_when_unknown(project):
    _, state, _ = populated(project)
    plan = prepare_edge_plan(state, EdgePreparationRequest())
    with pytest.raises(ValueError, match="UNKNOWN_IS_NOT_READY|INCOMPATIBLE_GENERATION"):
        EdgeAdaptationPlan.model_validate({**plan.model_dump(), "generation": "STATIC_READY"})
    with pytest.raises(ValueError, match="SIX_DIMENSIONS"):
        EdgeAdaptationPlan.model_validate({**plan.model_dump(), "dimensions": {}})


def test_source_mutation_and_artifact_tampering_block_restore(project):
    path, state, _ = populated(project)
    state = workflow.prepare_adaptation(path)
    artifact = Path(state.workspace_root, state.adaptation_plan_path)
    before = artifact.read_bytes()
    artifact.write_bytes(before + b" ")
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        workflow.load_project(path)
    artifact.write_bytes(before)
    Path(state.agent.source_root, state.agent.entrypoint).write_text('print("changed")')
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        workflow.load_adaptation_plan(state)


def test_old_plan_rejected_after_hardware_or_sensor_change(project):
    path, _, _ = populated(project)
    state = workflow.prepare_adaptation(path)
    modified = state.model_copy(
        update={
            "hardware": state.hardware.model_copy(update={"network": known("changed", "fixture")})
        }
    )
    with pytest.raises(ValueError, match="INPUT_CHANGED"):
        workflow.load_adaptation_plan(modified)


def test_cli_prepare_inspect_use_same_checkpoint_without_docker(project):
    path, _, _ = populated(project)
    prepared = dispatch(["adaptation", "prepare"], state_path=path)
    restored = dispatch(["adaptation", "inspect", "--state", str(path)])
    assert content_hash(prepared) == content_hash(restored)
    assert restored["evidence_scope"] == "RESOURCE_SIMULATION"


@pytest.mark.parametrize("field,value", [("cpu_frequency_hz", -1), ("power_budget_watts", 0.0)])
def test_invalid_hardware_quantities_rejected(project, field, value):
    _, _, hardware, _ = project
    with pytest.raises(ValueError, match="POSITIVE_HARDWARE|greater than 0"):
        HardwareRegistration.model_validate(
            {**hardware.model_dump(), field: known(value, "fixture")}
        )


def test_vm_requirement_is_not_materialized(project):
    _, state, _ = populated(project)
    state = state.model_copy(
        update={
            "hardware": state.hardware.model_copy(
                update={"kernel": known("known-fixture-kernel", "fixture")}
            )
        }
    )
    result = prepare_edge_plan(state, EdgePreparationRequest(os_kernel_required="different-kernel"))
    assert result.generation in {"VM_REQUIRED_PLAN_ONLY", "BLOCKED"}
    assert result.porting["vm_implementation"] == "NOT_IMPLEMENTED_PLAN_ONLY"


def test_static_harness_generation_reuses_existing_manager_and_keeps_review_state(project):
    path, _, host = populated(project)
    workflow.prepare_adaptation(path)
    state = workflow.generate_harness(path, cpu=2.0, ram_bytes=2**30, host=host)
    assert state.harness is not None
    assert not state.execution_authority
    assert not workflow.load_adaptation_plan(state).execution_authority
    assert Path(state.harness.package_directory, "Dockerfile").is_file()


def test_npu_and_ros_mismatch_do_not_become_fit(project):
    _, state, _ = populated(project)
    state = state.model_copy(
        update={
            "agent": state.agent.model_copy(
                update={
                    "npu_requirement": known("vendor-a", "fixture"),
                    "ros_distribution": known("jazzy", "fixture"),
                }
            )
        }
    )
    hardware = state.hardware.model_copy(
        update={"npu": known("vendor-b", "fixture"), "ros_distribution": known("humble", "fixture")}
    )
    plan = prepare_edge_plan(
        state.model_copy(update={"hardware": hardware}), EdgePreparationRequest()
    )
    assert plan.dimensions["CORE_FIT"].verdict == "INCOMPATIBLE"
    assert plan.dimensions["RUNTIME_FIT"].verdict == "INCOMPATIBLE"
    assert plan.generation == "BLOCKED"


def test_native_wheel_machine_mismatch_is_not_hidden_by_filename(tmp_path):
    import struct
    import zipfile

    from adaptive_agent_harness.porting.edge_adaptation import _native_wheel_snapshot

    path = tmp_path / "fixture-1-cp312-cp312-manylinux_2_17_x86_64.whl"
    data = bytearray(64)
    data[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", data, 18, 183)
    struct.pack_into("<H", data, 54, 56)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("fixture/native.so", data)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="NATIVE_ARCHITECTURE_MISMATCH"):
        _native_wheel_snapshot(path, digest, "x86_64")
    row = _native_wheel_snapshot(path, digest, "aarch64")
    assert next(iter(row.values()))["elf"]["machine"] == 183
    assert next(iter(row.values()))["elf"]["status"] == "NO_DYNAMIC"


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("RECORD", "RECORD"),
        ("ELF", "NATIVE_ARCHITECTURE_MISMATCH"),
        ("content", "PTH|HOOK|CREDENTIAL|credential|Credential"),
    ],
)
def test_real_wheel_checks_fail_before_resolver_or_execution(project, tmp_path, mutation, code):
    from tests.unit.test_vision_wheel_acquisition import wheel

    _, state, _ = populated(project)
    path, artifact = wheel(tmp_path, mutation=mutation)
    version = next(r.version.value for r in state.hardware.target.runtimes if r.name == "python")
    req = EdgePreparationRequest(
        context=CompatibilityTarget(python_version=version, compatible_tags=("py3-none-any",)),
        wheels=(LocalDependencyInput(path=str(path), sha256=artifact["sha256"]),),
    )
    with pytest.raises(ValueError, match=code):
        prepare_edge_plan(state, req)


def test_unknown_target_kernel_does_not_confirm_vm_necessity(project):
    _, state, _ = populated(project)
    result = prepare_edge_plan(state, EdgePreparationRequest(os_kernel_required="6.8"))
    assert result.generation != "VM_REQUIRED_PLAN_ONLY"
    assert result.dimensions["RUNTIME_FIT"].verdict == "UNKNOWN"


def test_requirement_manifest_cannot_be_rebound_to_other_source(project):
    _, state, _ = populated(project)
    plan = prepare_edge_plan(state, EdgePreparationRequest())
    doc = plan.model_dump()
    doc["requirement_manifest"]["source_sha256"] = "c" * 64
    with pytest.raises(ValueError, match="MANIFEST_BINDING"):
        EdgeAdaptationPlan.model_validate(doc)


def test_cli_inspection_cannot_request_generation_or_mutate_database(project):
    path, _, _ = populated(project)
    workflow.prepare_adaptation(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="INSPECT_READ_ONLY"):
        dispatch(
            ["adaptation", "inspect", "--generate-harness", "--cpu", "2", "--ram-mib", "1024"],
            state_path=path,
        )
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
