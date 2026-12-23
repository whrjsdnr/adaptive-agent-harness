"""Static Phase 8B review preparation; local Docker metadata only, never build/run/pull."""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

from adaptive_agent_harness.analyzer import TargetProfiler
from adaptive_agent_harness.contracts import (
    BaseImage,
    ContainerHarnessRequest,
    DependencyInstallation,
    OperationalRequirements,
    ResourceLimits,
    SecuritySettings,
    TargetProfile,
    known,
)
from adaptive_agent_harness.contracts.integration import PlatformConfiguration
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.porting.execution_review import prepare_execution_review
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.runtime.managed import implementation_hash


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    binary = str(Path(shutil.which("docker") or "/nonexistent/docker").resolve(strict=True))
    docker = DockerCLI(binary=binary)
    info = docker.preflight()
    image = json.loads(docker.command(["image", "inspect", args.image], cwd=root).stdout)[0]
    if (
        "@sha256:" not in args.image
        or args.image not in image.get("RepoDigests", [])
        or image.get("Os") != "linux"
        or image.get("Architecture") != "amd64"
        or image.get("Config", {}).get("Volumes")
        or image.get("Config", {}).get("OnBuild")
        or info.get("CgroupVersion") != "2"
    ):
        raise ValueError("PINNED_LOCAL_IMAGE_OR_CGROUP_UNAVAILABLE")
    version = next(
        v.split("=", 1)[1] for v in image["Config"]["Env"] if v.startswith("PYTHON_VERSION=")
    )
    output = args.output.absolute()
    output.mkdir(mode=0o700, exist_ok=False)
    host = TargetProfiler().profile_host()
    target = TargetProfile(
        name="Phase 8B local reference fixture",
        hardware=host.hardware,
        runtimes=host.runtimes,
        deployment=host.deployment,
    )
    limits = ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2)
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference=args.image,
            platforms=("linux/amd64",),
            python_version=known(version, "pinned local image ENV; not executed here"),
        ),
        argv=("/usr/local/bin/python3", "-I", "-B", "/opt/agent/app.py", "normal"),
        working_directory=known("/opt/agent", "reviewed fixture"),
        resource_limits=limits,
        network_required=known(False, "reviewed fixture"),
        source_complete=known(True, "existing repository fixture"),
        installation=DependencyInstallation(mode="NONE"),
        security=SecuritySettings(
            user_id=10001,
            group_id=10001,
            pids_limit=16,
            read_only_rootfs_compatible=known(True, "stdout-only reference fixture"),
        ),
    )
    registration = PortingManager().onboard_agent(
        root / "tests/fixtures/managed_agent",
        host=host,
        target=target,
        request=request,
        output_root=output,
        requirements=OperationalRequirements(
            os=known("Linux", "fixture contract"),
            architecture=known("x86_64", "fixture contract"),
            python_specifier=known(">=3.12,<3.13", "fixture contract"),
            min_cpu_cores=known(1, "fixture contract"),
            min_ram_bytes=known(16 * 1024**2, "fixture contract"),
            gpu_required=known(False, "fixture review"),
            cuda_required=known(False, "fixture review"),
            execution_mode=known("PYTHON", "fixture entry point"),
        ),
    )
    docker_sha = hashlib.sha256(Path(docker.binary).read_bytes()).hexdigest()
    tickets = []
    request_root = output / "requests"
    request_root.mkdir(mode=0o700)
    registrations = [registration]
    modes = (
        "normal",
        "normal",
        "normal",
        "normal",
        "nonzero",
        "timeout",
        "oom",
        "forced",
        "policy",
    )
    for index, mode in enumerate(modes):
        selected = registration
        selected_request = request
        if mode != "normal":
            selected_request = request.model_copy(update={"argv": (*request.argv[:-1], mode)})
            selected = PortingManager().onboard_agent(
                root / "tests/fixtures/managed_agent",
                host=host,
                target=target,
                request=selected_request,
                output_root=output,
                requirements=registration.agent.requirements,
                agent_id=registration.context.agent_id,
            )
            registrations.append(selected)
        plan = BaselinePlan(
            input_sha256=hashlib.sha256(("managed-reference-" + mode + ":v1").encode()).hexdigest(),
            expected_stdout=None if mode == "policy" else "ok\n",
            timeout_seconds=2 if mode == "timeout" else 15,
            build_timeout_seconds=30,
            log_limit_bytes=4096,
            measurement_repetition=index if 1 <= index <= 3 else 1,
            measurement_warmup=index == 0,
        )
        ticket = prepare_execution_review(
            selected,
            plan,
            output_directory=output / f"run-{index}",
            docker_sha256=docker_sha,
            base_image_id=image["Id"],
            allow_shared_user_namespace=True,
        )
        name, tag = f"aah-{ticket.context.run_id}", f"adaptive-baseline:{ticket.context.run_id}"
        request_file = request_root / f"{ticket.context.run_id}.json"
        request_file.write_text(ticket.model_dump_json(indent=2))
        request_file.chmod(0o400)
        labels = {
            "aah.context": ticket.context.digest,
            "aah.package": ticket.context.package_sha256,
            "aah.specification": ticket.context.harness_specification_sha256,
        }
        create = [
            docker.binary,
            "--host",
            docker.endpoint,
            "create",
            "--name",
            name,
            "--label",
            "org.adaptive-harness.run=" + name,
            "--network",
            "none",
            "--user",
            "10001:10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            "16",
            "--cpus",
            "1.0",
            "--memory",
            str(128 * 1024**2),
            "--memory-swap",
            str(128 * 1024**2),
            "--log-driver",
            "none",
            "--no-healthcheck",
            "--workdir",
            "/opt/agent",
            "--entrypoint",
            selected_request.argv[0],
            "--read-only",
        ]
        for key, value in sorted(labels.items()):
            create += ["--label", key + "=" + value]
        create += ["<locally-built-exact-image-id>", *selected_request.argv[1:]]
        tickets.append(
            {
                "request": ticket.model_dump(mode="json"),
                "mode": mode,
                "request_file": str(request_file),
                "request_file_sha256": hashlib.sha256(request_file.read_bytes()).hexdigest(),
                "commands": {
                    "build": [
                        docker.binary,
                        "--host",
                        docker.endpoint,
                        "build",
                        "--pull=false",
                        "--force-rm",
                        "--network",
                        "none",
                        "--platform",
                        "linux/amd64",
                        "--tag",
                        tag,
                        ".",
                    ],
                    "create": create,
                    "start": [docker.binary, "--host", docker.endpoint, "start", "--attach", name],
                    "wait": [docker.binary, "--host", docker.endpoint, "wait", name],
                    "stop_if_needed": [
                        docker.binary,
                        "--host",
                        docker.endpoint,
                        "stop",
                        "--time",
                        "1",
                        name,
                    ],
                    "kill_if_stop_fails": [docker.binary, "--host", docker.endpoint, "kill", name],
                    "remove_own_container": [
                        docker.binary,
                        "--host",
                        docker.endpoint,
                        "rm",
                        "--force",
                        "--volumes",
                        name,
                    ],
                    "remove_own_image_tag": [
                        docker.binary,
                        "--host",
                        docker.endpoint,
                        "image",
                        "rm",
                        tag,
                    ],
                },
            }
        )
    files = sorted((root / "src/adaptive_agent_harness").rglob("*.py")) + [
        root / "tests/integration/test_integrated_runtime.py",
        root / "tests/conftest.py",
        root / "tests/fixtures/managed_agent/app.py",
        Path(__file__).resolve(),
        Path(docker.binary),
    ]
    review = {
        "status": "REQUESTED_NOT_EXECUTED",
        "stage": "8B_BASELINE_HOST_SQLITE_INTEGRATION",
        "registration": registration.model_dump(mode="json"),
        "registrations": [r.model_dump(mode="json") for r in registrations],
        "configuration": PlatformConfiguration(
            capacity=limits, require_separate_user_namespace=False
        ).model_dump(mode="json"),
        "base_image_id": image["Id"],
        "base_image_digest": args.image,
        "image_python_env": version,
        "implementation_sha256": implementation_hash(),
        "docker_binary": docker.binary,
        "docker_sha256": docker_sha,
        "tickets": tickets,
        "protected_files": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        "execution_root": str(output / "execution-once"),
        "limits": {
            "containers": 9,
            "failure_and_isolation_cases": 5,
            "warmups": 1,
            "measurements": 3,
            "attempts_per_run": 1,
            "cpus": 1,
            "ram_bytes": 128 * 1024**2,
            "pids": 16,
            "total_seconds": 240,
            "build_timeout_seconds": 30,
            "run_timeout_seconds": 15,
            "log_bytes_per_run": 4096,
            "generated_logical_bytes_budget": 32 * 1024**2,
        },
        "security": {
            "network": "none",
            "user": "10001:10001",
            "rootfs": "read-only",
            "cap_drop": "ALL",
            "no_new_privileges": True,
            "user_namespace": "SHARED_EXPLICIT_TRIAL_ONLY",
            "host_bind_mounts": [],
            "agent_writable_paths": [],
            "docker_socket_exposed": False,
        },
        "build_resource_scope": "Agent CPU/RAM/PID enforced; local Docker build worker has no proven cgroup resource cap",
        "forbidden": [
            "SOC installation",
            "model inference",
            "external download",
            "network enablement",
            "package installation",
            "automatic retry",
            "Agent source changes",
            "operational promotion",
            "commit",
            "push",
        ],
        "not_covered": [
            "candidate execution; exact plans follow new baseline evidence",
            "real Runtime crash/reconnection",
            "actual SOC reports",
            "SERVER_VERIFIED",
            "lifetime CPU/RAM totals",
        ],
        "authorization": "Only explicit operator approval of this exact review SHA activates the three REQUESTED scopes per run",
        "cli_trial": "First normal run uses aah platform run with the exact included request file SHA; remaining runs use the same trusted facade",
        "command": [
            "timeout",
            "--signal=TERM",
            "--kill-after=10s",
            "240s",
            str(Path(sys.executable).absolute()),
            "-m",
            "pytest",
            "tests/integration/test_integrated_runtime.py",
            "--run-platform-runtime",
            "--platform-runtime-review",
            str(output / "execution-approval-request.json"),
            "--platform-runtime-review-sha256",
            "<this-file-sha256>",
            "--maxfail=1",
            "-q",
        ],
    }
    path = output / "execution-approval-request.json"
    path.write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n")
    print(
        json.dumps(
            {
                "review": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "containers_started": 0,
                "images_built": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
