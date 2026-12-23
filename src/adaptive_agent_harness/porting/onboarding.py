"""Existing Analyzer/Porting/Builder composition; never executes or imports an Agent."""

import hashlib
import os
import stat
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.connections import ConnectionBinding
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessRequest,
    ContainerHarnessSpecification,
)
from adaptive_agent_harness.contracts.integration import (
    IntegrationContext,
    OnboardedAgent,
    RuntimeEnvironmentManifest,
)
from adaptive_agent_harness.contracts.profiles import (
    HostProfile,
    OperationalRequirements,
    TargetProfile,
)
from adaptive_agent_harness.data import PreparedData
from adaptive_agent_harness.data.local import directory_fd
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.harness._utils import read_regular


def validate_source_directory(source: Path, *, excluded_directories: tuple[str, ...] = ()) -> None:
    """Bounded, no-follow inventory; private trees are not inspected or packaged."""
    ignored = AgentAnalyzer(excluded_directories=excluded_directories).excluded
    count = 0
    with directory_fd(source):
        for parent, dirs, files in os.walk(source, followlinks=False):
            dirs[:] = [d for d in dirs if d not in ignored]
            for name in (*dirs, *files):
                count += 1
                if count > 4000:
                    raise ValueError("ONBOARDING_SOURCE_INVENTORY_LIMIT")
                value = (Path(parent) / name).lstat()
                if stat.S_ISLNK(value.st_mode) or (
                    not stat.S_ISDIR(value.st_mode)
                    and (not stat.S_ISREG(value.st_mode) or value.st_nlink != 1)
                ):
                    raise ValueError("ONBOARDING_SOURCE_LINK_OR_SPECIAL_FILE")


def onboard(
    porting,
    source: Path,
    *,
    host: HostProfile,
    target: TargetProfile,
    request: ContainerHarnessRequest,
    requirements: OperationalRequirements,
    output_root: Path,
    bindings: tuple[ConnectionBinding, ...] = (),
    prepared_data: PreparedData | None = None,
    agent_id: UUID | None = None,
    support_files: dict[str, bytes] | None = None,
    source_exclusions: tuple[str, ...] = (),
) -> OnboardedAgent:
    source, output_root = source.absolute(), output_root.absolute()
    if output_root.is_relative_to(source) or source.is_relative_to(output_root):
        raise ValueError("ONBOARDING_OUTPUT_SOURCE_OVERLAP")
    validate_source_directory(source, excluded_directories=source_exclusions)
    agent = AgentAnalyzer(excluded_directories=source_exclusions).analyze(
        source,
        agent_id=agent_id,
        operational_requirements=requirements,
        include_requirement_analysis=True,
    )
    for name, digest in agent.requirement_analysis.analyzed_files.items():
        value, _ = read_regular(source, name, 2_000_000)
        if hashlib.sha256(value).hexdigest() != digest or (source / name).stat().st_nlink != 1:
            raise ValueError("ONBOARDING_SOURCE_CHANGED")
    # A caller may explicitly narrow the payload. Completeness remains its declaration.
    request = ContainerHarnessRequest.model_validate(
        {**request.model_dump(), "source_files": request.source_files or agent.source.file_hashes}
    )
    hardware = HarnessSpecificationGenerator().plan_hardware(agent, target)
    connections = porting.plan_connection_contracts(agent, target, hardware, bindings=bindings)
    package = porting.prepare_harness(
        agent,
        host,
        target,
        request,
        output_root=output_root,
        prepared_data=prepared_data,
        support_files=support_files,
    )
    manifest = ContainerHarnessBuilder().verify(package.directory)
    spec = ContainerHarnessSpecification.model_validate_json(
        (package.directory / "harness.yaml").read_bytes()
    )
    blockers = []
    if agent.dependencies and request.installation.mode != "PREINSTALLED":
        blockers.append("ENVIRONMENT_NOT_READY")
    if request.installation.mode not in ("NONE", "PREINSTALLED"):
        blockers.append("APPROVED_PROVISIONING_REQUIRED")
    if (
        request.installation.mode == "PREINSTALLED"
        and request.image.dependencies_preinstalled.value is not True
    ):
        blockers.append("PREINSTALLED_DEPENDENCIES_UNKNOWN")
    if spec.mounts or spec.environment_references or spec.network.effective_network_mode != "none":
        blockers.append("EXTERNAL_BINDING_APPROVAL_REQUIRED")
    environment = RuntimeEnvironmentManifest(
        environment_id=uuid5(
            NAMESPACE_URL,
            content_hash(
                {
                    "image": request.image.reference,
                    "target": target.model_dump(mode="json"),
                    "dependencies": [d.model_dump(mode="json") for d in agent.dependencies],
                }
            ),
        ),
        image_reference=request.image.reference,
        dependencies_sha256=content_hash([d.model_dump(mode="json") for d in agent.dependencies]),
        readiness="ENVIRONMENT_NOT_READY" if blockers else "TRIAL_IMAGE_REQUIRED",
        blockers=tuple(blockers),
    )
    context = IntegrationContext(
        agent_id=agent.agent_id,
        source_sha256=agent.source.content_sha256,
        requirement_report_sha256=content_hash(agent.requirement_analysis.model_dump(mode="json")),
        target_id=target.target_id,
        target_profile_sha256=content_hash(target.model_dump(mode="json")),
        harness_id=spec.harness_id,
        harness_specification_sha256=manifest.specification_sha256,
        package_sha256=hashlib.sha256(
            (package.directory / "manifest.json").read_bytes()
        ).hexdigest(),
        environment_id=environment.environment_id,
        environment_manifest_sha256=content_hash(environment.model_dump(mode="json")),
        connection_plan_sha256=content_hash(connections.model_dump(mode="json")),
        execution_status="BLOCKED" if blockers else "PLANNED",
    )
    result = OnboardedAgent(
        context=context,
        agent=agent,
        host=host,
        target=target,
        hardware=hardware,
        connections=connections,
        specification=spec,
        package_directory=str(package.directory),
        environment=environment,
        blockers=tuple(blockers),
    )
    verify_onboarding(porting, result)
    return result


def verify_onboarding(porting, record: OnboardedAgent, *, check_source: bool = True) -> None:
    """Revalidate current bytes and all planning fingerprints before any execution."""
    record = OnboardedAgent.model_validate_json(record.model_dump_json())
    if check_source:
        validate_source_directory(
            Path(record.agent.source.root),
            excluded_directories=record.agent.source.excluded_directories,
        )
        files = record.agent.source.file_hashes | record.agent.requirement_analysis.analyzed_files
        for path, digest in files.items():
            raw, _ = read_regular(Path(record.agent.source.root), path, 16 * 1024**2)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("ONBOARDING_SOURCE_CHANGED")
    package = Path(record.package_directory)
    manifest = ContainerHarnessBuilder().verify(package)
    raw, _ = read_regular(package, "manifest.json", 16 * 1024**2)
    if (
        hashlib.sha256(raw).hexdigest() != record.context.package_sha256
        or manifest.specification_sha256 != record.context.harness_specification_sha256
    ):
        raise ValueError("ONBOARDING_PACKAGE_CHANGED")
    porting.validate_connection_plan(
        record.agent, record.target, record.hardware, record.connections
    )
