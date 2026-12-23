"""Prepare packages/review only. Queries local Docker metadata; never build/start/pull."""

import argparse
import hashlib
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine, TargetProfiler
from adaptive_agent_harness.contracts import (
    BaseImage,
    ContainerHarnessRequest,
    ContainerPlatform,
    DependencyInstallation,
    ExecutionMode,
    OperationalRequirements,
    ResourceLimits,
    SecuritySettings,
    TargetProfile,
    known,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionApproval
from adaptive_agent_harness.contracts.runtime import BaselinePlan, ExecutionApproval
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.runtime.managed import implementation_hash


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", required=True, help="Existing exact repository@sha256 digest")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if "@sha256:" not in args.image:
        parser.error("exact digest required")
    binary = str(Path(shutil.which("docker") or "/nonexistent/docker").resolve(strict=True))
    docker = DockerCLI(binary=binary)
    info = docker.preflight()
    image = json.loads(docker.command(["image", "inspect", args.image], cwd=root).stdout)[0]
    assert args.image in image.get("RepoDigests", [])
    assert image["Os"] == "linux" and image["Architecture"] == "amd64"
    assert not image["Config"].get("Volumes") and not image["Config"].get("OnBuild")
    assert info.get("CgroupVersion") == "2"
    version = next(
        v.split("=", 1)[1] for v in image["Config"]["Env"] if v.startswith("PYTHON_VERSION=")
    )
    host = TargetProfiler().profile_host()
    target = TargetProfile(
        name="Phase 8A local Linux fixture target",
        hardware=host.hardware,
        runtimes=host.runtimes,
        deployment=host.deployment,
    )
    source = root / "tests/fixtures/managed_agent"
    agent = AgentAnalyzer().analyze(
        source,
        operational_requirements=OperationalRequirements(
            os=known("Linux", "fixture contract"),
            architecture=known("x86_64", "fixture contract"),
            python_specifier=known(">=3.12,<3.13", "fixture contract"),
            min_cpu_cores=known(1, "fixture budget"),
            min_ram_bytes=known(16 * 1024**2, "fixture budget"),
            gpu_required=known(False, "fixture source review"),
            cuda_required=known(False, "fixture source review"),
            execution_mode=known(ExecutionMode.PYTHON, "fixture entry point"),
        ),
        include_requirement_analysis=True,
    )
    report = CompatibilityEngine().assess(agent, target)
    output = args.output.absolute()
    output.mkdir(mode=0o700, exist_ok=False)
    cases = {}
    for mode in ("normal", "nonzero", "timeout", "oom", "forced", "policy"):
        request = ContainerHarnessRequest(
            image=BaseImage(
                reference=args.image,
                platforms=(ContainerPlatform.LINUX_AMD64,),
                python_version=known(version, "local image ENV metadata; runtime not executed"),
            ),
            argv=("/usr/local/bin/python3", "-I", "-B", "/opt/agent/app.py", mode),
            working_directory=known("/opt/agent", "reviewed fixture"),
            resource_limits=ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2),
            network_required=known(False, "reviewed fixture"),
            source_files=agent.source.file_hashes,
            source_complete=known(True, "complete fixture"),
            installation=DependencyInstallation(mode="NONE"),
            security=SecuritySettings(
                user_id=10001,
                group_id=10001,
                pids_limit=16,
                read_only_rootfs_compatible=known(True, "fixture stdout/stderr only"),
            ),
        )
        spec = HarnessSpecificationGenerator().generate(agent, target, host, report, request)
        package = ContainerHarnessBuilder().build(spec, agent, target, host, output_root=output)
        plan = BaselinePlan(
            input_sha256=hashlib.sha256(mode.encode()).hexdigest(),
            expected_stdout=None if mode == "policy" else "ok\n",
            timeout_seconds=2 if mode == "timeout" else 15,
            build_timeout_seconds=30,
            log_limit_bytes=4096,
        )
        run_id = uuid4()
        execution = ExecutionApproval(
            approval_id=uuid4(),
            approved_by="operator approval of exact Phase 8A review required",
            agent_source_sha256=agent.source.content_sha256,
            source_bundle_sha256=package.manifest.source_bundle_sha256,
            specification_sha256=package.manifest.specification_sha256,
            manifest_sha256=hashlib.sha256(
                (package.directory / "manifest.json").read_bytes()
            ).hexdigest(),
            mode="TRUSTED_LOCAL_TRIAL",
            reviewed_unknowns=spec.unknowns,
        )
        permit = ManagedExecutionApproval(
            execution=execution,
            run_id=run_id,
            plan_sha256=content_hash(plan.model_dump(mode="json")),
            implementation_sha256=implementation_hash(),
            docker_sha256=hashlib.sha256(Path(binary).read_bytes()).hexdigest(),
            base_image_id=image["Id"],
            expires_at=datetime.now(UTC) + timedelta(days=7),
            allow_shared_user_namespace=True,
        )
        name, tag = f"aah-{run_id}", f"adaptive-baseline:{run_id}"
        cases[mode] = dict(
            package=str(package.directory),
            plan=plan.model_dump(mode="json"),
            approval=permit.model_dump(mode="json"),
            output=str(output / f"execution-{mode}"),
            commands={
                "build": [
                    binary,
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
                "create": [
                    binary,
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
                    "134217728",
                    "--memory-swap",
                    "134217728",
                    "--log-driver",
                    "none",
                    "--no-healthcheck",
                    "--workdir",
                    "/opt/agent",
                    "--entrypoint",
                    "/usr/local/bin/python3",
                    "--read-only",
                    "<verified-built-image-id>",
                    "-I",
                    "-B",
                    "/opt/agent/app.py",
                    mode,
                ],
                "start": [binary, "--host", docker.endpoint, "start", "--attach", name],
                "wait": [binary, "--host", docker.endpoint, "wait", name],
                "forced_kill": [binary, "--host", docker.endpoint, "kill", "--signal", "KILL", name]
                if mode == "forced"
                else None,
                "stop_on_timeout_or_cleanup": [
                    binary,
                    "--host",
                    docker.endpoint,
                    "stop",
                    "--time",
                    "1",
                    name,
                ],
                "stop_failure_fallback": [binary, "--host", docker.endpoint, "kill", name],
                "remove": [binary, "--host", docker.endpoint, "rm", "--force", "--volumes", name],
                "remove_trial_image_tag": [binary, "--host", docker.endpoint, "image", "rm", tag],
            },
        )
    protected = [
        source / "app.py",
        Path(__file__).resolve(),
        root / "tests/integration/test_real_managed_runtime.py",
        root / "tests/conftest.py",
    ]
    for case in cases.values():
        protected.extend(p for p in Path(case["package"]).rglob("*") if p.is_file())
    review = dict(
        status="PENDING_EXPLICIT_EXECUTION_APPROVAL",
        execution_authorized=False,
        implementation_sha256=implementation_hash(),
        docker_binary=binary,
        agent=agent.model_dump(mode="json"),
        host=host.model_dump(mode="json"),
        target=target.model_dump(mode="json"),
        cases=cases,
        protected_files={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in protected},
        user_namespace="SHARED_WITH_HOST; accepted only for this limited local fixture trial",
        read_only_metadata="image inspect/info/version/context; container inspect/ps/image ls; no pulls",
        telemetry={
            "command": [
                binary,
                "--host",
                docker.endpoint,
                "stats",
                "--no-stream",
                "--format",
                "{{json .}}",
                "<case-container-name>",
            ],
            "local_engine_get": "/containers/<case-container-name>/stats?stream=false&one-shot=true",
            "max_response_bytes": 1048576,
            "timeout_seconds": 3,
        },
        budget={
            "resource_scope": "Agent containers only; Docker daemon COPY-only image assembly has no separate hard CPU/RAM quota",
            "containers": 6,
            "local_copy_only_image_builds": 6,
            "concurrent": 1,
            "cpu_cores": 1,
            "ram_bytes": 134217728,
            "pids": 16,
            "run_timeout_seconds_max": 15,
            "build_timeout_seconds": 30,
            "log_bytes_per_stream": 4096,
            "retries": 0,
        },
        build_cwd_policy="New private /tmp/harness-baseline-*/package verified copy of each approved package; generated path is not an extra input",
        image_id_policy="Built ID is resolved once from the exact case tag after local build; never substituted from remote",
        writes="Only new execution-* result directories, private temporary package copies and disposable Docker objects; Agent root read-only, stdout/stderr only",
        exclusions=[
            "SOC",
            "model inference",
            "package installation",
            "downloads",
            "external network",
            "operational deployment",
        ],
    )
    review_path = output / "execution-review.json"
    review_path.write_text(json.dumps(review, indent=2) + "\n")
    print(review_path)
    print(hashlib.sha256(review_path.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
