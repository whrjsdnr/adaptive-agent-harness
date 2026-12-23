"""Pinned local-image policy over the existing Docker adapter; no host Agent process."""

import hashlib
import http.client
import json
import re
import socket
from pathlib import Path

from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionApproval
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.runtime.docker import DockerCLI, RuntimeFailure


def implementation_hash() -> str:
    """Bind the executable path, including inherited implementation and host coordination."""
    root = Path(__file__).parents[1]
    paths = tuple(sorted(str(path.relative_to(root)) for path in root.rglob("*.py")))
    return hashlib.sha256(
        b"".join(p.encode() + b"\0" + (root / p).read_bytes() for p in paths)
    ).hexdigest()


class ManagedDockerCLI(DockerCLI):
    """Only reviewed local immutable base images, with inherited policy inspection."""

    def __init__(self, approval: ManagedExecutionApproval, *, binary: str = "/usr/bin/docker"):
        super().__init__(binary=binary)
        self.approval = approval

    def preflight(self) -> dict:
        self.approval.require_current()
        if implementation_hash() != self.approval.implementation_sha256:
            raise RuntimeFailure("IMPLEMENTATION_CHANGED", "Execution code differs from review")
        if (
            hashlib.sha256(Path(self.binary).read_bytes()).hexdigest()
            != self.approval.docker_sha256
        ):
            raise RuntimeFailure("DOCKER_TOOL_CHANGED", "Docker binary differs from review")
        info = super().preflight()
        if info.get("CgroupVersion") != "2":
            raise RuntimeFailure("CGROUP_V2_REQUIRED", "CPU/RAM/PID enforcement requires cgroup v2")
        if not self.approval.allow_shared_user_namespace:
            raise RuntimeFailure("USER_NAMESPACE_UNVERIFIED", "Shared namespace not approved")
        observer = getattr(self, "daemon_observer", None)
        if observer is not None:
            observer(info)
        return info

    def build(
        self,
        root: Path,
        tag: str,
        spec: ContainerHarnessSpecification,
        timeout: float,
        network: bool,
    ) -> str:
        self.approval.require_current()
        if spec.installation.mode not in (
            ("NONE", "PREINSTALLED") if self.approval.allow_preinstalled else ("NONE",)
        ):
            raise RuntimeFailure("UNAPPROVED_INSTALLATION", "Provisioning is a separate approval")
        raw_spec, _ = read_regular(root, "harness.yaml", 16 * 1024**2)
        if hashlib.sha256(raw_spec).hexdigest() != self.approval.execution.specification_sha256:
            raise RuntimeFailure("APPROVAL_MISMATCH", "Specification differs from approval")
        from adaptive_agent_harness.harness.builder import (
            ContainerHarnessBuilder,
            render_dockerfile,
        )

        binding = ContainerHarnessBuilder().data_binding(root, spec)
        if binding is not None and not self.approval.allow_prepared_data:
            raise RuntimeFailure("UNAPPROVED_DATA", "Prepared data is outside this approval")
        dockerfile, _ = read_regular(root, "Dockerfile", 1024**2)
        if dockerfile != render_dockerfile(spec, binding):
            raise RuntimeFailure(
                "UNSAFE_BUILD_INSTRUCTIONS", "Dockerfile differs from canonical Builder output"
            )
        image = json.loads(
            self.command(["image", "inspect", spec.image.reference], cwd=root).stdout
        )[0]
        if (
            image.get("Id") != self.approval.base_image_id
            or spec.image.reference not in image.get("RepoDigests", [])
            or f"{image.get('Os')}/{image.get('Architecture')}" != spec.container_platform.value
            or image.get("Config", {}).get("Volumes")
            or image.get("Config", {}).get("OnBuild")
        ):
            raise RuntimeFailure("BASE_IMAGE_MISMATCH", "Local immutable base image differs")
        image_id = super().build(root, tag, spec, timeout, False)
        observer = getattr(self, "image_observer", None)
        if observer is not None:
            observer(image_id)
        return image_id

    def verify_policy(self, name: str, spec: ContainerHarnessSpecification) -> None:
        super().verify_policy(name, spec)
        data = self.inspect(name)
        host = data["HostConfig"]
        if (
            host.get("PidMode") not in ("", "private")
            or host.get("IpcMode") not in ("", "private")
            or host.get("UsernsMode") == "host"
            or host.get("Binds")
            or host.get("PortBindings")
            or host.get("PublishAllPorts")
            or host.get("RestartPolicy", {}).get("Name") not in ("", "no")
        ):
            raise RuntimeFailure("POLICY_MISMATCH", "Namespace/mount/restart policy differs")

    def measure(self, name: str) -> tuple[float | None, int | None]:
        """Read bounded local Engine stats. No remote HTTP, exec, or Agent socket exposure.

        CPU and peak are cumulative observations, not guaranteed final lifetime totals.
        cgroup v2 usually omits max_usage; never substitute an ordinary RSS sample.
        """
        if not re.fullmatch(r"aah-[0-9a-f-]{36}", name):
            raise ValueError("INVALID_MANAGED_CONTAINER_NAME")
        connection = http.client.HTTPConnection("localhost", timeout=3)
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stream.settimeout(3)
        try:
            stream.connect(self.endpoint.removeprefix("unix://"))
            connection.sock = stream
            connection.request("GET", f"/containers/{name}/stats?stream=false&one-shot=true")
            response = connection.getresponse()
            raw = response.read(1048577)
            if response.status != 200 or len(raw) > 1048576:
                raise ValueError("ENGINE_STATS_UNAVAILABLE")
            data = json.loads(raw)
            cpu = data.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage")
            peak = data.get("memory_stats", {}).get("max_usage")
            if cpu is not None and (type(cpu) is not int or cpu < 0):
                raise ValueError("INVALID_ENGINE_CPU")
            if peak is not None and (type(peak) is not int or peak < 0):
                raise ValueError("INVALID_ENGINE_MEMORY")
            return cpu / 1e9 if cpu is not None else None, peak
        except (OSError, http.client.HTTPException) as exc:
            raise RuntimeFailure("TELEMETRY_UNAVAILABLE", type(exc).__name__) from exc
        finally:
            connection.close()
            stream.close()
