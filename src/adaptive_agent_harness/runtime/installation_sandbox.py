"""Offline installation adapter reusing DockerBuildSandbox enforcement and cleanup."""

import json
import os
import time
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.offline_execution import SecureOfflineInstallationPlan

from .build_sandbox import DockerBuildSandbox


def installation_mounts(plan, batches=()):
    """No Agent source/models are exposed to an installer; only verified private copies."""
    from adaptive_agent_harness.contracts.installation import InstallationMount

    root = Path(plan.candidate_root)
    mounts = [
        m for m in plan.mounts if m.readonly and Path(m.source).is_relative_to(root / "readonly")
    ]
    mounts.extend(
        InstallationMount(
            source=str(root / "readonly" / f"batch-{b.index}.lock"),
            destination=str(root / "readonly" / f"batch-{b.index}.lock"),
            readonly=True,
        )
        for b in batches
    )
    for name in ("source", "backend", "driver"):
        mounts.append(
            InstallationMount(source=str(root / name), destination="/" + name, readonly=True)
        )
    return tuple(mounts)


class DockerOfflineInstallationSandbox:
    def __init__(self, sandbox=None):
        self.sandbox = sandbox or DockerBuildSandbox()

    def run(self, root: Path, plan: SecureOfflineInstallationPlan) -> dict:
        p, s = plan.installation, plan.installation.sandbox
        deadline = time.monotonic() + s.timeout_seconds
        if os.geteuid() == 0:
            raise ValueError("NONROOT_HOST_REQUIRED")
        self.sandbox.preflight(root, s)
        output = str(Path(p.candidate_root) / "output")
        name = "aah-install-" + uuid4().hex
        args = [
            "create",
            "--pull=never",
            "--name",
            name,
            "--label",
            "org.adaptive-harness.offline-install=" + name,
            "--network=none",
            "--ipc=none",
            "--user=" + s.user,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--read-only",
            "--no-healthcheck",
            "--log-driver=none",
            "--pids-limit=" + str(s.pids),
            "--cpus=" + str(s.cpu_cores),
            "--memory=" + str(s.ram_bytes),
            "--memory-swap=" + str(s.ram_bytes),
            "--ulimit",
            f"cpu={s.cpu_seconds}:{s.cpu_seconds}",
            "--ulimit",
            f"fsize={plan.output_bytes}:{plan.output_bytes}",
            "--tmpfs="
            + output
            + f":rw,noexec,nosuid,nodev,size={plan.output_bytes},uid=10001,gid=10001,mode=0700",
            "--workdir=" + output,
            "--entrypoint=" + p.specification.interpreter,
        ]
        for key, value in sorted(plan.environment.items()):
            args.append("--env=" + key + "=" + value)
        sources = {}
        for m in plan.mounts:
            if any(c in m.source + m.destination for c in (",", "\n")):
                raise ValueError("UNSAFE_INSTALLATION_MOUNT")
            sources[m.destination] = m.source
            args += ["--mount", f"type=bind,src={m.source},dst={m.destination},readonly"]
        probe = s.model_dump(mode="json") | {"output_bytes": plan.output_bytes}
        args += [s.image_id, "-I", "-B", "-S", "/driver/install.py", "install", json.dumps(probe)]
        result = self.sandbox.execute_container(
            root,
            s,
            args,
            {src: dst for dst, src in sources.items()},
            name,
            deadline,
            output_limit=16 * 1024**2,
            mount_sources=sources,
        )
        # Docker diagnostics are not a trusted credential-safe log channel.
        result.pop("stderr", None)
        return result
