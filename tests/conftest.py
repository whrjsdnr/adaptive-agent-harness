"""Offline test data; these fixtures are not platform-created Agents."""

import hashlib
import socket
import subprocess
from uuid import uuid4

import pytest

from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine
from adaptive_agent_harness.contracts import (
    AgentProfile,
    AgentSource,
    AgentVersion,
    BaseImage,
    BenchmarkResult,
    ContainerHarnessRequest,
    ContainerPlatform,
    DependencyInstallation,
    DeploymentCapabilities,
    EvidenceKind,
    ExecutionMode,
    ExperimentConditions,
    FunctionalValidation,
    HardwareInfo,
    HostProfile,
    Metric,
    OperationalRequirements,
    PlatformInfo,
    ResourceCapacity,
    ResourceLimits,
    RuntimeInfo,
    SecuritySettings,
    TargetProfile,
    ValidationStatus,
    known,
)

SOURCE_HASH = "a" * 64


@pytest.fixture(autouse=True)
def isolated_user_tui_preferences(monkeypatch, request, tmp_path_factory):
    """Even a scripted interactive CLI test must never alter the user's last project."""
    identity = hashlib.sha256(request.node.nodeid.encode()).hexdigest()[:20]
    monkeypatch.setenv(
        "XDG_CONFIG_HOME", str(tmp_path_factory.getbasetemp() / "user-config" / identity)
    )


@pytest.fixture(autouse=True)
def offline_only(monkeypatch, request):
    if request.node.get_closest_marker("rootfs_observer_fixture"):
        if not request.config.getoption("--run-rootfs-observer-fixture"):
            pytest.skip("Inert host-process observer fixture requires explicit opt-in")

        # Only these synthetic fixtures may start local Python helpers. Network
        # remains denied, and no real ARM64 input or runtime is authorized.
        def denied(*args, **kwargs):
            pytest.fail("RootFS observer fixtures must remain offline")

        monkeypatch.setattr(socket.socket, "connect", denied)
        monkeypatch.setattr(socket, "create_connection", denied)
        return
    if request.node.get_closest_marker("platform_runtime"):
        if not request.config.getoption("--run-platform-runtime"):
            pytest.skip("Integrated runtime requires a new exact Phase 8B review approval")
        return
    if request.node.get_closest_marker("real_runtime"):
        if not request.config.getoption("--run-real-runtime"):
            pytest.skip(
                "Real runtime fixture requires exact review approval and --run-real-runtime"
            )
        return
    if request.node.get_closest_marker("installation_fixture"):
        if not request.config.getoption("--run-installation-fixture"):
            pytest.skip("Offline installation fixture requires --run-installation-fixture")
        return
    if request.node.get_closest_marker("observer_fixture"):
        if not request.config.getoption("--run-observer-fixture"):
            pytest.skip("Observer Docker fixture requires explicit --run-observer-fixture")
        return
    if request.node.get_closest_marker("build_sandbox"):
        if not request.config.getoption("--run-build-sandbox"):
            pytest.skip("Secure build sandbox tests require explicit --run-build-sandbox")
        return
    if request.node.get_closest_marker("docker"):
        if not request.config.getoption("--run-docker"):
            pytest.skip("Docker integration requires explicit --run-docker authorization")
        return

    def blocked(*args, **kwargs):
        pytest.fail("Tests must not invoke external commands or network connections")

    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def pytest_addoption(parser):
    parser.addoption("--run-rootfs-observer-fixture", action="store_true", default=False)
    parser.addoption("--run-platform-runtime", action="store_true", default=False)
    parser.addoption("--platform-runtime-review", default=None)
    parser.addoption("--platform-runtime-review-sha256", default=None)
    parser.addoption("--run-real-runtime", action="store_true", default=False)
    parser.addoption("--real-runtime-review", default=None)
    parser.addoption("--real-runtime-review-sha256", default=None)
    parser.addoption(
        "--run-installation-fixture",
        action="store_true",
        default=False,
        help="Authorize only offline installation of inert fixture wheels",
    )
    parser.addoption(
        "--run-observer-fixture",
        action="store_true",
        default=False,
        help="Authorize only the inert read-boundary Docker fixture; no Setuptools hooks",
    )
    parser.addoption(
        "--run-build-sandbox",
        action="store_true",
        default=False,
        help="Authorize pinned local-image minimal build sandbox fixtures only",
    )
    parser.addoption(
        "--run-docker",
        action="store_true",
        default=False,
        help="Authorize real builds/execution of repository reference fixtures",
    )


