"""Offline provisioning boundary tests; injected runtime is not SOC execution evidence."""

import hashlib
import json
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import Dependency, ExecutionMode, ResourceLimits
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import (
    DependencyResolution,
    EnvironmentFailure,
    EnvironmentFailureKind,
    EnvironmentSpecification,
    ProvisionApproval,
    ProvisionOperation,
    ValidationStage,
)
from adaptive_agent_harness.contracts.optimization import ExperimentBudget
from adaptive_agent_harness.orchestration.environments import (
    EnvironmentValidationGate,
    HostHarnessManager,
    select_backend,
    suggest_environment_repairs,
)
from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver, inspect_wheel
from adaptive_agent_harness.porting.provisioning import EnvironmentBuilder, exclusive_json


def wheel(root, *, extra=None, requires=()):
    filename = "fixture_dependency-1.0-py3-none-any.whl"
    with zipfile.ZipFile(root / filename, "w") as archive:
        archive.writestr(
            "fixture_dependency/__init__.py",
            'raise RuntimeError("Must never be imported by provisioning")\n',
        )
        archive.writestr(
            "fixture_dependency-1.0.dist-info/METADATA",
            "Metadata-Version: 2.1\nName: fixture-dependency\nVersion: 1.0\n"
            + "".join("Requires-Dist: " + r + "\n" for r in requires),
        )
        if extra:
            archive.writestr(extra, b"outside")
    return filename


@pytest.fixture
def environment_case(tmp_path, agent, target):
    from adaptive_agent_harness.analyzer import AgentAnalyzer

    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text('raise RuntimeError("Never run source")\n')
    agent = AgentAnalyzer().analyze(source)
    managed = tmp_path / "managed"
    managed.mkdir(mode=0o700)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    interpreter = tmp_path / "python3.12"
    interpreter.write_bytes(b"test interpreter identity")
    installer = tmp_path / "uv"
    installer.write_bytes(b"test uv identity")
    filename = wheel(inputs)
    artifact = inspect_wheel(inputs, filename).artifact
    spec = EnvironmentSpecification(
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        source_root=str(source),
        target_sha256=content_hash(target.model_dump(mode="json")),
        backend=ExecutionMode.PYTHON,
        python_version="3.12.14",
        compatible_tags=("py3-none-any",),
        interpreter=str(interpreter),
        interpreter_sha256=hashlib.sha256(interpreter.read_bytes()).hexdigest(),
        installer=str(installer),
        installer_sha256=hashlib.sha256(installer.read_bytes()).hexdigest(),
        dependencies=DependencyResolution(wheels=(artifact,)),
        resource_limits=ResourceLimits(cpu_cores=1.0, ram_bytes=2**28),
    )
    approval = ProvisionApproval(
        approved_by="unit fixture provisioning only",
        specification_sha256=content_hash(spec.model_dump(mode="json")),
        operations=(ProvisionOperation.CREATE, ProvisionOperation.INSTALL),
        budget=ExperimentBudget(max_runs=2, max_total_seconds=20),
    )
    return managed, inputs, spec, approval


