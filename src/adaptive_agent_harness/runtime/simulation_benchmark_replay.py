"""One approved replay over the existing Docker ownership/policy/resource adapters."""

import copy
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.porting.px4_runtime_image import verify_local_runtime_image
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit,
    append_attempt_audit_batch,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.runtime.px4_simulation import PX4SimulationDockerCLI
from adaptive_agent_harness.runtime.simulation_resources import simulation_admission
from adaptive_agent_harness.storage.baseline import publish_private_json


def replay_arguments(
    name: str,
    image: str,
    spec: ContainerHarnessSpecification,
    environment: dict,
    *,
    fixture_root: Path,
    support_root: Path,
    input_root: Path,
    session_id: str,
) -> list[str]:
    renderer = DockerCLI()
    renderer.additional_labels = {"org.adaptive-harness.simulation-session": session_id}
    args = renderer.create_arguments(name, image, spec, environment)
    position = args.index(image)
    args[position:position] = [
        "--pull",
        "never",
        "--init",
        "--ipc",
        "private",
        "--cgroupns",
        "private",
        "--mount",
        f"type=bind,src={fixture_root},dst=/opt/agent,readonly",
        "--mount",
        f"type=bind,src={support_root},dst=/opt/harness,readonly",
        "--mount",
        f"type=bind,src={input_root},dst=/opt/benchmark,readonly",
    ]
    return args


class SimulationReplayDockerCLI(PX4SimulationDockerCLI):
    def __init__(self, review: dict, attempt: dict, input_sha256: str):
        if review["replay_attempts"][attempt["order"]] != attempt:
            raise ValueError("BENCHMARK_UNREVIEWED_ATTEMPT")
        self.review, self.attempt, self.input_sha256 = review, attempt, input_sha256
        source = PX4SimulationSession.model_validate_json(
            Path(review["capture"]["scope_path"]).read_bytes()
        )
        if (
            content_hash(source.model_dump(mode="json")) != review["capture"]["scope_sha256"]
            or source.profile.local_runtime.image_id != review["plan"]["image_id"]
        ):
            raise ValueError("BENCHMARK_CAPTURE_SCOPE_CHANGED")
        spec = ContainerHarnessSpecification.model_validate(
            review["baseline_harness"] if attempt["arm"] == "A" else review["adapted_harness"]
        )
        security = spec.security
        expected_ram = (
            review["plan"]["baseline_ram_bytes"]
            if attempt["arm"] == "A"
            else review["plan"]["adapted_ram_bytes"]
        )
        if (
            spec.compatibility.verdict.value != "FIT"
            or spec.resource_limits.cpu_cores != 2
            or spec.resource_limits.ram_bytes != expected_ram
            or spec.image.reference != source.profile.image_reference
            or spec.network.effective_network_mode != "none"
            or security.privileged
            or security.user_id != 65532
            or security.group_id != 65532
            or security.pids_limit != 128
            or not security.no_new_privileges
            or security.cap_drop != ("ALL",)
            or security.read_only_rootfs_compatible.value is not True
            or spec.argv != ("/usr/bin/python3", "-B", "-u", "/opt/harness/telemetry_reader.py")
        ):
            raise ValueError("BENCHMARK_FIXED_RUNTIME_POLICY_REQUIRED")
        scope = SimpleNamespace(
            session_id=UUID(review["plan"]["plan_id"]),
            run_id=UUID(attempt["run_id"]),
            project_root=review["project_root"],
            execution_root=attempt["output"],
            support_root=str(Path(review["output_root"]) / f"replay-{attempt['arm']}"),
            profile=source.profile,
            specification=spec,
            px4_tmpfs=False,
        )
        super().__init__(scope)
        self.name = "aah-r1-" + attempt["run_id"]
        self.resource_policy = source.resource_policy

    def verify_inputs(self):
        if {p.name for p in Path(self.scope.support_root).iterdir()} != {
            "telemetry_reader.py",
            "original_agent.py",
            "benchmark-config.recipe.json",
            "benchmark-config.json",
            "harness.json",
        }:
            raise ValueError("BENCHMARK_SUPPORT_SET_CHANGED")
        if {p.name for p in (Path(self.review["output_root"]) / "input").iterdir()} != {
            "input.json"
        }:
            raise ValueError("BENCHMARK_INPUT_SET_CHANGED")
        for name, digest in self.scope.specification.support_files.items():
            raw, _ = read_regular(Path(self.scope.support_root), name, 65536, reject_hardlinks=True)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("BENCHMARK_SUPPORT_CHANGED")
        raw, _ = read_regular(
            Path(self.review["output_root"]) / "input",
            "input.json",
            2 * 1024**2,
            reject_hardlinks=True,
        )
        if hashlib.sha256(raw).hexdigest() != self.input_sha256:
            raise ValueError("BENCHMARK_FIXED_INPUT_CHANGED")
        config_raw, _ = read_regular(
            Path(self.scope.support_root), "benchmark-config.json", 65536, reject_hardlinks=True
        )
        config = json.loads(config_raw)
        harness_raw, _ = read_regular(
            Path(self.scope.support_root), "harness.json", 4 * 1024**2, reject_hardlinks=True
        )
        if content_hash(json.loads(harness_raw)) != content_hash(
            self.scope.specification.model_dump(mode="json")
        ):
            raise ValueError("BENCHMARK_HARNESS_FILE_CHANGED")
        recipe_raw, _ = read_regular(
            Path(self.scope.support_root),
            "benchmark-config.recipe.json",
            65536,
            reject_hardlinks=True,
        )
        if (
            json.loads(recipe_raw)
            != self.review["deferred_input_binding"]["config_recipes"][self.attempt["arm"]]
        ):
            raise ValueError("BENCHMARK_RECIPE_CHANGED")
        expected = {
            **self.review["deferred_input_binding"]["config_recipes"][self.attempt["arm"]],
            "input_sha256": self.input_sha256,
        }
        if config != expected:
            raise ValueError("BENCHMARK_CONFIG_CHANGED")

    def create_arguments(self, name, image, spec, environment):
        self.verify_inputs()
        if (
            name != self.name
            or image != self.scope.profile.local_runtime.image_id
            or spec != self.scope.specification
            or environment != self.review["replay_environment"]
        ):
            raise ValueError("BENCHMARK_EXACT_COMMAND_CHANGED")
        expected = replay_arguments(
            name,
            image,
            spec,
            environment,
            fixture_root=Path(self.review["fixture_source_root"]),
            support_root=Path(self.scope.support_root),
            input_root=Path(self.review["output_root"]) / "input",
            session_id=str(self.scope.session_id),
        )
        if expected != self.attempt["exact_create_argv"]:
            raise ValueError("BENCHMARK_CREATE_ARGUMENTS_CHANGED")
        return expected

    def verify_policy(self, name, spec):
        data = self.owned()
        extra = {
            "/opt/agent": self.review["fixture_source_root"],
            "/opt/benchmark": str(Path(self.review["output_root"]) / "input"),
        }
        # Only these exact read-only mounts may be removed from the generic view.
        for target, source in extra.items():
            rows = [m for m in data["Mounts"] if m.get("Destination") == target]
            if (
                len(rows) != 1
                or rows[0].get("Source") != source
                or rows[0].get("Type") != "bind"
                or rows[0].get("RW") is not False
            ):
                raise ValueError("BENCHMARK_INPUT_MOUNT_CHANGED")
        view = copy.deepcopy(data)
        view["Mounts"] = [m for m in view["Mounts"] if m.get("Destination") not in extra]
        self.verify_policy_snapshot(name, spec, view)


