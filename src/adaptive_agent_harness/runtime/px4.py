"""PX4 uses the existing Engine BuildKit and BaselineRunner lifecycle, never a new engine."""

import json
import time
from pathlib import Path

from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionApproval
from adaptive_agent_harness.contracts.px4 import PX4LocalRuntimeImage
from adaptive_agent_harness.runtime.docker import CommandResult, RuntimeFailure
from adaptive_agent_harness.runtime.engine_buildkit import EngineBuildKitDockerCLI


class PX4DockerCLI(EngineBuildKitDockerCLI):
    """Map one exact BaselineRunner tag to the existing reviewed BuildKit tag convention."""

    raw_telemetry: bytes | None = None

    def __init__(
        self,
        approval: ManagedExecutionApproval,
        *,
        config_directory: Path,
        local_runtime: PX4LocalRuntimeImage | None = None,
    ) -> None:
        from adaptive_agent_harness.harness._utils import no_symlink_ancestors

        no_symlink_ancestors(config_directory)
        if not config_directory.is_absolute() or config_directory.exists():
            raise ValueError("PX4_FRESH_CREDENTIAL_FREE_DOCKER_CONFIG_REQUIRED")
        super().__init__(approval)
        self.local_runtime = local_runtime
        self.environment = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "DOCKER_CONFIG": str(config_directory),
        }

    def _cleanup_budget(self) -> float:
        if not hasattr(self, "_cleanup_deadline"):
            self._cleanup_deadline = time.monotonic() + 5
        self.operation_deadline = self._cleanup_deadline
        return self._cleanup_deadline

    def start(self, name: str, timeout: float, limit: int) -> None:
        self.operation_deadline = time.monotonic() + timeout
        return super().start(name, timeout, limit)

    def stop(self, name: str) -> None:
        self._cleanup_budget()
        return super().stop(name)

    def _tag(self, tag: str) -> str:
        if tag != f"adaptive-baseline:{self.approval.run_id}":
            raise ValueError("PX4_BUILD_TAG_NOT_APPROVED")
        return f"aah-phase12-{self.approval.run_id}:trial"

    def build(
        self,
        root: Path,
        tag: str,
        spec: ContainerHarnessSpecification,
        timeout: float,
        network: bool,
    ) -> str:
        qualification = getattr(self, "local_runtime", None)
        if spec.image.reference.startswith("aah-px4-runtime@") or qualification is not None:
            from adaptive_agent_harness.porting.px4_runtime_image import verify_local_runtime_image

            if qualification is None or spec.image.reference != qualification.reference:
                raise ValueError("PX4_LOCAL_RUNTIME_ADAPTER_BINDING_REQUIRED")
            self.approval.require_current()
            if self.approval.base_image_id != qualification.image_id:
                raise ValueError("PX4_LOCAL_IMAGE_APPROVAL_MISMATCH")
            image = json.loads(
                self.command(["image", "inspect", qualification.reference], cwd=root).stdout
            )[0]
            verify_local_runtime_image(image, qualification)
        result = super().build(root, self._tag(tag), spec, timeout, network)
        self._owned_image = result
        self._owned_harness = str(spec.harness_id)
        return result

    def logs(self, name: str, limit: int) -> CommandResult:
        output = self.finish_logs(name, limit, self._cleanup_budget())
        if not output.truncated:
            # Preserve only the exact approved synthetic reader result before the
            # legacy Runner redacts public environment values in its generic logs.
            self.raw_telemetry = output.stdout
        return output

    def remove(self, name: str) -> None:
        deadline = self._cleanup_budget()
        if name in self._captures:
            thread, _ = self._captures[name]
            thread.join(timeout=max(0, deadline - time.monotonic()))
            if thread.is_alive():
                raise RuntimeFailure("CLEANUP_FAILED", "Attach did not exit within cleanup budget")
        return super().remove(name)

    def remove_image(self, tag: str) -> None:
        mapped = self._tag(tag)
        found = self.command(["image", "ls", "-q", mapped], cwd=Path("/")).stdout.strip()
        if found:
            image = json.loads(self.command(["image", "inspect", mapped], cwd=Path("/")).stdout)[0]
            if (
                image["Id"] != getattr(self, "_owned_image", None)
                or image["Id"] == self.approval.base_image_id
                or image.get("Config", {}).get("Labels", {}).get("org.adaptive-harness.id")
                != getattr(self, "_owned_harness", None)
            ):
                raise RuntimeFailure(
                    "PX4_IMAGE_CLEANUP_OWNERSHIP_UNVERIFIED", "Refuse foreign image"
                )
            super().remove_image(mapped)