def measured(value):
    return known(value, "fixture: observed", EvidenceKind.MEASURED)


@pytest.fixture
def agent():
    return AgentProfile(
        source=AgentSource(
            root="/fixture/agent", content_sha256=SOURCE_HASH, file_hashes={"app.py": SOURCE_HASH}
        ),
        requirements=OperationalRequirements(
            os=known("Linux", "fixture manifest"),
            architecture=known("x86_64", "fixture manifest"),
            python_specifier=known(">=3.12,<3.13", "fixture manifest"),
            min_cpu_cores=known(2, "fixture manifest"),
            min_ram_bytes=known(2**30, "fixture manifest"),
            gpu_required=known(False, "fixture manifest"),
            cuda_required=known(False, "fixture manifest"),
            execution_mode=known(ExecutionMode.PYTHON, "fixture manifest"),
        ),
    )


@pytest.fixture
def host():
    return HostProfile(
        hardware=HardwareInfo(
            platform=PlatformInfo(os=measured("Linux"), architecture=measured("x86_64")),
            resources=ResourceCapacity(cpu_cores=measured(8), ram_bytes=measured(8 * 2**30)),
            gpu_present=measured(True),
        ),
        runtimes=(
            RuntimeInfo(name="python", version=measured("3.12.14"), available=measured(True)),
        ),
        deployment=DeploymentCapabilities(python=measured(True)),
    )


@pytest.fixture
def target(host):
    return TargetProfile(
        name="test physical target",
        hardware=host.hardware,
        runtimes=host.runtimes,
        deployment=host.deployment,
    )


@pytest.fixture
def agent_version(agent):
    return AgentVersion(
        content_sha256=agent.source.content_sha256, original_sha256=agent.source.content_sha256
    )


@pytest.fixture
def benchmark(agent, host, target):
    run_id = uuid4()
    return BenchmarkResult(
        run_id=run_id,
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        harness_id=uuid4(),
        harness_sha256="b" * 64,
        host=host,
        target=target,
        conditions=ExperimentConditions(
            input_sha256="c" * 64,
            evaluator_sha256="d" * 64,
            seed=42,
            repetition=1,
            execution_mode=ExecutionMode.PYTHON,
        ),
        execution_evidence=EvidenceKind.MEASURED,
        metrics=(
            Metric(
                name="elapsed",
                value=1.5,
                unit="s",
                evidence=EvidenceKind.MEASURED,
                source="fixture clock",
                run_id=run_id,
            ),
        ),
        functional_validation=FunctionalValidation(
            status=ValidationStatus.PASS,
            test_result_references=("fixture:test-report",),
            quality_degraded=measured(False),
            compared_to_benchmark_id=uuid4(),
        ),
    )


@pytest.fixture
def container_inputs(tmp_path, agent, host):
    root = tmp_path / "existing-agent"
    root.mkdir()
    (root / "app.py").write_text(
        'raise RuntimeError("This fixture must never execute during packaging")\n', encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname="existing-fixture"\nrequires-python=">=3.12,<3.13"\ndependencies=[]\n',
        encoding="utf-8",
    )
    profile = AgentAnalyzer().analyze(root, operational_requirements=agent.requirements)
    target = TargetProfile(
        name="declared Linux target",
        hardware=host.hardware,
        runtimes=host.runtimes,
        deployment=DeploymentCapabilities(
            python=host.deployment.python,
            docker=known(True, "operator declaration"),
            docker_cli=known(True, "operator declaration"),
            docker_access=known(True, "operator declaration"),
        ),
    )
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference="python@sha256:" + "c" * 64,
            platforms=(ContainerPlatform.LINUX_AMD64, ContainerPlatform.LINUX_ARM64),
            python_version=known("3.12.14", "operator image metadata"),
        ),
        argv=("python", "/opt/agent/app.py"),
        working_directory=known("/opt/agent", "operator declaration"),
        resource_limits=ResourceLimits(cpu_cores=2, ram_bytes=2**30),
        network_required=known(False, "operator declaration"),
        source_files=profile.source.file_hashes,
        source_complete=known(True, "operator declaration"),
        installation=DependencyInstallation(mode="NONE"),
        security=SecuritySettings(
            read_only_rootfs_compatible=known(False, "requires writable root")
        ),
    )
    report = CompatibilityEngine().assess(profile, target)
    return profile, target, host, report, request
