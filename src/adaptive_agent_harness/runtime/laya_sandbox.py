"""Worker-specific driver over the unchanged secure sandbox enforcement/cleanup path."""

import json
import os
import time
from pathlib import Path

from adaptive_agent_harness.contracts.laya_worker import WorkerRequest
from adaptive_agent_harness.runtime.build_sandbox import DockerBuildSandbox
from adaptive_agent_harness.runtime.docker import DockerCLI


def private_cli(endpoint, *, binary):
    return DockerCLI(
        endpoint,
        binary=binary,
        environment={
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": "/nonexistent",
            "DOCKER_CONFIG": "/nonexistent",
        },
    )


class DockerLayaWorkerSandbox:
    evidence_kind = "UNVERIFIED"

    @staticmethod
    def arguments(request: WorkerRequest, stage: Path) -> list[str]:
        p, s = request.plan, request.plan.sandbox
        args = [
            "create",
            "--pull=never",
            "--name=aah-laya-" + p.request_id.hex,
            "--network=none",
            "--ipc=none",
            "--user=10001:10001",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--read-only",
            "--no-healthcheck",
            "--log-driver=none",
            "--pids-limit=16",
            "--cpus=1.0",
            "--memory=" + str(s.ram_bytes),
            "--memory-swap=" + str(s.ram_bytes),
            "--ulimit",
            f"cpu={s.cpu_seconds}:{s.cpu_seconds}",
            "--ulimit",
            f"fsize={p.max_output_bytes}:{p.max_output_bytes}",
            "--tmpfs",
            "/output:rw,noexec,nosuid,nodev,size=16777216,uid=10001,gid=10001,mode=0700",
            "--workdir=/output",
            "--entrypoint=/usr/local/bin/python3",
        ]
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": "/output",
            "TMPDIR": "/output",
            "HF_HOME": "/output/hf",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "CUDA_VISIBLE_DEVICES": "",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "USE_TF": "0",
        }
        args += [f"--env={k}={v}" for k, v in env.items()]
        for folder in ("model", "engine", "input"):
            source = str(stage / folder)
            if any(c in source for c in (",", "\n")):
                raise ValueError("WORKER_UNSAFE_MOUNT")
            args += ["--mount", f"type=bind,src={source},dst=/{folder},readonly"]
        args += [
            s.image_id,
            "-I",
            "-B",
            "-S",
            "/engine/adaptive_agent_harness/advisor/worker_entry.py",
        ]
        return args

    def run(self, request: WorkerRequest, stage: Path) -> dict:
        sandbox = DockerBuildSandbox(cli_factory=private_cli)
        sandbox.preflight(stage, request.plan.sandbox)
        cli = private_cli(request.plan.sandbox.endpoint, binary=request.plan.sandbox.docker_binary)
        name = "aah-laya-" + request.plan.request_id.hex
        existing = cli.command(
            ["ps", "--all", "--quiet", "--filter", "name=^/" + name + "$"], cwd=stage
        )
        if existing.truncated or existing.stdout.strip():
            raise ValueError("WORKER_CONTAINER_CONFLICT")
        payload = {
            "request": request.model_dump(mode="json"),
            "host_user_namespace": os.readlink("/proc/self/ns/user"),
        }
        encoded = json.dumps(payload, ensure_ascii=False).encode()
        if len(encoded) > 131072:
            raise ValueError("WORKER_ENVELOPE_LIMIT")
        with (stage / "input" / "request.json").open("xb") as f:
            f.write(encoded)
        (stage / "input" / "request.json").chmod(0o444)
        mounts = {f: "/" + f for f in ("model", "engine", "input")}
        return sandbox.execute_container(
            stage,
            request.plan.sandbox,
            self.arguments(request, stage),
            mounts,
            name,
            time.monotonic() + request.plan.timeout_seconds,
            output_limit=request.plan.max_output_bytes,
            mount_sources={v: str(stage / k) for k, v in mounts.items()},
            owned_cleanup=True,
        )
