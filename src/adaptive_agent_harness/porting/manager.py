"""Explicit local data, packaging and optional simulator integration boundary."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from pydantic import JsonValue

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.bindings import LocalToolCall, LocalToolReceipt
    from adaptive_agent_harness.contracts.data import DataSchema, PipelineLimits
    from adaptive_agent_harness.contracts.edge_adaptation import (
        EdgeAdaptationPlan,
        EdgePreparationRequest,
    )
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.contracts.px4 import PX4TelemetryProfile
    from adaptive_agent_harness.contracts.ros2 import ROS2RuntimeProfile
    from adaptive_agent_harness.contracts.user_incubation import IncubationProject
    from adaptive_agent_harness.porting.local_bindings import LocalMemoryChannel
    from adaptive_agent_harness.porting.local_tools import LocalReadOnlyTools

from adaptive_agent_harness.analyzer import CompatibilityEngine
from adaptive_agent_harness.contracts import (
    AgentProfile,
    ContainerHarnessRequest,
    HostProfile,
    OperationalRequirements,
    TargetProfile,
    ValidationStatus,
)
from adaptive_agent_harness.contracts.adaptation import ExecutableCandidatePlan
from adaptive_agent_harness.contracts.base import Fact, content_hash
from adaptive_agent_harness.contracts.campaign import AgentBinding
from adaptive_agent_harness.contracts.connections import (
    ConnectionBinding,
    ConnectionEnvironmentComparison,
    ConnectionSpecificationPlan,
    MockConnectionFixture,
    MockConnectionValidation,
    MockValidationPolicy,
)
from adaptive_agent_harness.contracts.data import (
    DataApproval,
    DataPipelineBinding,
    DataPipelineSpecification,
    DataPipelineVersion,
)
from adaptive_agent_harness.contracts.distributions import (
    DistributionVariant,
    HardwareEnvironmentOption,
    HardwareResolutionPlan,
    PackageHardwareEvidence,
)
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DependencyReconciliation,
    DependencyResolution,
    DistributionMetadata,
    EnvironmentResolutionPlan,
    EnvironmentSearchOption,
    EnvironmentSpecification,
    ProvisionApproval,
    ProvisionResult,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.hardware_planning import (
    ConnectionPlanningItem,
    HardwareHarnessPlan,
    PortingConnectionPlan,
    RequirementReference,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.installation import (
    OfflineInstallationPlan,
    StartupDiagnosticBinding,
)
from adaptive_agent_harness.contracts.installation_review import InstallationBatch
from adaptive_agent_harness.contracts.integration import OnboardedAgent
from adaptive_agent_harness.contracts.offline_execution import (
    OfflineInstallationApproval,
    OfflineInstallationResult,
    SecureOfflineInstallationPlan,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.requirements import (
    RequirementAnalysis,
    requirement_analysis_for,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.secure_build import (
    BuildSandbox,
    SecureBuildResult,
    SecureSourceBuildPlan,
)
from adaptive_agent_harness.contracts.simulator import (
    SimulatorOperation,
    SimulatorRequirement,
    SimulatorResponse,
    assess_simulator,
)
from adaptive_agent_harness.contracts.wheel_build import (
    InstallationReadiness,
    SourceBuildApproval,
    SourceBuildPlan,
    SourceBuildRequest,
    SourceBuildResult,
)
from adaptive_agent_harness.contracts.wheel_policy import DistributionSourceApproval
from adaptive_agent_harness.data import LocalFilePipeline, PreparedData
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.harness.builder import ContainerPackage
from adaptive_agent_harness.optimizer.planner import validate_patch
from adaptive_agent_harness.runtime.docker import DockerCLI

from .dependencies import EnvironmentDependencyResolver, LocalWheel
from .provisioning import EnvironmentBuilder, PythonEnvironmentRuntime
from .secure_build import SecureSourceBuildExecutor
from .simulator import SimulatorAdapter
from .wheel_build import SourceWheelBuilder, installation_readiness


@dataclass(frozen=True)
class CandidatePackage:
    directory: Path
    specification: ContainerHarnessSpecification
    prepared_data: PreparedData | None = None


class PortingService(Protocol):
    def materialize(
        self,
        plan: ExecutableCandidatePlan,
        baseline: Path,
        *,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        runtime_plan: BaselinePlan,
        output_root: Path,
        prepared_data: PreparedData | None = None,
        data_approval: DataApproval | None = None,
    ) -> CandidatePackage: ...


class PortingManager:
    def plan_device_configuration(
        self,
        target: TargetProfile,
        *,
        allowed_devices: tuple[str, ...],
        availability: dict[str, bool | None],
    ) -> dict:
        """Reuse Generator selection; this does not modify an Agent or grant GPU access."""
        from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator

        return HarnessSpecificationGenerator.propose_device_configuration(
            target, allowed_devices=allowed_devices, availability=availability
        )

    def bind_agent(
        self,
        specification: ContainerHarnessSpecification,
        agent: AgentProfile,
        *,
        model_files: dict[str, str] | None = None,
        model_root: Path | str | None = None,
        io_contract: dict[str, str] | None = None,
    ) -> AgentBinding:
        """Read-only model adapter around the pure Generator binding contract."""
        import hashlib
        import os
        from pathlib import Path

        from adaptive_agent_harness.data.local import regular_file
        from adaptive_agent_harness.harness._utils import no_symlink_ancestors
        from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator

        binding = HarnessSpecificationGenerator.bind_agent(
            specification,
            agent,
            model_files=model_files,
            model_root=model_root,
            io_contract=io_contract,
        )
        if binding.model_files:
            root = Path(binding.model_root)
            no_symlink_ancestors(root)
            for name, expected in binding.model_files.items():
                with regular_file(root, name) as stream:
                    before = os.fstat(stream.fileno())
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    after = os.fstat(stream.fileno())
                    fields = (
                        "st_dev",
                        "st_ino",
                        "st_size",
                        "st_mode",
                        "st_uid",
                        "st_gid",
                        "st_nlink",
                        "st_mtime_ns",
                        "st_ctime_ns",
                    )
                    if (
                        before.st_nlink != 1
                        or digest != expected
                        or any(getattr(before, k) != getattr(after, k) for k in fields)
                    ):
                        raise ValueError("AGENT_BINDING_MODEL_CHANGED")
        return binding

    def plan_edge_adaptation(
        self, state: "IncubationProject", request: "EdgePreparationRequest"
    ) -> "EdgeAdaptationPlan":
        """Phase17 composition of existing source/Hardware/Resolver planning only."""
        from .edge_adaptation import prepare_edge_plan

        return prepare_edge_plan(state, request)

    def open_memory_channel(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        hardware: HardwareHarnessPlan,
        plan: ConnectionSpecificationPlan,
        connection_id: UUID,
        *,
        schema: "DataSchema",
        limits: "PipelineLimits",
        read_approval: "IntegrationApproval",
        write_approval: "IntegrationApproval",
    ) -> "LocalMemoryChannel":
        """Exact planning fingerprints plus separate local delivery permissions."""
        from .local_bindings import LocalMemoryChannel

        self.validate_connection_plan(agent, target, hardware, plan)
        connection = next((c for c in plan.connections if c.connection_id == connection_id), None)
        if connection is None:
            raise ValueError("CONNECTION_NOT_IN_PLAN")
        return LocalMemoryChannel(
            connection, schema, limits, read_approval=read_approval, write_approval=write_approval
        )

    def invoke_local_metadata(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        hardware: HardwareHarnessPlan,
        plan: ConnectionSpecificationPlan,
        call: "LocalToolCall",
        *,
        approval: "IntegrationApproval",
        adapter: "LocalReadOnlyTools",
    ) -> "LocalToolReceipt":
        """Only built-in read-only local metadata; never a runtime Agent Tool bridge."""
        from .local_tools import LocalReadOnlyTools

        self.validate_connection_plan(agent, target, hardware, plan)
        if call.connection not in plan.connections or not isinstance(adapter, LocalReadOnlyTools):
            raise ValueError("TOOL_CONNECTION_NOT_IN_PLAN")
        return adapter.invoke(call, approval)

    def onboard_agent(
        self,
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
        """Static/common preparation entry point; no Runtime or Host reservation bypass."""
        from .onboarding import onboard

        return onboard(
            self,
            source,
            host=host,
            target=target,
            request=request,
            requirements=requirements,
            output_root=output_root,
            bindings=bindings,
            prepared_data=prepared_data,
            agent_id=agent_id,
            support_files=support_files,
            source_exclusions=source_exclusions,
        )

    def plan_connection_contracts(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        harness_plan: HardwareHarnessPlan,
        *,
        bindings: tuple[ConnectionBinding, ...] = (),
    ) -> ConnectionSpecificationPlan:
        """Extend the 7B review without changing its API or granting connection access."""
        from .connections import _specification

        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        target = TargetProfile.model_validate_json(target.model_dump_json())
        harness_plan = HardwareHarnessPlan.model_validate_json(harness_plan.model_dump_json())
        base = self.plan_connections(agent, target, harness_plan)
        return _specification(agent, target, harness_plan, base, bindings)

    def validate_connection_plan(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        harness_plan: HardwareHarnessPlan,
        connection_plan: ConnectionSpecificationPlan,
    ) -> None:
        connection_plan = ConnectionSpecificationPlan.model_validate_json(
            connection_plan.model_dump_json()
        )
        expected = self.plan_connection_contracts(
            agent, target, harness_plan, bindings=connection_plan.bindings
        )
        if content_hash(connection_plan.model_dump(mode="json")) != content_hash(
            expected.model_dump(mode="json")
        ):
            raise ValueError("CONNECTION_PLANNING_CONTEXT_MISMATCH")

    def validate_mock_connections(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        harness_plan: HardwareHarnessPlan,
        connection_plan: ConnectionSpecificationPlan,
        *,
        fixtures: tuple[MockConnectionFixture, ...] = (),
        policy: MockValidationPolicy | None = None,
    ) -> MockConnectionValidation:
        """Fixed in-memory fixtures only; there is no executable adapter injection point."""
        from .connections import _validate_mock

        connection_plan = ConnectionSpecificationPlan.model_validate_json(
            connection_plan.model_dump_json()
        )
        self.validate_connection_plan(agent, target, harness_plan, connection_plan)
        return _validate_mock(connection_plan, fixtures, policy or MockValidationPolicy())

    def compare_connection_environments(
        self,
        agent: AgentProfile,
        *,
        baseline_target: TargetProfile,
        baseline_harness: HardwareHarnessPlan,
        baseline_connections: ConnectionSpecificationPlan,
        target: TargetProfile,
        harness_plan: HardwareHarnessPlan,
        connection_plan: ConnectionSpecificationPlan,
    ) -> ConnectionEnvironmentComparison:
        self.validate_connection_plan(
            agent, baseline_target, baseline_harness, baseline_connections
        )
        self.validate_connection_plan(agent, target, harness_plan, connection_plan)
        before = {r.path: r.sha256 for r in baseline_connections.target_evidence}
        after = {r.path: r.sha256 for r in connection_plan.target_evidence}
        return ConnectionEnvironmentComparison(
            baseline_plan_sha256=content_hash(baseline_connections.model_dump(mode="json")),
            target_plan_sha256=content_hash(connection_plan.model_dump(mode="json")),
            changed_target_paths=tuple(
                sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
            ),
        )

    def plan_connections(
        self, agent: AgentProfile, target: TargetProfile, harness_plan: HardwareHarnessPlan
    ) -> PortingConnectionPlan:
        """Describe binding and validation work, without connecting, mounting or executing."""
        from adaptive_agent_harness.contracts.requirements import RequirementType as T

        HarnessSpecificationGenerator().validate_hardware_plan(agent, target, harness_plan)
        analysis = self.requirement_analysis(agent)
        conditions = {
            T.DATA_INPUT: (
                "Approve source identity, hash, read-only path, schema, cadence and replay order",
            ),
            T.DATA_OUTPUT: ("Approve separate bounded output path, retention and privacy policy",),
            T.DATA_PIPELINE: (
                "Approve data contract, adapter, validation, buffer and delivery limits",
            ),
            T.EXTERNAL_API: (
                "Confirm endpoint, secret reference, explicit network policy and mock/real validation",
            ),
            T.EXTERNAL_SERVICE: (
                "Confirm service protocol, availability, timeout and least-privilege adapter",
            ),
            T.TOOL: (
                "Confirm exact tool interface, permissions, policy and human approval; no raw commands inferred",
            ),
            T.MODEL_ARTIFACT: (
                "Confirm allowed model files, hashes, backend ABI and read-only loading contract",
            ),
            T.LOG_OUTPUT: ("Confirm output sink, redaction, retention and size limits",),
            T.FILESYSTEM: (
                "Approve exact path and access mode; prevent traversal, symlink and cross-root access",
            ),
            T.NETWORK: (
                "Network remains none; confirm necessity, endpoint allowlist and explicit policy approval",
            ),
            T.ENVIRONMENT: (
                "Supply approved variable or secret reference out of band; do not expose values",
            ),
        }
        return PortingConnectionPlan(
            harness_plan_sha256=content_hash(harness_plan.model_dump(mode="json")),
            analysis_sha256=content_hash(analysis.model_dump(mode="json")),
            target_sha256=content_hash(target.model_dump(mode="json")),
            items=tuple(
                ConnectionPlanningItem(
                    requirement=RequirementReference(
                        requirement_id=row.requirement_id,
                        evidence_id=content_hash(row.model_dump(mode="json")),
                    ),
                    requirement_type=row.requirement_type,
                    verification_status=row.verification_status,
                    disposition="UNKNOWN"
                    if row.verification_status == "UNKNOWN"
                    else "NEEDS_BINDING",
                    validation_conditions=conditions[row.requirement_type],
                )
                for row in analysis.requirements
                if row.requirement_type in conditions
            ),
        )

    @staticmethod
    def requirement_analysis(agent: AgentProfile) -> RequirementAnalysis:
        """Pure connection requirements view; does not bind or execute external services."""
        return requirement_analysis_for(agent)

    def prepare_secure_offline_installation(
        self,
        plan: OfflineInstallationPlan,
        *,
        output_bytes: int = 64 * 1024**2,
        verify_disk_exhaustion: bool = False,
        wheel_roots: dict[str, Path] | None = None,
        batches: tuple[InstallationBatch, ...] = (),
    ) -> SecureOfflineInstallationPlan:
        from .offline_installation import SecureOfflineInstallationExecutor

        return SecureOfflineInstallationExecutor().prepare(
            plan,
            output_bytes=output_bytes,
            verify_disk_exhaustion=verify_disk_exhaustion,
            wheel_roots=wheel_roots,
            batches=batches,
        )

    def execute_offline_installation(
        self,
        plan: SecureOfflineInstallationPlan,
        approval: OfflineInstallationApproval,
        *,
        wheel_roots: dict[str, Path],
    ) -> OfflineInstallationResult:
        from .offline_installation import SecureOfflineInstallationExecutor

        return SecureOfflineInstallationExecutor().execute(plan, approval, wheel_roots=wheel_roots)

    def prepare_offline_installation(
        self,
        specification: EnvironmentSpecification,
        wheel_roots: dict[str, Path],
        *,
        managed_root: Path,
        sandbox: BuildSandbox,
        runtime_manifest: Path,
        libraries_manifest: Path,
        require_distinct_user_namespace: bool = True,
        startup_diagnostic: StartupDiagnosticBinding | None = None,
        disk_budget_bytes: int = 6 * 1024**3,
        installer_resource_limits: ResourceLimits | None = None,
    ) -> OfflineInstallationPlan:
        return EnvironmentBuilder(managed_root).prepare_offline_installation(
            specification,
            wheel_roots,
            sandbox=sandbox,
            runtime_manifest=runtime_manifest,
            libraries_manifest=libraries_manifest,
            require_distinct_user_namespace=require_distinct_user_namespace,
            startup_diagnostic=startup_diagnostic,
            disk_budget_bytes=disk_budget_bytes,
            installer_resource_limits=installer_resource_limits,
        )

    def prepare_secure_source_build(
        self, plan: SourceBuildPlan, sandbox: BuildSandbox
    ) -> SecureSourceBuildPlan:
        return SecureSourceBuildExecutor().prepare(plan, sandbox)

    def execute_source_wheel(
        self, plan: SecureSourceBuildPlan, approval: SourceBuildApproval
    ) -> SecureBuildResult:
        return SecureSourceBuildExecutor().execute(plan, approval)

    def plan_source_wheel(self, request: SourceBuildRequest) -> SourceBuildPlan:
        """Static review only; does not build, install or execute source."""
        return SourceWheelBuilder().plan(request)

    def installation_readiness(
        self,
        specification: EnvironmentSpecification,
        wheel_roots: dict[str, Path],
        *,
        required_versions: dict[str, str],
        source_plans: tuple[SourceBuildPlan, ...] | None = None,
        source_results: tuple[SourceBuildResult, ...] = (),
        native_compatibility: Fact[bool] | None = None,
        managed_root: Path,
    ) -> InstallationReadiness:
        return installation_readiness(
            specification,
            wheel_roots,
            required_versions=required_versions,
            source_plans=source_plans,
            source_results=source_results,
            native_compatibility=native_compatibility,
            managed_root=managed_root,
        )

    def __init__(
        self,
        *,
        local_pipeline: LocalFilePipeline | None = None,
        simulator: SimulatorAdapter | None = None,
    ):
        self.local_pipeline, self.simulator = local_pipeline, simulator

    def resolve_hardware_environment(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        *,
        context: CompatibilityTarget,
        locks: tuple[bytes, ...],
        metadata: tuple[DistributionMetadata, ...],
        variants: tuple[DistributionVariant, ...],
        options: tuple[HardwareEnvironmentOption, ...],
        hardware_evidence: tuple[PackageHardwareEvidence, ...] = (),
        extra_requirements: tuple[str, ...] = (),
        current_versions: dict[str, str] | None = None,
        available_wheels: tuple[WheelArtifact, ...] = (),
        max_search_steps: int = 1000,
    ) -> HardwareResolutionPlan:
        return EnvironmentDependencyResolver().search_hardware(
            agent,
            target,
            context=context,
            locks=locks,
            metadata=metadata,
            variants=variants,
            options=options,
            hardware_evidence=hardware_evidence,
            extra_requirements=extra_requirements,
            current_versions=current_versions,
            available_wheels=available_wheels,
            max_search_steps=max_search_steps,
        )

    def search_environment_compatibility(
        self,
        agent: AgentProfile,
        *,
        locks: tuple[bytes, ...],
        metadata: tuple[DistributionMetadata, ...],
        options: tuple[EnvironmentSearchOption, ...],
        current_python: str,
        current_versions: dict[str, str],
        max_search_steps: int = 1000,
        available_wheels: tuple[WheelArtifact, ...] = (),
    ) -> EnvironmentResolutionPlan:
        """Static resolution plan only; no installation, download or execution."""
        return EnvironmentDependencyResolver().search(
            agent,
            locks=locks,
            metadata=metadata,
            options=options,
            current_python=current_python,
            current_versions=current_versions,
            max_search_steps=max_search_steps,
            available_wheels=available_wheels,
        )

    def reconcile_environment(
        self,
        agent: AgentProfile,
        *,
        locks: tuple[bytes, ...],
        python_version: str,
        compatible_tags: tuple[str, ...],
        metadata: tuple[DistributionMetadata, ...],
        extra_requirements: tuple[str, ...] = (),
        local_wheels: tuple[LocalWheel, ...] = (),
        max_search_steps: int = 1000,
        static_target: CompatibilityTarget | None = None,
    ) -> DependencyReconciliation:
        return EnvironmentDependencyResolver().reconcile(
            agent,
            locks=locks,
            python_version=python_version,
            compatible_tags=compatible_tags,
            metadata=metadata,
            extra_requirements=extra_requirements,
            local_wheels=local_wheels,
            max_search_steps=max_search_steps,
            static_target=static_target,
        )

    def assess_agent_adaptation(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        *,
        context: CompatibilityTarget,
        metadata: tuple[DistributionMetadata, ...] = (),
        locks: tuple[bytes, ...] = (),
        artifact_reports: tuple[dict, ...] = (),
        runtime_evidence: dict | None = None,
        host: HostProfile | None = None,
        request: ContainerHarnessRequest | None = None,
    ):
        """Generic static composition; no grants, imports, downloads or execution."""
        from .agent_diagnosis import assess_agent_adaptation

        return assess_agent_adaptation(
            self,
            agent,
            target,
            context=context,
            metadata=metadata,
            locks=locks,
            artifact_reports=artifact_reports,
            runtime_evidence=runtime_evidence,
            host=host,
            request=request,
        )

    def resolve_environment(
        self,
        agent: AgentProfile,
        *,
        locks: tuple[bytes, ...],
        python_version: str,
        compatible_tags: tuple[str, ...],
        extra_requirements: tuple[str, ...] = (),
        local_wheels: tuple[LocalWheel, ...] = (),
        distribution_sources: tuple[DistributionSourceApproval, ...] = (),
    ) -> DependencyResolution:
        """Static lock/wheel preparation, distinct from Agent execution authority."""
        return EnvironmentDependencyResolver().resolve(
            agent,
            locks=locks,
            python_version=python_version,
            compatible_tags=compatible_tags,
            extra_requirements=extra_requirements,
            local_wheels=local_wheels,
            distribution_sources=distribution_sources,
        )

    def provision_python_environment(
        self,
        specification: EnvironmentSpecification,
        approval: ProvisionApproval,
        *,
        managed_root: Path,
        wheel_root: Path | None = None,
        install: bool = False,
        runtime: PythonEnvironmentRuntime | None = None,
    ) -> ProvisionResult:
        return EnvironmentBuilder(managed_root, python=runtime).build_python(
            specification, approval, wheel_root=wheel_root, install=install
        )

    def provision_container_environment(
        self,
        specification: EnvironmentSpecification,
        approval: ProvisionApproval,
        *,
        managed_root: Path,
        wheel_root: Path,
        harness: ContainerHarnessSpecification,
        docker: DockerCLI,
    ) -> ProvisionResult:
        """Build an approved dependency image; never run an Agent container."""
        return EnvironmentBuilder(managed_root).build_container(
            specification, approval, wheel_root=wheel_root, harness=harness, docker=docker
        )

    def plan_px4_telemetry_harness(
        self,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        profile: "PX4TelemetryProfile",
        fixture: Path,
    ) -> tuple[ContainerHarnessSpecification, dict[str, bytes]]:
        """Read-only telemetry profile over the same Core and Harness Generator."""
        from .px4 import px4_specification

        return px4_specification(agent, host, target, profile, fixture)

    def plan_ros2_harness(
        self,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        profile: "ROS2RuntimeProfile",
        fixture: Path,
    ) -> tuple[ContainerHarnessSpecification, dict[str, bytes]]:
        """Pure ROS profile translation over existing Compatibility and Generator."""
        from .ros2 import ros2_specification

        return ros2_specification(agent, host, target, profile, fixture)

    def review_edge_porting(
        self,
        specification: ContainerHarnessSpecification,
        *,
        image_inspect: dict,
        daemon_info: dict,
        buildkit_available: bool,
    ) -> dict:
        """Static review; reuses Docker policy translation, confers no permission."""
        from adaptive_agent_harness.porting.edge import edge_review

        return edge_review(
            specification,
            image_inspect=image_inspect,
            daemon_info=daemon_info,
            buildkit_available=buildkit_available,
        )

    def review_arm64_readiness(
        self, lock_path: Path, lock_sha256: str, hardware_profile: Path
    ) -> dict:
        """Offline pinned-artifact audit; never authorizes ARM execution."""
        from .arm64_readiness import arm64_readiness

        return arm64_readiness(lock_path, lock_sha256, hardware_profile)

    def plan_arm64_dependencies(
        self, lock_path: Path, lock_sha256: str, hardware_profile: Path
    ) -> dict:
        """Exact native package constraints and read-only binfmt observations, no downloads."""
        from .arm64_readiness import arm64_dependency_plan

        return arm64_dependency_plan(lock_path, lock_sha256, hardware_profile)

    def plan_arm64_runtime(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        *,
        lock_path: Path,
        lock_sha256: str,
        hardware_profile: Path,
    ) -> dict:
        """Existing Generator review plus pinned ARM audit, never executable packaging."""
        from .arm64_closure import runtime_contract

        if target.hardware.platform.architecture.value not in {"arm64", "aarch64"}:
            raise ValueError("ARM64_TARGET_PROFILE_REQUIRED")
        stored = json.loads(hardware_profile.read_bytes())
        if TargetProfile.model_validate(stored["target"]) != target:
            raise ValueError("ARM64_TARGET_PROFILE_CHANGED")
        audit = self.review_arm64_readiness(lock_path, lock_sha256, hardware_profile)
        plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
        return runtime_contract(audit, plan.model_dump(mode="json"))

    def review_arm64_artifact_closure(
        self, reports: tuple[dict, ...] = (), *, bindings: tuple[dict, ...] = ()
    ) -> dict:
        """Acquired reports plus existing Resolver; no implicit target reuse approval."""
        from .arm64_artifacts import dependency_review

        return dependency_review(reports, bindings=bindings)

    def prepare_arm64_dependency_lock(
        self,
        reports: tuple[dict, ...],
        pure_bindings: tuple[dict, ...],
        observation: dict,
        *,
        pure_reports: tuple[dict, ...] = (),
    ) -> dict:
        """Extend the existing Resolver path with a typed, non-installable target inventory."""
        from packaging.utils import parse_wheel_filename

        from .arm64_closure import dependency_lock_preparation

        if any(
            r["native_files"]
            or any(
                t.platform != "any" or t.abi != "none"
                for t in parse_wheel_filename(r["artifact"]["filename"])[3]
            )
            for r in pure_reports
        ):
            raise ValueError("ARM64_PURE_REPORT_HAS_PLATFORM_OR_NATIVE_CODE")
        resolution = self.review_arm64_artifact_closure(reports + pure_reports)
        return dependency_lock_preparation(
            reports, pure_bindings, resolution["target_reconciliation"], observation
        ).model_dump(mode="json")

    def prepare_arm64_execution_foundation(
        self, lock: dict, base_candidates: tuple[dict, ...], qemu_candidate: dict
    ) -> dict:
        """Offline Base/QEMU/Mount design; never a runtime approval or runner."""
        from .arm64_readiness import execution_foundation_preparation

        return execution_foundation_preparation(lock, base_candidates, qemu_candidate)

    def bind_arm64_child_execution(self, plan: dict, runtime: dict) -> dict:
        """Bind existing Agent argv to explicit QEMU without dispatch or source edits."""
        from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
        from adaptive_agent_harness.runtime.child_measurement import agent_execution_argv

        from .vision_standalone_review import digest

        binding = QemuPythonBinding.model_validate(runtime).model_dump(mode="json")
        original = plan.get("agent_argv", [])
        if (
            not original
            or original[0] not in {"/usr/bin/python3", binding["python"]}
            or "/opt/agent/src/main.py" not in original[1:]
        ):
            raise ValueError("ARM64_ORIGINAL_PYTHON_AGENT_ENTRYPOINT_REQUIRED")
        bound = {
            **plan,
            "agent_argv": [binding["python"], *original[1:]],
            "target_architecture": "aarch64",
            "qemu_runtime": binding,
            "qemu_runtime_sha256": content_hash(binding),
        }
        return {
            "plan": bound,
            "argv": agent_execution_argv(bound),
            "original_argv_sha256": digest(json.dumps(original).encode()),
            "execution_authority": False,
            "runtime_verified": False,
        }

    def prepare_harness(
        self,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        request: ContainerHarnessRequest,
        *,
        output_root: Path,
        prepared_data: PreparedData | None = None,
        support_files: dict[str, bytes] | None = None,
    ) -> ContainerPackage:
        """Prepare a baseline package without granting build or execution permission."""
        specification = HarnessSpecificationGenerator().generate(
            agent, target, host, CompatibilityEngine().assess(agent, target), request
        )
        return ContainerHarnessBuilder().build(
            specification,
            agent,
            target,
            host,
            output_root=output_root,
            prepared_data=prepared_data,
            support_files=support_files,
        )

    def prepare_data(
        self,
        specification: DataPipelineSpecification,
        *,
        approval: DataApproval,
        output_root: Path,
        previous_version: DataPipelineVersion | None = None,
    ) -> PreparedData:
        if self.local_pipeline is None:
            raise ValueError("DATA_ADAPTER_UNAVAILABLE")
        return self.local_pipeline.prepare(
            specification,
            approval=approval,
            output_root=output_root,
            previous_version=previous_version,
        )

    def invoke_simulator(
        self,
        operation: SimulatorOperation,
        payload: dict[str, JsonValue] | None = None,
    ) -> SimulatorResponse:
        if self.simulator is None:
            return SimulatorResponse(
                operation=operation, status="UNKNOWN", error_code="ADAPTER_UNAVAILABLE"
            )
        return self.simulator.invoke(operation, payload)

    def validate_simulator(self, requirement: SimulatorRequirement) -> ValidationStatus:
        if self.simulator is None:
            return ValidationStatus.UNKNOWN
        return assess_simulator(requirement, self.simulator.capability)

    def materialize(
        self,
        plan: ExecutableCandidatePlan,
        baseline: Path,
        *,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        runtime_plan: BaselinePlan,
        output_root: Path,
        prepared_data: PreparedData | None = None,
        data_approval: DataApproval | None = None,
    ) -> CandidatePackage:
        plan = ExecutableCandidatePlan.model_validate_json(plan.model_dump_json())
        builder = ContainerHarnessBuilder()
        manifest = builder.verify(baseline)
        raw, _ = read_regular(baseline, "harness.yaml", 16 * 1024**2)
        if hashlib.sha256(raw).hexdigest() != manifest.specification_sha256:
            raise ValueError("SPECIFICATION_CHANGED")
        spec = ContainerHarnessSpecification.model_validate_json(raw)
        if manifest.specification_sha256 != plan.experiment.baseline.harness_sha256:
            raise ValueError("BASELINE_PACKAGE_MISMATCH")
        binding = builder.data_binding(baseline, spec)
        patch = plan.patch
        validate_patch(
            patch,
            spec,
            runtime_plan,
            agent,
            target,
            buffer_records=binding.specification.limits.buffer_records if binding else None,
        )
        if CompatibilityEngine().assess(agent, target).verdict.value == "UNSUPPORTED":
            raise ValueError("TARGET_UNSUPPORTED")
        data = spec.model_dump(mode="json")
        if patch.field.startswith("resource_limits."):
            data["resource_limits"][patch.field.split(".")[1]] = patch.after
        elif patch.field == "agent_argument":
            data["argv"][patch.configuration.argument_index] = str(patch.after)
        if binding:
            if patch.field == "limits.buffer_records":
                if prepared_data is None and plan.pipeline_specification and data_approval:
                    prepared_data = self.prepare_data(
                        plan.pipeline_specification,
                        approval=data_approval,
                        output_root=output_root,
                        previous_version=binding.version,
                    )
                if prepared_data is None:
                    raise ValueError("APPROVED_PIPELINE_REQUIRED")
                new = prepared_data.binding
                validate_candidate_data(plan, binding, prepared_data)
                data["data_requirement"]["pipeline_specification_sha256"] = (
                    new.version.specification_sha256
                )
            else:
                if prepared_data and prepared_data.binding != binding:
                    raise ValueError("PIPELINE_VERSION_MISMATCH")
                prepared_data = PreparedData(baseline / "data", binding)
        elif prepared_data is not None or patch.field == "limits.buffer_records":
            raise ValueError("UNEXPECTED_PIPELINE")
        data.update(
            harness_id=str(plan.candidate.resulting_harness_id),
            parent_harness_id=str(spec.harness_id),
            version=f"candidate-{plan.candidate.candidate_id}",
        )
        new_spec = ContainerHarnessSpecification.model_validate(data)
        support_files = {
            name: read_regular(baseline, "harness/" + name, 16 * 1024**2)[0]
            for name in new_spec.support_files
        }
        package = builder.build(
            new_spec,
            agent,
            target,
            host,
            output_root=output_root,
            package_name=f"candidate-{plan.candidate.candidate_id}",
            prepared_data=prepared_data,
            support_files=support_files,
        )
        return CandidatePackage(package.directory, new_spec, prepared_data)


def validate_candidate_data(
    plan: ExecutableCandidatePlan,
    binding: DataPipelineBinding | None,
    prepared_data: PreparedData | None,
) -> None:
    """Shared policy for fresh materialization and immutable reviewed packages."""
    if binding is None:
        if prepared_data is not None or plan.patch.field == "limits.buffer_records":
            raise ValueError("UNEXPECTED_PIPELINE")
        return
    if plan.patch.field != "limits.buffer_records":
        if prepared_data is not None and prepared_data.binding != binding:
            raise ValueError("PIPELINE_VERSION_MISMATCH")
        return
    if prepared_data is None:
        raise ValueError("APPROVED_PIPELINE_REQUIRED")
    new = prepared_data.binding
    expected = binding.specification.model_dump(mode="json")
    expected["limits"]["buffer_records"] = plan.patch.after
    actual = new.specification.model_dump(mode="json")
    for field in ("version", "parent_version_id", "changes"):
        expected[field] = actual[field]
    if (
        content_hash(expected) != content_hash(actual)
        or new.version.parent_version_id != binding.version.version_id
        or new.version.output_sha256 != binding.version.output_sha256
        or plan.pipeline_specification is None
        or content_hash(actual) != content_hash(plan.pipeline_specification.model_dump(mode="json"))
    ):
        raise ValueError("PIPELINE_CHANGE_MISMATCH")
