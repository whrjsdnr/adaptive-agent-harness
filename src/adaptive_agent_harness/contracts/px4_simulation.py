"""A separate, single-use DEV_TEST simulation scope; never a build grant."""

from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, content_hash
from .buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from .harness import ContainerHarnessSpecification
from .px4 import MESSAGE_TYPES, PX4TelemetryProfile
from .vision_input import CameraRuntimeBinding


class SimulationResourcePolicy(DevTestBuildKitWatchdogPolicy):
    """Personal simulation protection; measured minimum SITL resources remain unknown."""

    purpose: Literal["PX4_SIMULATION"] = "PX4_SIMULATION"
    build_seconds: Literal[150] = 150
    total_seconds: Literal[215] = 215
    observation_failures_allowed: Literal[0] = 0
    minimum_sitl_ram_evidence: Literal["UNKNOWN"] = "UNKNOWN"
    container_ram_bytes: Literal[3221225472] = 3 * 1024**3
    container_cpu_cores: Literal[2] = 2
    container_pids: Literal[128] = 128


class PX4SimulationSession(Contract):
    camera_runtime: CameraRuntimeBinding | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    standalone_support: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    benchmark_support: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    support_access_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    support_ancestor_receipt_path: str | None = Field(default=None, exclude_if=lambda v: v is None)
    support_ancestor_receipt_sha256: SHA256 | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    mode: Literal["DEV_TEST"] = "DEV_TEST"
    session_id: UUID
    run_id: UUID
    project_root: str
    execution_root: str
    support_root: str
    profile: PX4TelemetryProfile
    specification: ContainerHarnessSpecification
    support_sha256: dict[str, SHA256]
    implementation_sha256: SHA256
    acceptance_receipt_sha256: SHA256
    acceptance_receipt_path: str
    expires_at: AwareDatetime
    max_runs: Literal[1] = 1
    total_seconds: Literal[215] = 215
    minimum_available_bytes: Literal[4294967296, 2147483648] = 4 * 1024**3
    resource_policy: SimulationResourcePolicy | None = None
    px4_tmpfs: bool = False
    external_network: Literal[False] = False
    api_cost_usd: Literal[0] = 0
    image_builds: Literal[0] = 0
    hardware_control: Literal[False] = False
    world: Literal["/opt/aah-runtime/worlds/default.sdf"] = "/opt/aah-runtime/worlds/default.sdf"

    @model_validator(mode="after")
    def bound(self):
        p, s = self.profile, self.specification
        access_fields = (
            self.support_access_sha256,
            self.support_ancestor_receipt_path,
            self.support_ancestor_receipt_sha256,
        )
        if any(v is not None for v in access_fields) and not all(
            v is not None for v in access_fields
        ):
            raise ValueError("SUPPORT_ACCESS_BINDING_INCOMPLETE")
        if self.px4_tmpfs and self.resource_policy is None:
            raise ValueError("PX4_TMPFS_REQUIRES_DEV_TEST_POLICY")
        expected_files = {"px4-profile.json", "ros2_policy_probe.py", "simulation_supervisor.py"}
        if self.standalone_support:
            if self.benchmark_support or self.resource_policy is None:
                raise ValueError("STANDALONE_BALANCED_SCOPE_REQUIRED")
            expected_files.update(
                {"simulation_supervisor_base.py", "standalone_agent.py", "agent-binding.json"}
            )
        if self.benchmark_support:
            if self.resource_policy is None:
                raise ValueError("BENCHMARK_CAPTURE_REQUIRES_BALANCED_POLICY")
            expected_files.update(
                {"simulation_supervisor_base.py", "benchmark-config.json", "original_agent.py"}
            )
        extra_argv = ()
        if self.resource_policy is not None:
            if self.minimum_available_bytes != self.resource_policy.minimum_available_bytes:
                raise ValueError("SIMULATION_RESOURCE_POLICY_BINDING_INVALID")
            expected_files.add("simulation-resource-policy.json")
            # Optional personal CLI source/binary: exact hash-bound support only.
            expected_files.update(
                set(self.support_sha256) & {"gazebo_cli.cc", "gz", "telemetry_reader.py"}
            )
            extra_argv = ("--resource-policy", "/opt/harness/simulation-resource-policy.json")
        elif self.minimum_available_bytes != 4 * 1024**3:
            raise ValueError("STRICT_SIMULATION_POLICY_REQUIRED")
        if self.camera_runtime is not None:
            if (
                self.resource_policy is None
                or self.standalone_support
                or self.benchmark_support
                or "gz" not in self.support_sha256
                or "gazebo_cli.cc" in self.support_sha256
                or self.support_sha256["gz"] != self.camera_runtime.helper_sha256
                or not Path(self.camera_runtime.resource_root).is_relative_to(
                    Path(self.project_root) / "artifacts"
                )
                or not Path(self.camera_runtime.runtime_manifest_path).is_relative_to(
                    Path(self.project_root) / "artifacts"
                )
            ):
                raise ValueError("CAMERA_SIMULATION_SCOPE_INVALID")
            expected_files.add("camera-runtime.json")
        if (
            p.local_runtime is None
            or set(t.key for t in p.topics) != set(MESSAGE_TYPES)
            or p.message_evidence != "IMAGE_DEFINITIONS_VERIFIED"
            or s.compatibility.verdict.value != "FIT"
            or bool(s.mounts)
            or s.image.reference != p.image_reference
            or s.network.effective_network_mode != "none"
            or s.resource_limits.cpu_cores != 2
            or s.resource_limits.ram_bytes != p.ram_bytes
            or s.security.pids_limit != p.pids
            or s.security.user_id != 65532
            or s.security.group_id != 65532
            or s.security.read_only_rootfs_compatible.value is not True
            or s.placement is None
            or s.placement.cpu_affinity != p.cpu_affinity
            or s.placement.scratch_bytes != p.scratch_bytes
            or s.support_files != self.support_sha256
            or s.argv
            != (
                "/usr/bin/python3",
                "-B",
                "-u",
                "/opt/harness/simulation_supervisor.py",
                "--profile",
                "/opt/harness/px4-profile.json",
                "--profile-sha256",
                content_hash(p.model_dump(mode="json")),
            )
            + extra_argv
            or set(self.support_sha256) != expected_files
            or self.expires_at <= self.created_at
        ):
            raise ValueError("PX4_SIMULATION_SESSION_BINDING_INVALID")
        project, output, support, accepted = map(
            Path,
            (
                self.project_root,
                self.execution_root,
                self.support_root,
                self.acceptance_receipt_path,
            ),
        )
        if (
            any(
                not p.is_absolute()
                or ".." in p.parts
                or any(x in str(p) for x in (",", "\n", "\r"))
                for p in (project, output, support, accepted)
            )
            or not all(p.is_relative_to(project / "artifacts") for p in (output, support, accepted))
            or output.is_relative_to(support)
            or support.is_relative_to(output)
        ):
            raise ValueError("PX4_SIMULATION_PATH_SCOPE_INVALID")
        return self

    def require_current(self, now: datetime):
        if now >= self.expires_at:
            raise ValueError("PX4_SIMULATION_SESSION_EXPIRED")