def run_replay(review: dict, attempt: dict, input_sha256: str, grants: dict) -> dict:
    from adaptive_agent_harness.runtime.managed import implementation_hash

    digest = hashlib.sha256(Path(review["review_path"]).read_bytes()).hexdigest()
    if review["implementation_sha256"] != implementation_hash() or any(
        a.review_sha256 != digest for a in grants.values()
    ):
        raise ValueError("BENCHMARK_REVIEW_OR_IMPLEMENTATION_CHANGED")
    subject = {**attempt, "input_sha256": input_sha256}
    for key, action, value in (
        ("session_approval", IntegrationAction.SESSION_OPEN, subject),
        ("execute_approval", IntegrationAction.EXECUTE, subject),
        (
            "cleanup_approval",
            IntegrationAction.TERMINATE,
            {"run_id": attempt["run_id"], "output": attempt["output"]},
        ),
    ):
        grants[key].require(action, content_hash(value))
    root = Path(attempt["output"])
    root.mkdir(mode=0o700)
    runtime = SimulationReplayDockerCLI(review, attempt, input_sha256)
    sampler = LinuxBuildHostSampler((Path(review["project_root"]),), observe_oom=True)
    observer = BuildObservation(
        sampler.sample,
        runtime.resource_policy,
        lambda event: append_attempt_audit(root / "resource-audit.sqlite3", event),
        batch_sink=lambda rows: append_attempt_audit_batch(root / "resource-audit.sqlite3", rows),
    )
    receipt = {
        "run_id": attempt["run_id"],
        "first_failure": None,
        "cleanup_failure": None,
        "measurement": None,
        "samples": [],
    }
    created = False
    started = time.monotonic()
    runtime.operation_deadline = started + 30
    observer.start()
    try:
        if not observer.ready.wait(runtime.resource_policy.maximum_sample_gap_seconds):
            raise RuntimeError("BENCHMARK_OBSERVER_NOT_READY")
        observer.check()
        admission = simulation_admission(
            observer.latest,
            runtime.resource_policy,
            held_ram_bytes=0,
            affinity=__import__("os").sched_getaffinity(0),
        )
        if admission["status"] != "READY_FOR_APPROVAL":
            raise RuntimeError(admission["reason"])
        image = json.loads(
            runtime.command(
                ["image", "inspect", runtime.scope.profile.local_runtime.image_id], cwd=Path("/")
            ).stdout
        )[0]
        verify_local_runtime_image(image, runtime.scope.profile.local_runtime)
        if runtime.command(
            ["ps", "-aq", "--filter", "name=^/" + runtime.name + "$"], cwd=Path("/")
        ).stdout.strip():
            raise ValueError("BENCHMARK_NAME_COLLISION")
        runtime.verify_inputs()
        created = True
        runtime.create(
            runtime.name,
            runtime.scope.profile.local_runtime.image_id,
            runtime.scope.specification,
            review["replay_environment"],
        )
        runtime.verify_policy(runtime.name, runtime.scope.specification)
        runtime.start(runtime.name, 30, 65536)
        while time.monotonic() < runtime.operation_deadline:
            observer.check()
            state = runtime.owned()
            if not state["State"]["Running"]:
                break
            runtime.verify_policy(runtime.name, runtime.scope.specification)
            runtime.verify_inputs()
            cpu, ram = runtime.stats(runtime.name)
            receipt["samples"].append({"cpu_percent": cpu, "container_ram_bytes": ram})
            time.sleep(0.1)
        else:
            raise TimeoutError("BENCHMARK_REPLAY_TIMEOUT")
        log = runtime.logs(runtime.name, 65536)
        (root / "stdout.json").write_bytes(log.stdout)
        (root / "stderr.log").write_bytes(log.stderr)
        if (
            log.truncated
            or state["State"]["ExitCode"] != 0
            or state["State"].get("OOMKilled") is not False
        ):
            raise ValueError("BENCHMARK_REPLAY_PROCESS_FAILED")
        receipt["container_state"] = state
        receipt["measurement"] = json.loads(log.stdout)
        m = receipt["measurement"]
        kernel = m["kernel_limits"]
        cpu = kernel["cpu.max"].split()
        if (
            len(cpu) != 2
            or cpu[0] == "max"
            or int(cpu[0]) / int(cpu[1]) != 2
            or int(kernel["memory.max"]) != runtime.scope.specification.resource_limits.ram_bytes
            or kernel["memory.swap.max"] != "0"
            or kernel["pids.max"] != "128"
        ):
            raise ValueError("BENCHMARK_KERNEL_POLICY_UNVERIFIED")
        if m["exit_code"] != 0 or m["timeout"] or m["invalid_outputs"] or not m["cleanup_verified"]:
            raise ValueError("BENCHMARK_AGENT_PROCESS_FAILED")
    except Exception as error:
        receipt["first_failure"] = {"type": type(error).__name__, "reason": str(error)}
    finally:
        runtime.cleanup_deadline = time.monotonic() + 5
        if created:
            try:
                found = runtime.command(
                    ["ps", "-aq", "--filter", "name=^/" + runtime.name + "$"], cwd=Path("/")
                ).stdout.strip()
                if found and runtime.owned()["State"]["Running"]:
                    runtime.stop(runtime.name)
                runtime.remove(runtime.name)
            except Exception as error:
                receipt["cleanup_failure"] = {"type": type(error).__name__, "reason": str(error)}
        receipt["host_observation"] = observer.finish(time.monotonic() + 5)
    receipt.update(
        started_monotonic=started,
        finished_monotonic=time.monotonic(),
        input_sha256=input_sha256,
        plan_sha256=content_hash(review["plan"]),
    )
    receipt["status"] = (
        "MEASURED"
        if not receipt["first_failure"]
        and not receipt["cleanup_failure"]
        and receipt["host_observation"]["verified"]
        else "BLOCKED"
    )
    receipt["policy_verified"] = receipt["status"] == "MEASURED"
    receipt["evidence"] = "MEASURED" if receipt["status"] == "MEASURED" else "UNVERIFIED"
    try:
        runtime.verify_inputs()
    except Exception as error:
        receipt["first_failure"] = receipt["first_failure"] or {
            "type": type(error).__name__,
            "reason": str(error),
        }
        receipt["status"] = "BLOCKED"
    publish_private_json(root / "receipt.json", receipt)
    return receipt