class FakePython:
    def __init__(self, *, failure=None, external_path=False):
        self.calls = []
        self.failure = failure
        self.external_path = external_path

    def create(self, uv, interpreter, environment, **kwargs):
        self.calls.append("create")
        self.base_prefix = str(Path(interpreter).parent.parent)
        environment.mkdir()
        (environment / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
        if self.failure == "create":
            raise ValueError("CREATE_FAILED")

    def install(self, uv, environment, requirements, wheelhouse, **kwargs):
        self.calls.append("install")
        assert "--hash=sha256:" in requirements.read_text()
        assert next(wheelhouse.iterdir()).stat().st_mode & 0o777 == 0o444
        if self.failure == "install":
            raise ValueError("INSTALL_FAILED")
        metadata = (
            environment / "lib/python3.12/site-packages/fixture_dependency-1.0.dist-info/METADATA"
        )
        metadata.parent.mkdir(parents=True)
        metadata.write_text("Name: fixture-dependency\nVersion: 1.0\n")

    def attest(self, environment, **kwargs):
        self.calls.append("attest")
        return {
            "prefix": str(environment),
            "base_prefix": self.base_prefix,
            "python": "3.12.14",
            "paths": ["/other/.venv/lib/python3.12/site-packages"]
            if self.external_path
            else [str(environment / "lib/python3.12/site-packages")],
        }


def test_isolated_creation_install_manifest_and_roundtrip(environment_case):
    managed, inputs, spec, approval = environment_case
    runtime = FakePython()
    result = EnvironmentBuilder(managed, python=runtime).build_python(
        spec, approval, wheel_root=inputs, install=True
    )
    assert result.state == "INSTALLED_UNVALIDATED" and not result.agent_execution_verified
    assert runtime.calls == ["create", "install", "attest"]
    assert (Path(result.environment_path).parent / "model-manifest.json").exists()
    assert (
        json.loads((managed / (str(result.attempt_id) + ".json")).read_bytes())["state"]
        == "INSTALLED_UNVALIDATED"
    )
    assert (inputs / spec.dependencies.wheels[0].filename).exists()


@pytest.mark.parametrize("failure", ["create", "install"])
def test_failed_candidate_cleanup_preserves_prior_environment(environment_case, failure):
    managed, inputs, spec, approval = environment_case
    prior = managed / "last-verified"
    prior.mkdir()
    (prior / "original").write_bytes(b"preserve")
    result = EnvironmentBuilder(managed, python=FakePython(failure=failure)).build_python(
        spec, approval, wheel_root=inputs, install=True
    )
    assert result.state == "FAILED" and not list(managed.glob("candidate-*"))
    assert (prior / "original").read_bytes() == b"preserve"


def test_external_site_packages_attestation_fails_closed(environment_case):
    managed, inputs, spec, approval = environment_case
    result = EnvironmentBuilder(managed, python=FakePython(external_path=True)).build_python(
        spec, approval
    )
    assert result.state == "FAILED" and result.error_code == "EXTERNAL_SITE_PACKAGES_FORBIDDEN"


def test_downloaded_wheel_metadata_must_match_reviewed_metadata(environment_case):
    managed, inputs, spec, approval = environment_case
    artifact = spec.dependencies.wheels[0].model_copy(update={"metadata_sha256": "f" * 64})
    spec = spec.model_copy(update={"dependencies": DependencyResolution(wheels=(artifact,))})
    approval = approval.model_copy(
        update={"specification_sha256": content_hash(spec.model_dump(mode="json"))}
    )
    runtime = FakePython()
    result = EnvironmentBuilder(managed, python=runtime).build_python(
        spec, approval, wheel_root=inputs, install=True
    )
    assert result.state == "FAILED" and result.error_code == "WHEEL_METADATA_HASH_MISMATCH"
    assert "install" not in runtime.calls


def test_historical_environment_hash_preserved_without_new_metadata_field(environment_case):
    raw = environment_case[2].model_dump(mode="json")
    raw["dependencies"]["wheels"][0].pop("metadata_sha256")
    restored = EnvironmentSpecification.model_validate(raw)
    assert content_hash(restored.model_dump(mode="json")) == content_hash(raw)


def test_exact_approval_and_install_permission_required(environment_case):
    managed, inputs, spec, approval = environment_case
    runtime = FakePython()
    builder = EnvironmentBuilder(managed, python=runtime)
    with pytest.raises(ValueError, match="APPROVAL_MISMATCH"):
        builder.build_python(spec.model_copy(update={"python_version": "3.12.15"}), approval)
    with pytest.raises(ValueError, match="APPROVAL_MISMATCH"):
        builder.build_python(
            spec,
            approval.model_copy(update={"operations": (ProvisionOperation.CREATE,)}),
            wheel_root=inputs,
            install=True,
        )
    assert not runtime.calls


def test_durable_budget_and_interrupted_reservation_no_replay(environment_case):
    managed, _, spec, approval = environment_case
    builder = EnvironmentBuilder(managed, python=FakePython())
    once = approval.model_copy(
        update={"budget": ExperimentBudget(max_runs=1, max_total_seconds=20)}
    )
    builder.build_python(spec, once)
    with pytest.raises(ValueError, match="BUDGET_EXHAUSTED"):
        EnvironmentBuilder(managed, python=FakePython()).build_python(spec, once)
    journal = managed / ("approval-" + str(approval.approval_id) + ".json")
    data = json.loads(journal.read_bytes())
    data["active"] = True
    journal.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="INTERRUPTED_UNKNOWN"):
        builder.build_python(spec, once)


