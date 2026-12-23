"""Onboarding composes real static modules; Agent code and Docker never execute."""

import hashlib
import json
from pathlib import Path

import pytest
from tests.unit.test_px4_local_runtime_image import local_case as local_case
from tests.unit.test_simulation_incubation import simulation_request as simulation_request

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.user_incubation import (
    AgentRegistrationInput,
    HardwareRegistration,
)
from adaptive_agent_harness.interactive_cli import incubation_console
from adaptive_agent_harness.onboarding_cli import dispatch, main
from adaptive_agent_harness.orchestration.simulation_incubation import (
    checkpoint_simulation,
    prepare_simulation_incubation,
)
from adaptive_agent_harness.orchestration.user_incubation import (
    COMMANDS,
    bind_user_map,
    create_project,
    export_porting,
    generate_harness,
    load_project,
    prepare_simulation,
    project_view,
    register_agent,
    register_hardware,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


@pytest.fixture
def project(container_inputs, tmp_path):
    profile, target, host, _, harness = container_inputs
    repo = tmp_path / "repo"
    repo.mkdir()
    state = create_project(repo, repo / "artifacts/workspace", "User-defined task")
    request = AgentRegistrationInput(
        kind="PYTHON",
        source_root=profile.source.root,
        entrypoint="app.py",
        argv=harness.argv,
        image=harness.image,
        requirements=profile.requirements,
        source_complete=known(True, "Explicit payload declaration"),
        network_required=known(False, "Read-only trial"),
    )
    return state, request, HardwareRegistration(target=target), host


def populated(case):
    path, request, hardware, host = case
    register_agent(path, request)
    register_hardware(path, hardware)
    generate_harness(path, cpu=2.0, ram_bytes=2**30, host=host)
    return load_project(path)


def test_file_cli_harness_copies_explicit_config_without_changing_agent(project):
    path, request, hardware, host = project
    source = Path(request.source_root)
    (source / "settings.json").write_text('{"threshold": 7}')
    before = (source / "app.py").read_bytes()
    request = request.model_copy(
        update={
            "input_transport": "FILE_CLI",
            "output_transport": "FILES",
            "working_directory": known("/work", "Native CLI relative output directory"),
            "resource_files": ("settings.json",),
        }
    )
    state = populated((path, request, hardware, host))
    assert (source / "app.py").read_bytes() == before
    assert (
        Path(state.harness.package_directory, "agent/settings.json").read_text()
        == '{"threshold": 7}'
    )
    assert state.harness.specification.working_directory.value == "/work"
    assert state.agent.input_transport == "FILE_CLI"
    view = project_view(state, "/simulation")["data"]
    assert view["readiness"] == "BLOCKED"
    assert "SIMULATION_IO_TRANSPORT_ADAPTER_REQUIRED" in view["blockers"]
    assert "adapters" in project_view(state)["data"]["next"]
    state = export_porting(path)
    manifest = json.loads(Path(state.porting_manifest_path).read_bytes())
    assert manifest["input_transport"] == "FILE_CLI"
    assert manifest["output_transport"] == "FILES"
    assert manifest["device_execution_verified"] is False


@pytest.mark.parametrize(
    "input_transport,output_transport",
    [
        ("FILE_CLI", "JSONL_STDOUT"),
        ("JSONL_STDIN", "FILES"),
        ("JSONL_STDIN", "JSON_DOCUMENT_STDOUT"),
    ],
)
def test_explicit_transport_cannot_be_promoted_by_declaring_px4_topics(
    project, input_transport, output_transport
):
    path, request, hardware, host = project
    request = request.model_copy(
        update={
            "input_transport": input_transport,
            "output_transport": output_transport,
            "input_topics": {"/fmu/out/vehicle_status": "px4_msgs/msg/VehicleStatus"},
        }
    )
    populated((path, request, hardware, host))
    with pytest.raises(ValueError, match="SIMULATION_IO_TRANSPORT_ADAPTER_REQUIRED"):
        prepare_simulation(path, Path("/nonexistent-runtime-state.sqlite"))
    assert load_project(path).simulation_state_path is None


def test_legacy_agent_serialization_does_not_add_transport_claims(project):
    path, request, _, _ = project
    assert "input_transport" not in request.model_dump(mode="json")
    assert "output_transport" not in request.model_dump(mode="json")
    state = register_agent(path, request)
    assert "working_directory" not in state.agent.model_dump(mode="json")


def test_explicit_output_exclusion_is_preserved_through_harness_and_revalidation(project):
    from adaptive_agent_harness.analyzer import AgentAnalyzer

    path, request, hardware, host = project
    source = Path(request.source_root)
    output = source / "outputs"
    output.mkdir()
    (output / "not_runtime.py").symlink_to(source / "absent")
    # Default validation still rejects this tree; an explicit selection does not follow it.
    with pytest.raises(ValueError):
        register_agent(path, request)
    selected = request.model_copy(update={"excluded_directories": ("outputs",)})
    state = populated((path, selected, hardware, host))
    assert state.agent.analysis.source.excluded_directories == ("outputs",)
    assert state.harness.agent.source.excluded_directories == ("outputs",)
    assert not any("outputs/" in name for name in state.agent.analysis.source.file_hashes)
    verify_onboarding(PortingManager(), state.harness)
    assert "outputs" not in AgentAnalyzer.EXCLUDED


@pytest.mark.parametrize("selection", ["..", "outputs/private", "/tmp"])
def test_source_scope_exclusion_cannot_escape_or_change_source_root(project, selection):
    path, request, _, _ = project
    with pytest.raises(ValueError, match="SOURCE_EXCLUSION"):
        register_agent(path, request.model_copy(update={"excluded_directories": (selection,)}))
    assert load_project(path).agent is None


@pytest.mark.parametrize("fault", ["symlink", "hardlink", "excluded"])
def test_explicit_resources_fail_closed_and_keep_original_source(project, fault):
    import os

    path, request, _, _ = project
    source = Path(request.source_root)
    payload = source / "config.json"
    if fault == "symlink":
        payload.symlink_to(source / "app.py")
    elif fault == "hardlink":
        os.link(source / "app.py", payload)
    else:
        payload = source / ".env.private"
        payload.write_text("never package")
    before = (source / "app.py").read_bytes()
    with pytest.raises(ValueError):
        register_agent(path, request.model_copy(update={"resource_files": (payload.name,)}))
    assert (source / "app.py").read_bytes() == before
    assert load_project(path).agent is None


def test_full_static_flow_packages_original_without_execution_and_restores(project):
    path, request, _, _ = project
    before = Path(request.source_root, "app.py").read_bytes()
    state = populated(project)
    verify_onboarding(PortingManager(), state.harness)
    assert state.harness.specification.compatibility.verdict == "FIT"
    assert Path(state.harness.package_directory, "agent/app.py").read_bytes() == before
    state = export_porting(path)
    manifest = json.loads(Path(state.porting_manifest_path).read_text())
    assert manifest["device_execution_verified"] is False
    assert manifest["arm64_execution_verified"] is False
    assert manifest["execution_authority"] is False
    assert manifest["rollback_executed"] is False
    assert load_project(path) == state
    for command in COMMANDS:
        view = project_view(state, command)
        assert view["execution_authority"] is False
        assert view["current_liveness"] == "UNKNOWN"
    assert Path(request.source_root, "app.py").read_bytes() == before


@pytest.mark.parametrize("cache", [".uv-cache", "dist", ".ruff_cache"])
def test_analysis_and_registration_ignore_tool_cache_links(project, cache):
    path, request, _, _ = project
    root = Path(request.source_root)
    baseline = register_agent(path, request).agent.analysis.source.file_hashes
    # Exercise the same immutable source against a fresh registration workspace.
    extra = root / cache
    extra.mkdir()
    (extra / "linked.py").symlink_to(root / "app.py")
    from adaptive_agent_harness.analyzer import AgentAnalyzer
    from adaptive_agent_harness.porting.onboarding import validate_source_directory

    validate_source_directory(root)
    assert AgentAnalyzer().analyze(root).source.file_hashes == baseline
    fresh = create_project(
        path.parent.parent, path.parent.parent / "artifacts/fresh", "Cache check"
    )
    state = register_agent(fresh, request)
    assert state.agent.analysis.source.file_hashes == baseline
    assert f"{cache}/linked.py" not in state.agent.supplemental_files


@pytest.mark.parametrize("cache", [".uv-cache", "dist", ".agents", ".env-private"])
def test_excluded_entrypoint_cannot_be_packaged_as_supplemental_source(project, cache):
    path, request, _, _ = project
    root = Path(request.source_root)
    (root / cache).mkdir()
    (root / cache / "private.py").write_text("raise RuntimeError('must not execute')")
    with pytest.raises(
        ValueError, match="ONBOARDING_EXCLUDED_ENTRYPOINT|safe relative source path"
    ):
        register_agent(path, request.model_copy(update={"entrypoint": f"{cache}/private.py"}))
    assert load_project(path).agent is None


def test_existing_uv_lock_is_bound_copied_and_rechecked(project):
    path, request, _, _ = project
    lock = Path(request.source_root) / "uv.lock"
    lock.write_text("version = 1\nrevision = 3\n")
    state = populated(project)
    assert (
        state.agent.supplemental_files["uv.lock"] == hashlib.sha256(lock.read_bytes()).hexdigest()
    )
    assert (
        Path(state.harness.package_directory) / "agent/uv.lock"
    ).read_bytes() == lock.read_bytes()
    lock.write_text("version = 2\n")
    with pytest.raises(ValueError, match="ONBOARDING_SOURCE_CHANGED"):
        export_porting(path)
    assert not (path.parent / "porting-manifest.json").exists()


def test_non_ros_agent_views_explain_simulation_and_dependency_boundary(project):
    path, _, _, _ = project
    state = populated(project)
    original = path.read_bytes()
    view = project_view(state, "/simulation")
    assert view["data"]["readiness"] == "BLOCKED"
    assert view["data"]["blockers"] == [
        "ROS2_TOPIC_INPUT_NOT_DECLARED",
        "SEMANTIC_ADAPTER_REQUIRED",
    ]
    assert view["execution_authority"] is False
    porting = project_view(state, "/porting-status")
    assert porting["data"]["environment_readiness"] == state.harness.environment.readiness
    assert path.read_bytes() == original


@pytest.mark.parametrize("change", ["source", "manifest", "package", "new_source"])
def test_tamper_blocks_export_without_success_receipt(project, change):
    path, request, _, _ = project
    state = populated(project)
    if change == "source":
        Path(request.source_root, "app.py").write_text("# changed")
    elif change == "new_source":
        Path(request.source_root, "added.py").write_text("# new source")
    elif change == "package":
        Path(state.harness.package_directory, "agent/app.py").write_text("# changed")
    else:
        Path(state.workspace_root, "agent-manifest.json").write_text("{}")
    with pytest.raises((ValueError, RuntimeError)):
        export_porting(path)
    assert not Path(state.workspace_root, "porting-manifest.json").exists()


@pytest.mark.parametrize("boundary", ["symlink", "hardlink", "overlap", "fixture_origin"])
def test_source_boundary_rejects_unsafe_registration(project, boundary):
    path, req, _, _ = project
    root = Path(req.source_root)
    if boundary == "symlink":
        (root / "link.py").symlink_to(root / "app.py")
    elif boundary == "hardlink":
        (root / "link.py").hardlink_to(root / "app.py")
    elif boundary == "overlap":
        req = req.model_copy(update={"source_root": str(path.parent)})
    else:
        root = Path(load_project(path).project_root) / "tests/fixtures/user"
        root.mkdir(parents=True)
        (root / "app.py").write_text("# fixture")
        req = req.model_copy(update={"source_root": str(root)})
    with pytest.raises(ValueError):
        register_agent(path, req)
    state = load_project(path)
    assert state.agent is None
    assert state.reports.audit[-1].kind == "ERROR"


@pytest.mark.parametrize("kind", ["PYTHON", "ROS2", "CONTAINER"])
def test_agent_variants_keep_metadata_and_unknown_runtime(project, kind):
    path, req, _, _ = project
    root = Path(req.source_root)
    (root / "package.xml").write_text("<package><name>robot</name><depend>rclpy</depend></package>")
    (root / "Dockerfile").write_text("FROM offline-base\n")
    req = req.model_copy(update={"kind": kind})
    state = register_agent(path, req)
    assert state.agent.kind == kind
    assert state.agent.dependency_metadata == ("rclpy",)
    assert "package.xml" in state.agent.supplemental_files
    assert "Dockerfile" in state.agent.supplemental_files
    assert state.agent.execution_verified is False


def test_ros_external_entity_rejected(project):
    path, req, _, _ = project
    Path(req.source_root, "package.xml").write_text(
        '<!DOCTYPE a [<!ENTITY e SYSTEM "file:///etc/passwd">]><package/>'
    )
    with pytest.raises(ValueError, match="EXTERNAL_ENTITY"):
        register_agent(path, req)


def test_dependencies_remain_unverified_without_installation(project):
    path, req, _, _ = project
    Path(req.source_root, "pyproject.toml").write_text(
        '[project]\nname="test"\nrequires-python=">=3.12,<3.13"\ndependencies=["numpy==2.0.0"]\n'
    )
    state = populated(project)
    assert state.harness.specification.installation.mode == "PREINSTALLED"
    assert state.harness.environment.readiness == "ENVIRONMENT_NOT_READY"
    assert "PREINSTALLED_DEPENDENCIES_UNKNOWN" in state.harness.blockers


@pytest.mark.parametrize("cpu,ram", [(3.0, 2**30), (2.0, 4 * 2**30), (0.0, 2**30)])
def test_dev_test_caps_checked_before_materialization(project, cpu, ram):
    path, req, hw, host = project
    register_agent(path, req)
    register_hardware(path, hw)
    with pytest.raises(ValueError, match="RESOURCE_CEILING"):
        generate_harness(path, cpu=cpu, ram_bytes=ram, host=host)
    assert not (path.parent / "packages").exists()


def test_registration_is_not_replaceable_and_error_is_audited(project):
    path, req, _, _ = project
    state = register_agent(path, req)
    with pytest.raises(ValueError, match="ALREADY_REGISTERED"):
        register_agent(path, req)
    after = load_project(path)
    assert after.agent == state.agent
    assert after.reports.audit[:-1] == state.reports.audit
    assert after.reports.audit[-1].kind == "ERROR"


def test_writer_busy_preserves_state(project):
    path, req, _, _ = project
    with SQLiteHarnessStateStore(path):
        with pytest.raises(RuntimeError, match="BUSY"):
            register_agent(path, req)
    assert load_project(path).agent is None


def test_user_map_static_binding_never_claims_live(project):
    from adaptive_agent_harness.contracts.user_world import GazeboWorldCapabilities

    path, _, _, _ = project
    repo = Path(load_project(path).project_root)
    (repo / "maps").mkdir()
    world = repo / "maps/user.sdf"
    world.write_text('<sdf version="1.9"><world name="user"/></sdf>')
    before = world.read_bytes()
    state = bind_user_map(path, "user.sdf", GazeboWorldCapabilities(sdf_versions=("1.9",)))
    assert state.world_origin == "USER"
    assert project_view(state, "/maps")["data"]["user_map_live"] == "NOT_TESTED"
    assert world.read_bytes() == before


def test_cli_flags_and_tui_share_dispatch_without_json_editing(project, monkeypatch, capsys):
    path, req, _, _ = project
    register_agent(path, req)
    result = dispatch(
        [
            "hardware",
            "register",
            "--name",
            "Declared edge",
            "--architecture",
            "aarch64",
            "--cores",
            "4",
            "--ram-gib",
            "8",
            "--os",
            "Linux",
        ],
        state_path=path,
    )
    assert (
        result["data"]["target"]["hardware"]["platform"]["architecture"]["evidence"] == "DECLARED"
    )
    assert result["data"]["actual_device_verified"] is False
    assert result["data"]["kernel"]["status"] == "UNKNOWN"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    lines = iter(
        [
            "/project",
            "/agent",
            "/hardware",
            "/harness",
            "/maps",
            "/simulation",
            "/benchmark",
            "/adaptation",
            "/porting-status",
            "/history",
            "/bad",
            "/quit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    assert incubation_console(path) == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert "INCUBATION_ACTION_BLOCKED" in capsys.readouterr().out


def test_show_does_not_create_missing_database(tmp_path, capsys):
    path = tmp_path / "missing.sqlite"
    assert main(["--state", str(path), "show"]) == 2
    assert not path.exists()
    assert json.loads(capsys.readouterr().out)["execution_authority"] is False


def test_schema_flags_preserve_nullable_optional_and_reject_unbound_modifier():
    from adaptive_agent_harness.onboarding_cli import schema

    result = schema(["events:array", "failure:string"], ["failure"], ["failure"], True)
    assert result.allow_extra
    assert result.fields["failure"].nullable
    assert not result.fields["failure"].required
    with pytest.raises(ValueError, match="WITHOUT_FIELD"):
        schema(["events:array"], ["unknown"])


def test_cli_agent_contract_and_tui_mutation_flow(project, monkeypatch):
    path, req, _, host = project
    from adaptive_agent_harness.orchestration import user_incubation

    monkeypatch.setattr(user_incubation, "local_profile", lambda: host)
    dispatch(
        [
            "agent",
            "register",
            "--source",
            req.source_root,
            "--kind",
            "PYTHON",
            "--entrypoint",
            "app.py",
            "--argv",
            "python /opt/agent/app.py",
            "--image",
            req.image.reference,
            "--image-platform",
            "linux/amd64",
            "--python-version",
            "3.12.14",
            "--architecture",
            "x86_64",
            "--os",
            "Linux",
            "--min-cores",
            "1",
            "--min-ram-mib",
            "128",
            "--gpu",
            "no",
            "--cuda",
            "no",
            "--network",
            "no",
            "--output-field",
            "result:number",
            "--health",
            "Output per input",
            "--shutdown",
            "SIGTERM and drain",
            "--source-complete",
        ],
        state_path=path,
    )
    lines = iter(
        [
            "/hardware register --name edge --architecture x86_64 --cores 4 --ram-gib 4 --os Linux --docker yes --gpu no --python-version 3.12.14",
            "/harness generate --cpu 2 --ram-mib 1024",
            "/porting-status prepare",
            "/history",
            "/quit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(lines))
    assert incubation_console(path) == 0
    state = load_project(path)
    assert state.harness.specification.compatibility.verdict == "FIT"
    assert state.porting_manifest_path
    assert len(state.reports.audit) == 5


def test_receipt_failure_never_persists_success(project, monkeypatch):
    from adaptive_agent_harness.orchestration import user_incubation

    path, req, _, _ = project
    real_publish = user_incubation.publish_private_json

    def fail_receipt(path, value):
        if path.name.startswith("receipt-"):
            raise OSError("synthetic receipt failure")
        return real_publish(path, value)

    monkeypatch.setattr(user_incubation, "publish_private_json", fail_receipt)
    with pytest.raises(OSError):
        register_agent(path, req)
    state = load_project(path)
    assert state.agent is None
    assert state.reports.audit[-1].kind == "ERROR"
    assert not list(path.parent.glob("receipt-*.json"))
    assert list(path.parent.glob("failure-*.json"))


@pytest.mark.parametrize("case", ["traversal", "existing", "outside", "symlink"])
def test_workspace_path_failures_preserve_existing_files(tmp_path, case):
    repo = tmp_path / "repo"
    repo.mkdir()
    output = repo / "artifacts/fresh"
    if case == "traversal":
        output = repo / "artifacts/../maps/unwanted"
    elif case == "outside":
        output = tmp_path / "outside"
    elif case == "existing":
        output.mkdir(parents=True)
        (output / "keep").write_text("keep")
    else:
        (repo / "artifacts").mkdir()
        output.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        create_project(repo, output, "test")
    assert not (repo / "maps").exists()
    if case == "existing":
        assert (output / "keep").read_text() == "keep"


def test_no_benchmark_request_cannot_be_evaluated(simulation_request):
    from adaptive_agent_harness.orchestration.simulation_incubation import (
        evaluate_simulation_adaptation,
    )

    request = simulation_request.model_copy(
        update={
            "benchmark_requested": False,
            "baseline": simulation_request.baseline.model_copy(
                update={"warmups": 0, "repetitions": 1}
            ),
        }
    )
    state = prepare_simulation_incubation(request)
    assert request.model_dump(mode="json")["benchmark_requested"] is False
    assert "benchmark_requested" not in simulation_request.model_dump(mode="json")
    with pytest.raises(ValueError, match="BENCHMARK_NOT_REQUESTED"):
        evaluate_simulation_adaptation(state, (), ())


def test_simulation_user_contract_prepares_blocked_review_not_live(
    project, simulation_request, tmp_path
):
    path, req, hw, host = project
    req = req.model_copy(
        update={
            "kind": "ROS2",
            "image": simulation_request.harness_request.image,
            "argv": simulation_request.agent.argv,
            "input_topics": simulation_request.agent.input_topics,
            "output_schema": DataSchema(fields={"status": DataField(type="string")}),
        }
    )
    populated((path, req, hw, host))
    template = tmp_path / "template"
    template.mkdir(mode=0o700)
    checkpoint_simulation(
        prepare_simulation_incubation(simulation_request), template / "state.sqlite"
    )
    state = prepare_simulation(path, template / "state.sqlite")
    review = json.loads(Path(state.simulation_review_path).read_text())
    assert review["status"] == "BLOCKED"
    assert review["actual_runs"] == 0
    assert not review["execution_authority"]
    assert state.world_origin == "VERIFIED_DEFAULT"
    assert project_view(state, "/simulation")["data"]["user_agent_live"] == "NOT_TESTED"


def test_data_fit_blocks_harness_on_missing_required_sensor_and_restores(project):
    from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
    from adaptive_agent_harness.orchestration.user_incubation import (
        core_fit,
        register_sensor_contract,
    )

    path, request, hardware, host = project
    register_agent(path, request)
    register_hardware(path, hardware)
    register_sensor_contract(path, requirement=SensorRequirement(name="camera", kind="IMAGE"))
    register_sensor_contract(
        path,
        source=SensorProvision(
            name="absent", kind="IMAGE", available=known(False, "Declared missing")
        ),
        bind_to="camera",
        inventory_complete=known(True, "Declared complete inventory"),
    )
    before = path.read_bytes()
    state = load_project(path)
    assert state.data_compatibility.verdict == "INCOMPATIBLE"
    assert core_fit(state)["execution_feasibility"] == "BLOCKED"
    assert project_view(state, "/simulation")["data"]["readiness"] == "BLOCKED"
    with pytest.raises(ValueError, match="DATA_FIT_INCOMPATIBLE"):
        generate_harness(path, cpu=2, ram_bytes=2**30, host=host)
    assert path.read_bytes() == before and load_project(path).harness is None
    with SQLiteHarnessStateStore(path, read_only=True) as reader:
        restored = reader.load()
    assert restored.data_compatibility == state.data_compatibility
    assert list(Path(state.workspace_root).glob("sensor-data-contract-*.json"))


def test_tui_data_registration_reuses_dispatch_and_shows_unknown_without_device(
    project, monkeypatch, capsys
):
    path, request, hardware, _ = project
    register_agent(path, request)
    register_hardware(path, hardware)
    commands = iter(
        [
            "/agent data require --name camera --kind IMAGE --transport ROS2_READ_ONLY",
            "/hardware data provide --name declared-camera --kind IMAGE --sensor camera --topic /image --message-type sensor_msgs/msg/Image --for-input camera",
            "/hardware",
            "/simulation",
            "/quit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(commands))
    assert incubation_console(path) == 0
    state = load_project(path)
    assert state.data_compatibility.verdict == "UNKNOWN"
    assert state.data_profile.sources[0].available.value is None
    assert state.data_profile.sources[0].topic.evidence.value == "DECLARED"
    assert "DATA_FIT" in capsys.readouterr().out


def test_sensor_plan_is_carried_into_package_and_porting_without_runtime_pass(project):
    from adaptive_agent_harness.contracts.sensors import SensorRequirement
    from adaptive_agent_harness.orchestration.user_incubation import register_sensor_contract

    path, request, hardware, host = project
    register_agent(path, request)
    register_hardware(path, hardware)
    register_sensor_contract(path, requirement=SensorRequirement(name="camera", kind="IMAGE"))
    state = generate_harness(path, cpu=2, ram_bytes=2**30, host=host)
    contract = json.loads(Path(state.workspace_root, "runtime-contract.json").read_text())
    assert contract["core_fit"]["DATA_FIT"] == "UNKNOWN"
    assert contract["resources_enforced"] is False
    state = export_porting(path)
    manifest = json.loads(Path(state.porting_manifest_path).read_bytes())
    assert manifest["core_fit"]["execution_feasibility"] == "UNKNOWN"
    assert manifest["sensor_binding"]["execution_authority"] is False
    with pytest.raises(ValueError, match="FROZEN"):
        register_sensor_contract(path, requirement=SensorRequirement(name="another", kind="IMAGE"))


def test_direct_sensor_contract_is_not_live_sensor_binding_authority(project):
    from tests.unit.test_sensor_data import endpoints

    from adaptive_agent_harness.orchestration.user_incubation import register_sensor_contract

    path, request, hardware, host = project
    register_agent(path, request)
    register_hardware(path, hardware)
    requirement, source = endpoints()
    register_sensor_contract(path, requirement=requirement)
    register_sensor_contract(path, source=source, bind_to=requirement.name)
    state = generate_harness(path, cpu=2, ram_bytes=2**30, host=host)
    assert state.data_compatibility.verdict == "DIRECT"
    with pytest.raises(ValueError, match="SENSOR_RUNTIME_BINDING_NOT_VERIFIED"):
        prepare_simulation(path, Path("/does-not-exist.sqlite"))
