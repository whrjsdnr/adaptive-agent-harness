"""Single-host bootstrap and dual-mode composition of the existing platform.

No Agent import, dependency installation or daemon operation during bootstrap.
"""

import os
import platform
import shutil
import stat
from pathlib import Path

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.analyzer.host import LocalHostProbe, TargetProfiler
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import EnvironmentSpecification
from adaptive_agent_harness.contracts.installation import OfflineInstallationPlan
from adaptive_agent_harness.contracts.integration import OnboardedAgent, PlatformConfiguration
from adaptive_agent_harness.contracts.operating import (
    AgentPreparation,
    OperatingProfile,
    PortableHarnessManifest,
)
from adaptive_agent_harness.contracts.profiles import (
    AgentProfile,
    HostProfile,
    OperationalRequirements,
    ResourceLimits,
    TargetProfile,
)
from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.data.local import directory_fd
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import validate_source_directory, verify_onboarding
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.storage.baseline import (
    create_private_output,
    private_output_root,
    publish_private_json,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class OfflineHostProbe(LocalHostProbe):
    def docker_access(self):
        return None  # No daemon contact unless doctor explicitly requests it.


def local_profile(*, probe_docker: bool = False) -> HostProfile:
    return TargetProfiler(LocalHostProbe() if probe_docker else OfflineHostProbe()).profile_host()


def load_profile(root: Path) -> OperatingProfile:
    root = root.absolute()
    with private_output_root(root):
        data, _ = read_regular(root, "profile.json", 1024 * 1024)
        profile = OperatingProfile.model_validate_json(data)
    with SQLiteHarnessStateStore(root / "state.sqlite", read_only=True) as store:
        state = store.load()
        if state is None or state.configuration != profile.core:
            raise ValueError("PROFILE_DATABASE_MISMATCH")
    return profile


def initialize(
    root: Path,
    mode: str,
    capacity: ResourceLimits,
    *,
    max_concurrent=1,
    configuration: PlatformConfiguration | None = None,
) -> OperatingProfile:
    root = root.absolute()
    if platform.system() != "Linux" or platform.python_version_tuple()[:2] != ("3", "12"):
        raise ValueError("LINUX_PYTHON_312_REQUIRED")
    if ".." in root.parts:
        raise ValueError("INVALID_STORAGE_PATH")
    # Parent exists, no recursive mkdir/chmod. Refuse writable ancestry except /tmp.
    for ancestor in root.parents:
        info = ancestor.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid not in (0, os.getuid()):
            raise ValueError("UNSAFE_STORAGE_PARENT")
        if info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
            raise ValueError("UNSAFE_STORAGE_PARENT")
    if shutil.disk_usage(root.parent).free < 16 * 1024**2:
        raise ValueError("BOOTSTRAP_DISK_INSUFFICIENT")
    profile = OperatingProfile(
        mode=mode,
        core=configuration
        or PlatformConfiguration(
            deployment="LOCAL_WSL" if mode == "PERSONAL" else "LINUX_SERVER",
            capacity=capacity,
            max_concurrent=max_concurrent,
        ),
        reporting="OPTIONAL_LOCAL" if mode == "PERSONAL" else "CENTRAL_LOCAL",
    )
    if profile.core.deployment != ("LOCAL_WSL" if mode == "PERSONAL" else "LINUX_SERVER"):
        raise ValueError("MODE_CONFIGURATION_MISMATCH")
    with directory_fd(root.parent) as parent:
        os.mkdir(root.name, 0o700, dir_fd=parent)
        os.fsync(parent)
    # Failures preserve the exclusive claim; never overwrite/reinitialize partial state.
    with private_output_root(root):
        for name in ("artifacts", "results"):
            create_private_output(root, root / name)
        with SQLiteHarnessStateStore(root / "state.sqlite") as store:
            manager = IntegratedHarnessPlatform(
                store, profile.core, availability=sample_admission_pool(profile.core.capacity, {})
            )
            manager.close()
        publish_private_json(root / "profile.json", profile.model_dump(mode="json"))
    return profile


def doctor(root: Path, *, probe_docker: bool = False) -> dict:
    profile = load_profile(root)
    host = local_profile(probe_docker=probe_docker)
    available = sample_admission_pool(profile.core.capacity, {})
    blockers = []
    if host.hardware.platform.os.value != "Linux":
        blockers.append("UNSUPPORTED_OS")
    if platform.python_version_tuple()[:2] != ("3", "12"):
        blockers.append("PYTHON_VERSION_MISMATCH")
    if not shutil.which("docker"):
        blockers.append("DOCKER_NOT_INSTALLED")
    elif host.deployment.docker_access.value is not True:
        blockers.append("DOCKER_ACCESS_UNKNOWN_OR_DENIED")
    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        blockers.append("CGROUP_V2_UNVERIFIED")
    if profile.core.require_separate_user_namespace:
        blockers.append("USER_NAMESPACE_UNVERIFIED")
    if profile.backend == "NATIVE":
        blockers.append("NATIVE_ISOLATION_UNVERIFIED")
    if available.cpu_cores.value is None or available.ram_bytes.value is None:
        blockers.append("RESOURCE_AVAILABILITY_UNKNOWN")
    elif available.ram_bytes.value < profile.core.capacity.ram_bytes:
        blockers.append("AVAILABLE_RAM_BELOW_BUDGET")
    if (
        available.cpu_cores.value is not None
        and available.cpu_cores.value < profile.core.capacity.cpu_cores
    ):
        blockers.append("AVAILABLE_CPU_BELOW_BUDGET")
    if shutil.disk_usage(root).free < 16 * 1024**2:
        blockers.append("DISK_INSUFFICIENT")
    return {
        "status": "BLOCKED" if blockers else "PREFLIGHT_REQUIRED",
        "mode": profile.mode,
        "profile_sha256": profile.digest,
        "host": host.model_dump(mode="json"),
        "available": available.model_dump(mode="json"),
        "disk_free_bytes": shutil.disk_usage(root).free,
        "gpu_runtime": "UNKNOWN",
        "user_namespace": "UNKNOWN",
        "blockers": blockers,
        "network_calls": False,
        "agent_executed": False,
    }


def analyze(source: Path, requirements: OperationalRequirements | None = None) -> AgentProfile:
    source = source.absolute()
    validate_source_directory(source)
    return AgentAnalyzer().analyze(
        source, operational_requirements=requirements, include_requirement_analysis=True
    )


def generate(
    root: Path, source: Path, preparation: AgentPreparation
) -> tuple[OnboardedAgent, PortableHarnessManifest]:
    profile = load_profile(root)
    host = local_profile()
    target = TargetProfile.simulate_resources(
        host, profile.core.capacity, "configured local budget"
    )
    record = PortingManager().onboard_agent(
        source.absolute(),
        host=host,
        target=target,
        request=preparation.request,
        requirements=preparation.requirements,
        output_root=root / "artifacts",
    )
    verify_onboarding(PortingManager(), record)
    req = record.agent.requirements
    portable = PortableHarnessManifest(
        source_sha256=record.context.source_sha256,
        specification_sha256=record.context.harness_specification_sha256,
        dependency_manifest_sha256=record.environment.dependencies_sha256,
        python_requirement=req.python_specifier.value,
        os_requirement=req.os.value,
        architecture_requirement=req.architecture.value,
        resource_cpu=record.specification.resource_limits.cpu_cores,
        resource_ram_bytes=record.specification.resource_limits.ram_bytes,
        separate_user_namespace=profile.core.require_separate_user_namespace,
        connection_plan_sha256=record.context.connection_plan_sha256,
    )
    base = root / "artifacts" / str(record.context.harness_id)
    publish_private_json(base.with_suffix(".registration.json"), record.model_dump(mode="json"))
    publish_private_json(base.with_suffix(".portable.json"), portable.model_dump(mode="json"))
    with SQLiteHarnessStateStore(root / "state.sqlite") as store:
        if store.load().configuration != profile.core:
            raise ValueError("PROFILE_DATABASE_MISMATCH")
        manager = IntegratedHarnessPlatform.resume(store)
        try:
            manager.register(record)
        finally:
            manager.close()
    return record, portable


def revalidate_portable(
    manifest: PortableHarnessManifest,
    agent: AgentProfile,
    target: TargetProfile,
    profile: OperatingProfile,
) -> dict:
    if agent.source.content_sha256 != manifest.source_sha256:
        raise ValueError("PORTABLE_SOURCE_MISMATCH")
    if (
        content_hash([d.model_dump(mode="json") for d in agent.dependencies])
        != manifest.dependency_manifest_sha256
    ):
        raise ValueError("PORTABLE_DEPENDENCY_MISMATCH")
    requirements = agent.requirements
    if (
        requirements.python_specifier.value,
        requirements.os.value,
        requirements.architecture.value,
    ) != (manifest.python_requirement, manifest.os_requirement, manifest.architecture_requirement):
        raise ValueError("PORTABLE_REQUIREMENTS_MISMATCH")
    hardware = HarnessSpecificationGenerator().plan_hardware(agent, target)
    blockers = ["DEPENDENCY_LOCK_UNVERIFIED", "DESTINATION_RUNTIME_REVALIDATION_REQUIRED"]
    if manifest.separate_user_namespace and not profile.core.require_separate_user_namespace:
        blockers.append("DESTINATION_SECURITY_POLICY_WEAKER")
    if (
        target.hardware.resources.cpu_cores.value is None
        or target.hardware.resources.ram_bytes.value is None
    ):
        blockers.append("TARGET_CAPACITY_UNKNOWN")
    elif (
        target.hardware.resources.cpu_cores.value < manifest.resource_cpu
        or target.hardware.resources.ram_bytes.value < manifest.resource_ram_bytes
    ):
        blockers.append("TARGET_CAPACITY_INSUFFICIENT")
    return {
        "status": "BLOCKED",
        "blockers": blockers,
        "hardware": hardware.model_dump(mode="json"),
        "execution_authority": False,
        "dependency_lock": manifest.dependency_lock_status,
        "security": "REVALIDATION_REQUIRED",
        "rebuild": True,
        "rebind": True,
        "destination_profile_sha256": profile.digest,
    }


def prepare_environment(
    root: Path,
    specification: EnvironmentSpecification,
    wheel_roots: dict[str, Path],
    *,
    sandbox: BuildSandbox,
    runtime_manifest: Path,
    libraries_manifest: Path,
    disk_budget_bytes: int = 6 * 1024**3,
) -> OfflineInstallationPlan:
    """Existing installer planning only; no installation or mode-specific engine."""
    profile = load_profile(root)
    return PortingManager().prepare_offline_installation(
        specification,
        wheel_roots,
        managed_root=root / "artifacts",
        sandbox=sandbox,
        runtime_manifest=runtime_manifest,
        libraries_manifest=libraries_manifest,
        require_distinct_user_namespace=profile.core.require_separate_user_namespace,
        disk_budget_bytes=disk_budget_bytes,
        installer_resource_limits=profile.core.capacity,
    )