@pytest.mark.parametrize(
    "attack",
    ["wheel_tamper", "wheel_symlink", "root_replace", "source_overlap", "interpreter_tamper"],
)
def test_path_hash_and_source_preservation(environment_case, tmp_path, attack):
    managed, inputs, spec, approval = environment_case
    builder = EnvironmentBuilder(managed, python=FakePython())
    p = inputs / spec.dependencies.wheels[0].filename
    if attack == "wheel_tamper":
        p.write_bytes(b"altered")
    elif attack == "wheel_symlink":
        p.rename(inputs / "original")
        p.symlink_to(inputs / "original")
    elif attack == "root_replace":
        managed.rename(tmp_path / "old")
        managed.mkdir(mode=0o700)
    elif attack == "source_overlap":
        spec = spec.model_copy(update={"source_root": str(managed)})
        approval = approval.model_copy(
            update={"specification_sha256": content_hash(spec.model_dump(mode="json"))}
        )
    elif attack == "interpreter_tamper":
        Path(spec.interpreter).write_bytes(b"changed")
    if attack in ("root_replace", "source_overlap", "interpreter_tamper"):
        with pytest.raises(ValueError):
            builder.build_python(spec, approval, wheel_root=inputs, install=True)
    else:
        result = builder.build_python(spec, approval, wheel_root=inputs, install=True)
        assert result.state == "FAILED"


@pytest.mark.parametrize(
    "entry", ["../escape", "sitecustomize.py", "pkg.pth", "_virtualenv.py", "/absolute"]
)
def test_wheels_cannot_escape_or_install_startup_hooks(tmp_path, entry):
    filename = wheel(tmp_path, extra=entry)
    with pytest.raises(ValueError):
        inspect_wheel(tmp_path, filename)


def test_missing_dependency_blocks_install_and_actual_metadata_closure(environment_case):
    managed, inputs, spec, approval = environment_case
    filename = wheel(inputs, requires=("missing-dependency>=1",))
    artifact = inspect_wheel(inputs, filename).artifact
    spec = spec.model_copy(update={"dependencies": DependencyResolution(wheels=(artifact,))})
    approval = approval.model_copy(
        update={"specification_sha256": content_hash(spec.model_dump(mode="json"))}
    )
    runtime = FakePython()
    result = EnvironmentBuilder(managed, python=runtime).build_python(
        spec, approval, wheel_root=inputs, install=True
    )
    assert (
        result.error_code == "INCOMPLETE_WHEEL_DEPENDENCY_CLOSURE"
        and "install" not in runtime.calls
    )


def test_atomic_json_never_overwrites_and_cleans_partial(tmp_path):
    path = tmp_path / "result.json"
    exclusive_json(path, {"v": 1})
    with pytest.raises(FileExistsError):
        exclusive_json(path, {"v": 2})
    assert json.loads(path.read_bytes()) == {"v": 1} and not list(tmp_path.glob(".pending-*"))


def test_source_and_model_integrity_checked_before_and_after_creation(environment_case, tmp_path):
    managed, _, spec, approval = environment_case
    models = tmp_path / "models"
    models.mkdir()
    model = models / "weights.bin"
    model.write_bytes(b"frozen")
    spec = spec.model_copy(
        update={
            "model_root": str(models),
            "model_files": {"weights.bin": hashlib.sha256(b"frozen").hexdigest()},
        }
    )
    approval = approval.model_copy(
        update={"specification_sha256": content_hash(spec.model_dump(mode="json"))}
    )

    class ChangingRuntime(FakePython):
        def create(self, *args, **kwargs):
            super().create(*args, **kwargs)
            model.write_bytes(b"changed externally during creation")

    result = EnvironmentBuilder(managed, python=ChangingRuntime()).build_python(spec, approval)
    assert result.state == "FAILED" and result.error_code == "ENVIRONMENT_MODEL_CHANGED"
    runtime = FakePython()
    Path(spec.source_root, "app.py").write_bytes(b"changed source")
    result = EnvironmentBuilder(managed, python=runtime).build_python(spec, approval)
    assert result.error_code == "ENVIRONMENT_SOURCE_CHANGED" and not runtime.calls


def test_approval_budget_cannot_be_enlarged_with_same_id(environment_case):
    managed, _, spec, approval = environment_case
    builder = EnvironmentBuilder(managed, python=FakePython())
    builder.build_python(spec, approval)
    changed = approval.model_copy(
        update={"budget": ExperimentBudget(max_runs=3, max_total_seconds=30)}
    )
    with pytest.raises(ValueError, match="APPROVAL_ACTIVE_OR_INTERRUPTED_UNKNOWN"):
        builder.build_python(spec, changed)


def test_concurrent_approval_rejected_without_waiting_or_second_process(environment_case):
    managed, _, spec, approval = environment_case
    other = FakePython()

    class ConcurrentRuntime(FakePython):
        def create(self, *args, **kwargs):
            with pytest.raises(ValueError, match="APPROVAL_ALREADY_IN_USE"):
                EnvironmentBuilder(managed, python=other).build_python(spec, approval)
            super().create(*args, **kwargs)

    result = EnvironmentBuilder(managed, python=ConcurrentRuntime()).build_python(spec, approval)
    assert result.state == "CREATED_EMPTY" and not other.calls


def test_result_publication_failure_keeps_crash_reservation(environment_case, monkeypatch):
    import adaptive_agent_harness.porting.provisioning as module

    managed, _, spec, approval = environment_case
    publish = module.exclusive_json

    def broken(path, data):
        if isinstance(data, dict) and data.get("state") == "CREATED_EMPTY":
            raise OSError("storage unavailable")
        publish(path, data)

    monkeypatch.setattr(module, "exclusive_json", broken)
    with pytest.raises(OSError):
        EnvironmentBuilder(managed, python=FakePython()).build_python(spec, approval)
    with pytest.raises(ValueError, match="INTERRUPTED_UNKNOWN"):
        EnvironmentBuilder(managed, python=FakePython()).build_python(spec, approval)


def test_unconfirmed_process_termination_retains_candidate_and_budget(environment_case):
    from adaptive_agent_harness.runtime.docker import RuntimeFailure

    managed, _, spec, approval = environment_case

    class Unconfirmed(FakePython):
        def create(self, *args, **kwargs):
            super().create(*args, **kwargs)
            raise RuntimeFailure("PROVISION_TERMINATION_UNKNOWN", "Fixture")

    result = EnvironmentBuilder(managed, python=Unconfirmed()).build_python(spec, approval)
    assert result.state == "UNKNOWN" and list(managed.glob("candidate-*"))
    with pytest.raises(ValueError, match="INTERRUPTED_UNKNOWN"):
        EnvironmentBuilder(managed, python=FakePython()).build_python(spec, approval)


def test_offline_runtime_commands_and_timeout_environment(monkeypatch, tmp_path):
    import io
    import subprocess

    import adaptive_agent_harness.runtime.provisioning as module
    from adaptive_agent_harness.runtime.docker import RuntimeFailure

    seen = []
    killed = []

    class Process:
        pid = 999999
        returncode = 0

        def __init__(self, argv, **kwargs):
            seen.append((argv, kwargs))
            self.stdout = io.BytesIO(b"{}")
            self.stderr = io.BytesIO(b"")
            self.first = True

        def wait(self, timeout):
            if self.first:
                self.first = False
                raise subprocess.TimeoutExpired("offline fixture", timeout)

    monkeypatch.setattr(module.subprocess, "Popen", Process)
    monkeypatch.setattr(module.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(module.os, "killpg", lambda pid, sig: killed.append(pid))
    runtime = module.NativeProvisioningRuntime()
    with pytest.raises(RuntimeFailure) as caught:
        runtime.create("/approved/uv", "/base/python", tmp_path / "venv", cwd=tmp_path, timeout=1)
    assert caught.value.code == "PROVISION_TIMEOUT" and killed == [999999]
    argv, kwargs = seen[0]
    assert argv[:3] == ["/approved/uv", "venv", "--offline"]
    assert "--no-python-downloads" in argv and kwargs["start_new_session"]
    assert kwargs["env"]["HOME"] == str(tmp_path)
    assert kwargs["env"]["TMPDIR"] == str(tmp_path / "tmp")
    assert "PYTHONPATH" not in kwargs["env"] and "VIRTUAL_ENV" not in kwargs["env"]


@pytest.mark.parametrize("failure", [False, True, "cleanup"])
def test_container_offline_context_build_cleanup_and_exact_approval(
    environment_case, container_inputs, failure
):
    from adaptive_agent_harness.harness import HarnessSpecificationGenerator
    from adaptive_agent_harness.porting.manager import PortingManager
    from adaptive_agent_harness.runtime.docker import RuntimeFailure

    managed, inputs, spec, approval = environment_case
    harness = HarnessSpecificationGenerator().generate(*container_inputs)
    spec = spec.model_copy(update={"backend": ExecutionMode.DOCKER, "image": harness.image})
    harness = harness.model_copy(update={"agent_source_sha256": spec.agent_source_sha256})
    approval = approval.model_copy(
        update={
            "specification_sha256": content_hash(spec.model_dump(mode="json")),
            "operations": (ProvisionOperation.IMAGE,),
        }
    )

    class Docker:
        def __init__(self):
            self.calls = []

        def command(self, args, **kwargs):
            assert args == ["image", "inspect", spec.image.reference]
            self.calls.append("inspect")

        def build(self, context, tag, harness, timeout, use_cache):
            text = (context / "Dockerfile").read_text()
            assert "--no-index" in text and "--require-hashes" in text
            assert "USER 65532:65532" in text and "site-packages" not in text
            assert "--only-binary=:all:" in text and not use_cache
            assert (context / "wheels" / spec.dependencies.wheels[0].filename).exists()
            self.calls.append("build")
            if failure:
                raise RuntimeFailure("BUILD_FAILED", "Fixture only")
            return "sha256:" + "a" * 64

        def remove_image(self, tag):
            self.calls.append("remove")
            if failure == "cleanup":
                raise RuntimeFailure("CLEANUP_FAILED", "Fixture")

    docker = Docker()
    result = PortingManager().provision_container_environment(
        spec, approval, managed_root=managed, wheel_root=inputs, harness=harness, docker=docker
    )
    assert result.state == (
        "UNKNOWN" if failure == "cleanup" else "FAILED" if failure else "IMAGE_BUILT_UNVALIDATED"
    )
    assert docker.calls == (["inspect", "build", "remove"] if failure else ["inspect", "build"])
    assert not list(managed.glob("image-context-*")) and not result.agent_execution_verified


def test_wheel_agent_source_binding_and_root_constraints(tmp_path):
    from adaptive_agent_harness.analyzer import AgentAnalyzer

    source = tmp_path / "agent"
    source.mkdir()
    (source / "pyproject.toml").write_text('[project]\nname="fixture-dependency"\nversion="1.0"\n')
    module = source / "src/fixture_dependency/__init__.py"
    module.parent.mkdir(parents=True)
    module.write_text('raise RuntimeError("Must never be imported by provisioning")\n')
    agent = AgentAnalyzer().analyze(source)
    filename = wheel(tmp_path)
    inspected = inspect_wheel(tmp_path, filename, agent=agent)
    assert inspected.agent_source_sha256 == agent.source.content_sha256
    assert inspected.artifact.name == "fixture-dependency"
    assert (
        inspected.artifact.sha256 == hashlib.sha256((tmp_path / filename).read_bytes()).hexdigest()
    )
    with pytest.raises(ValueError, match="LOCAL_WHEEL_VERSION_CONFLICT"):
        EnvironmentDependencyResolver().resolve(
            agent,
            locks=(),
            python_version="3.12.14",
            compatible_tags=("py3-none-any",),
            extra_requirements=("fixture-dependency>=2", "fixture-dependency>=1"),
            local_wheels=(inspected,),
        )


def test_static_resolution_pins_hash_version_marker_and_no_latest(agent):
    dep = Dependency(name="fixture-dependency", specifier=">=1,<2", source="fixture")
    agent = agent.model_copy(update={"dependencies": (dep,)})
    lock = b"""[[package]]\nname="fixture-dependency"\nversion="1.0"\nwheels=[{url="https://files.pythonhosted.org/packages/fixture_dependency-1.0-py3-none-any.whl",hash="sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",size=100}]\n"""
    result = EnvironmentDependencyResolver().resolve(
        agent, locks=(lock,), python_version="3.12.14", compatible_tags=("py3-none-any",)
    )
    assert (
        result.wheels[0].version == "1.0"
        and result.wheels[0].sha256 == "a" * 64
        and not result.missing
    )
    missing = EnvironmentDependencyResolver().resolve(
        agent, locks=(), python_version="3.12.14", compatible_tags=("py3-none-any",)
    )
    assert missing.missing and not missing.wheels


def test_environment_contract_does_not_allow_security_relaxation(environment_case):
    spec = environment_case[2]
    for change in (
        {"privileged": True},
        {"runtime_network": "host"},
        {"interpreter": "/a/.venv/bin/python"},
    ):
        with pytest.raises(ValidationError):
            EnvironmentSpecification.model_validate(spec.model_copy(update=change).model_dump())


def test_backend_selection_native_requires_sandbox(agent, host, target):
    assert select_backend(agent, host, target, permitted=(ExecutionMode.PYTHON,))[0] is None
    assert (
        select_backend(
            agent, host, target, permitted=(ExecutionMode.PYTHON,), native_sandbox_available=True
        )[0]
        == ExecutionMode.PYTHON
    )


class Handle:
    def __init__(self, stop=True):
        self.stopped = stop

    def start(self):
        pass

    def stop(self):
        return self.stopped


def test_host_budget_duplicate_stop_unknown_and_return():
    manager = HostHarnessManager(ResourceLimits(cpu_cores=2.0, ram_bytes=1024), max_concurrent=1)
    run = uuid4()
    limits = ResourceLimits(cpu_cores=1.0, ram_bytes=512)
    manager.start(run, limits, Handle(False))
    with pytest.raises(ValueError, match="DUPLICATE"):
        manager.start(run, limits, Handle())
    assert manager.stop(run).state == "UNKNOWN"
    with pytest.raises(ValueError, match="RESOURCE_BUDGET"):
        manager.start(uuid4(), limits, Handle())
    other = HostHarnessManager(ResourceLimits(cpu_cores=2.0, ram_bytes=1024))
    a = uuid4()
    other.start(a, limits, Handle())
    other.finish(a, exit_code=1)
    assert other.start(uuid4(), limits, Handle()).state == "RUNNING"


def test_stages_cannot_skip_failures_or_claim_equivalence():
    gate = EnvironmentValidationGate("a" * 64)
    with pytest.raises(ValueError):
        gate.record(ValidationStage.MODELS, passed=True, run_id=uuid4(), evidence_sha256="b" * 64)
    gate.record(ValidationStage.IMPORTS, passed=False, run_id=uuid4(), evidence_sha256="b" * 64)
    with pytest.raises(ValueError):
        gate.record(ValidationStage.MODELS, passed=True, run_id=uuid4(), evidence_sha256="b" * 64)
    with pytest.raises(ValueError):
        gate.record(
            ValidationStage.EQUIVALENCE, passed=True, run_id=uuid4(), evidence_sha256="b" * 64
        )


@pytest.mark.parametrize("kind", list(EnvironmentFailureKind))
def test_repair_proposals_are_evidence_bound_and_never_apply_agent_patches(kind):
    failure = EnvironmentFailure(
        run_id=uuid4(),
        kind=kind,
        error_code="OBSERVED_FAILURE",
        evidence_references=("fixture-evidence",),
    )
    repair = suggest_environment_repairs(failure)[0]
    assert (
        repair.failure == failure
        and not repair.apply_automatically
        and repair.field != "agent_source"
    )
