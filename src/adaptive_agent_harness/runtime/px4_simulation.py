"""Execute an approved existing image with a bounded read-only session overlay."""

import copy
import hashlib
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.px4 import TelemetryResult, TelemetryRuntimeEvidence
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.px4 import ApprovedPX4TelemetryAdapter, px4_environment
from adaptive_agent_harness.porting.px4_runtime_image import verify_local_runtime_image
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit,
    append_attempt_audit_batch,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.docker import DockerCLI, RuntimeFailure
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.simulation_resources import (
    simulation_admission,
    workload_snapshot,
)

MOUNT_PROBE_SOURCE = """import json,os,stat
from pathlib import Path
s=os.stat('/work',follow_symlinks=False)
print(json.dumps({'mounts':[line for line in Path('/proc/self/mountinfo').read_text().splitlines() if line.split()[4]=='/work'],
'uid':s.st_uid,'gid':s.st_gid,'mode':stat.S_IMODE(s.st_mode),
'mount_namespace':os.readlink('/proc/self/ns/mnt'),'effective_uid':os.geteuid()}))
"""

PX4_TMPFS_OPTIONS = "rw,noexec,nosuid,nodev,size=1048576,mode=0700,uid=65532,gid=65532"
TMP_MOUNT_PROBE_SOURCE = MOUNT_PROBE_SOURCE.replace(
    "'mounts':",
    "'tmp_mounts':[line for line in Path('/proc/self/mountinfo').read_text().splitlines() if line.split()[4]=='/tmp'],'mounts':",
)


def validate_px4_tmp_mount(rows):
    """A separate 1MiB private scratch mount for PX4's hard-coded lock/socket."""
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("PX4_TMP_KERNEL_PROOF_INVALID")
    fields = rows[0].split()
    try:
        sep = fields.index("-")
        options = set(fields[5].split(","))
        settings = set(fields[sep + 3].split(","))
        valid = (
            fields[4] == "/tmp"
            and fields[sep + 1] == "tmpfs"
            and {"rw", "noexec", "nosuid", "nodev"} <= options
            and {"uid=65532", "gid=65532", "mode=700"} <= settings
            and bool({"size=1024k", "size=1048576", "size=1m"} & settings)
        )
    except (ValueError, IndexError):
        valid = False
    if not valid:
        raise ValueError("PX4_TMP_KERNEL_PROOF_INVALID")


def simulation_mount_probe_arguments(name, *, px4_tmpfs=False):
    """One fixed, read-only kernel probe; no shell or user-supplied code."""
    return [
        "exec",
        "--user",
        "65532:65532",
        name,
        "/usr/bin/python3",
        "-I",
        "-B",
        "-c",
        TMP_MOUNT_PROBE_SOURCE if px4_tmpfs else MOUNT_PROBE_SOURCE,
    ]


def validate_simulation_work_mount(proof, spec):
    """Require kernel evidence, not only HostConfig.Tmpfs or synthetic inspect fields."""
    if (
        set(proof) != {"mounts", "uid", "gid", "mode", "mount_namespace", "effective_uid"}
        or proof["uid"] != spec.security.user_id
        or proof["gid"] != spec.security.group_id
        or proof["effective_uid"] != spec.security.user_id
        or proof["mode"] != 0o700
        or not isinstance(proof["mount_namespace"], str)
        or re.fullmatch(r"mnt:\[\d+\]", proof["mount_namespace"]) is None
        or not isinstance(proof["mounts"], list)
        or len(proof["mounts"]) != 1
    ):
        raise ValueError("SIMULATION_WORK_MOUNT_PROOF_INVALID")
    fields = proof["mounts"][0].split()
    try:
        separator = fields.index("-")
        options = set(fields[5].split(","))
        super_options = dict(
            item.split("=", 1) for item in fields[separator + 3].split(",") if "=" in item
        )
        size = re.fullmatch(r"(\d+)([kmg]?)", super_options["size"])
        valid = (
            fields[4] == "/work"
            and fields[separator + 1] == "tmpfs"
            and {"rw", "nosuid", "nodev", "noexec"} <= options
            and "ro" not in options
            and size is not None
            and int(size[1]) * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[size[2]]
            == spec.placement.scratch_bytes
        )
    except (IndexError, KeyError, ValueError, AttributeError, TypeError):
        valid = False
    if not valid:
        raise ValueError("SIMULATION_WORK_TMPFS_NOT_ENFORCED")
    return {"Type": "tmpfs", "Destination": "/work", "RW": True}


def simulation_requests(scope):
    binding = dict(
        kind="PX4_TELEMETRY",
        flight_control=False,
        run_id=str(scope.run_id),
        output=scope.execution_root,
        session_scope_sha256=content_hash(scope.model_dump(mode="json")),
    )
    return (
        {
            **binding,
            "profile_sha256": content_hash(scope.profile.model_dump(mode="json")),
            "source_sha256": scope.specification.agent_source_sha256,
            "image_reference": scope.profile.image_reference,
            "implementation_sha256": scope.implementation_sha256,
        },
        binding,
    )


def verify_support(scope):
    if scope.support_access_sha256 is not None:
        from adaptive_agent_harness.porting.support_access import verify_scope_support_access

        verify_scope_support_access(scope)
    root = Path(scope.support_root)
    no_symlink_ancestors(root)
    if not root.is_absolute() or not root.is_relative_to(Path(scope.project_root) / "artifacts"):
        raise ValueError("SIMULATION_SUPPORT_PATH_INVALID")
    if set(p.name for p in root.iterdir()) != set(scope.support_sha256):
        raise ValueError("SIMULATION_SUPPORT_SET_CHANGED")
    for name, digest in scope.support_sha256.items():
        raw, _ = read_regular(root, name, 65536, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("SIMULATION_SUPPORT_CHANGED")
    if json.loads((root / "px4-profile.json").read_bytes()) != scope.profile.model_dump(
        mode="json"
    ):
        raise ValueError("SIMULATION_PROFILE_CHANGED")
    if scope.resource_policy is not None and json.loads(
        (root / "simulation-resource-policy.json").read_bytes()
    ) != scope.resource_policy.model_dump(mode="json"):
        raise ValueError("SIMULATION_RESOURCE_POLICY_CHANGED")
    if scope.camera_runtime is not None:
        from adaptive_agent_harness.porting.camera_runtime import verify_camera_resources

        if json.loads(
            (root / "camera-runtime.json").read_bytes()
        ) != scope.camera_runtime.model_dump(mode="json"):
            raise ValueError("CAMERA_RUNTIME_BINDING_CHANGED")
        camera = scope.camera_runtime
        manifest = Path(camera.runtime_manifest_path)
        raw, _ = read_regular(manifest.parent, manifest.name, 16 * 1024**2, reject_hardlinks=True)
        if (
            hashlib.sha256(raw).hexdigest() != camera.runtime_manifest_sha256
            or camera.runtime_manifest_sha256 != scope.profile.local_runtime.bundle_manifest_sha256
        ):
            raise ValueError("CAMERA_IMAGE_MANIFEST_CHANGED")
        records = json.loads(raw)["records"]
        for path, digest in camera.files_sha256.items():
            if (
                records.get("runtime/" + path, {}).get("kind") != "regular"
                or records["runtime/" + path].get("sha256") != digest
            ):
                raise ValueError("CAMERA_RESOURCE_NOT_IN_ACCEPTED_IMAGE")
        verify_camera_resources(
            Path(scope.camera_runtime.resource_root), scope.camera_runtime.files_sha256
        )


def simulation_environment(scope):
    environment = px4_environment(scope.profile)
    if getattr(scope, "camera_runtime", None) is not None:
        environment["PX4_SIM_MODEL"] = "gz_" + scope.camera_runtime.model
    return environment


class PX4SimulationDockerCLI(DockerCLI):
    """No build, pull, tag or image-removal path. Existing Docker policy is reused."""

    def __init__(self, scope):
        super().__init__()
        self.scope = scope
        self.name = "aah-sim-" + str(scope.run_id)
        self.environment = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "DOCKER_CONFIG": str(Path(scope.execution_root) / "docker-config"),
        }
        self.additional_labels = {"org.adaptive-harness.simulation-session": str(scope.session_id)}

    def build(self, *args, **kwargs):
        raise ValueError("SIMULATION_IMAGE_BUILD_FORBIDDEN")

    def remove_image(self, *args, **kwargs):
        raise ValueError("SIMULATION_IMAGE_REMOVAL_FORBIDDEN")

    def command(self, args, **kwargs):
        deadline = getattr(self, "cleanup_deadline", None)
        if deadline is None:
            deadline = getattr(self, "operation_deadline", None)
            if deadline is not None and args[:2] == ["start", "--attach"]:
                deadline += 5
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("SIMULATION_CLEANUP_DEADLINE")
            kwargs["timeout"] = min(kwargs.get("timeout", 10), remaining)
        if not args or args[0] not in {
            "info",
            "image",
            "create",
            "inspect",
            "start",
            "wait",
            "stats",
            "stop",
            "kill",
            "ps",
            "rm",
            "exec",
        }:
            raise ValueError("SIMULATION_COMMAND_FORBIDDEN")
        if args[0] == "exec" and args != simulation_mount_probe_arguments(
            self.name, px4_tmpfs=self.scope.px4_tmpfs
        ):
            raise ValueError("SIMULATION_READONLY_PROBE_ONLY")
        if args[0] == "exec":
            self.owned()
            if getattr(self, "mount_probe_used", False):
                raise ValueError("SIMULATION_MOUNT_PROBE_ALREADY_USED")
            self.mount_probe_used = True
        if args[0] == "image" and args != [
            "image",
            "inspect",
            self.scope.profile.local_runtime.image_id,
        ]:
            raise ValueError("SIMULATION_IMAGE_MUTATION_FORBIDDEN")
        if (
            args[0] in {"inspect", "start", "wait", "stats", "stop", "kill", "rm"}
            and args[-1] != self.name
        ):
            raise ValueError("SIMULATION_FOREIGN_RESOURCE_FORBIDDEN")
        return super().command(args, **kwargs)

    def create_arguments(self, name, image, spec, environment):
        if (
            name != self.name
            or image != self.scope.profile.local_runtime.image_id
            or spec != self.scope.specification
        ):
            raise ValueError("SIMULATION_CREATE_BINDING_CHANGED")
        if environment != simulation_environment(self.scope):
            raise ValueError("SIMULATION_ENVIRONMENT_CHANGED")
        verify_support(self.scope)
        args = super().create_arguments(name, image, spec, environment)
        if self.scope.px4_tmpfs:
            args[args.index(image) : args.index(image)] = ["--tmpfs", "/tmp:" + PX4_TMPFS_OPTIONS]
        position = args.index(image)
        return [
            *args[:position],
            "--pull",
            "never",
            "--init",
            "--ipc",
            "private",
            "--cgroupns",
            "private",
            "--mount",
            f"type=bind,src={self.scope.support_root},dst=/opt/harness,readonly",
            *args[position:],
        ]

    def owned(self):
        data = self.inspect(self.name)
        labels = data.get("Config", {}).get("Labels", {})
        if labels.get("org.adaptive-harness.run") != self.name or labels.get(
            "org.adaptive-harness.simulation-session"
        ) != str(self.scope.session_id):
            raise RuntimeFailure("SIMULATION_OWNERSHIP_UNKNOWN", "Refuse foreign container")
        if data.get("Image") != self.scope.profile.local_runtime.image_id:
            raise RuntimeFailure("SIMULATION_IMAGE_CHANGED", "Refuse unexpected image")
        if getattr(self, "container_id", None) is not None and data.get("Id") != self.container_id:
            raise RuntimeFailure("SIMULATION_CONTAINER_ID_CHANGED", "Refuse replaced container")
        return data

    def create(self, *args, **kwargs):
        self.container_id = super().create(*args, **kwargs)
        return self.container_id

    def verify_policy(self, name, spec):
        data = self.owned()
        self.verify_policy_snapshot(name, spec, data)

    def verify_policy_snapshot(self, name, spec, data):
        """Verify a snapshot after a specialized adapter validates any extra bind."""
        binds = [m for m in data.get("Mounts", []) if m.get("Type") == "bind"]
        if (
            len(binds) != 1
            or binds[0].get("Source") != self.scope.support_root
            or binds[0].get("Destination") != "/opt/harness"
            or binds[0].get("RW") is not False
            or data["HostConfig"].get("Binds")
            or data["HostConfig"].get("IpcMode") != "private"
            or data["HostConfig"].get("CgroupnsMode") != "private"
            or data["HostConfig"].get("Init") is not True
            or data["HostConfig"].get("PidMode") not in ("", None)
        ):
            raise RuntimeFailure(
                "SIMULATION_MOUNT_OR_NAMESPACE_CHANGED", "Unsafe namespace or support mount"
            )
        # Validate the one explicit bind above, then use the unchanged generic
        # Docker verifier for every other policy, including the sole /work tmpfs.
        view = copy.deepcopy(data)
        view["Mounts"] = [m for m in view["Mounts"] if m.get("Type") != "bind"]
        if self.scope.px4_tmpfs:
            options = view["HostConfig"]["Tmpfs"].pop("/tmp", None)
            if options != PX4_TMPFS_OPTIONS:
                raise ValueError("PX4_TMPFS_OPTIONS_CHANGED")
            view["Mounts"] = [m for m in view["Mounts"] if m.get("Destination") != "/tmp"]
        if not view["Mounts"] and data.get("State", {}).get("Running") is True:
            # Engine can omit HostConfig.Tmpfs from Mounts. Evidence-derived
            # normalization is allowed only after a real, fixed kernel probe.
            identity = (data["Id"], data["State"]["Pid"], data["State"]["StartedAt"])
            cached = getattr(self, "work_mount_attestation", None)
            if cached is None:
                observed = self.command(
                    simulation_mount_probe_arguments(name, px4_tmpfs=self.scope.px4_tmpfs),
                    cwd=Path("/"),
                    timeout=2,
                    limit=65536,
                )
                if observed.truncated:
                    raise ValueError("SIMULATION_MOUNT_PROBE_TRUNCATED")
                proof = json.loads(observed.stdout)
                if self.scope.px4_tmpfs:
                    tmp_rows = proof.pop("tmp_mounts", None)
                    validate_px4_tmp_mount(tmp_rows)
                    self.tmp_mount_attestation = tmp_rows
                mount = validate_simulation_work_mount(proof, spec)
                after = self.owned()
                if (
                    after["Id"],
                    after["State"]["Pid"],
                    after["State"]["StartedAt"],
                ) != identity or not after["State"]["Running"]:
                    raise ValueError("SIMULATION_MOUNT_PROBE_IDENTITY_CHANGED")
                cached = {
                    "identity": identity,
                    "proof": proof,
                    "stdout_sha256": hashlib.sha256(observed.stdout).hexdigest(),
                    "kernel_mount": mount,
                }
                self.work_mount_attestation = cached
            elif cached["identity"] != identity:
                raise ValueError("SIMULATION_MOUNT_PROBE_IDENTITY_CHANGED")
            # Cached proof belongs only to this immutable container/init identity;
            # CAP_DROP ALL/nonroot/private namespaces continue to forbid remounts.
            view["Mounts"] = [validate_simulation_work_mount(cached["proof"], spec)]
        DockerCLI.verify_policy(SimpleNamespace(inspect=lambda _: view), name, spec)

    def stop(self, name):
        self.owned()
        return super().stop(name)

    def remove(self, name):
        if name != self.name:
            raise ValueError("SIMULATION_FOREIGN_RESOURCE_FORBIDDEN")
        found = self.command(
            ["ps", "-aq", "--filter", "name=^/" + name + "$"], cwd=Path("/")
        ).stdout.strip()
        if found:
            self.owned()
            self.command(["rm", "--force", name], cwd=Path("/"))
        if self.command(
            ["ps", "-aq", "--filter", "name=^/" + name + "$"], cwd=Path("/")
        ).stdout.strip():
            raise RuntimeFailure("SIMULATION_CLEANUP_FAILED", "Owned container remains")
        if name in self._captures:
            self.finish_logs(name, 1048576, getattr(self, "cleanup_deadline", time.monotonic() + 5))


def run_simulation(
    scope, *, session_approval, execute_approval, cleanup_approval, store, runtime=None
):
    """One durable attempt. All grants must preexist; a failed attempt cannot resume."""
    scope.require_current(datetime.now(UTC))
    session_deadline = time.monotonic() + scope.total_seconds
    request, cleanup_request = simulation_requests(scope)
    for approval, action, subject in (
        (session_approval, IntegrationAction.SESSION_OPEN, scope.model_dump(mode="json")),
        (execute_approval, IntegrationAction.EXECUTE, request),
        (cleanup_approval, IntegrationAction.TERMINATE, cleanup_request),
    ):
        approval.require(action, content_hash(subject))
        if not approval.review_sha256 or approval.review_sha256 != session_approval.review_sha256:
            raise ValueError("SIMULATION_EXACT_REVIEW_REQUIRED")
    state = store.load()
    if (
        state.stage != "PREPARED"
        or state.session_id != scope.session_id
        or state.profile != scope.profile
        or state.source_sha256 != scope.specification.agent_source_sha256
    ):
        raise ValueError("SIMULATION_SESSION_ALREADY_USED_OR_CHANGED")
    if scope.implementation_sha256 != implementation_hash():
        raise ValueError("SIMULATION_IMPLEMENTATION_CHANGED")
    verify_support(scope)
    accepted = Path(scope.acceptance_receipt_path)
    raw, _ = read_regular(accepted.parent, accepted.name, 1048576, reject_hardlinks=True)
    record = json.loads(raw)
    if (
        hashlib.sha256(raw).hexdigest() != scope.acceptance_receipt_sha256
        or record.get("status") != "RUNTIME_OCI_IMAGE_VERIFIED"
        or record.get("image_id") != scope.profile.local_runtime.image_id
        or record.get("source_manifest_sha256")
        != scope.profile.local_runtime.bundle_manifest_sha256
    ):
        raise ValueError("SIMULATION_IMAGE_ACCEPTANCE_CHANGED")
    root = Path(scope.execution_root)
    no_symlink_ancestors(root)
    if (
        not root.is_absolute()
        or not root.is_relative_to(Path(scope.project_root) / "artifacts")
        or root.exists()
    ):
        raise ValueError("SIMULATION_FRESH_OUTPUT_REQUIRED")
    if not set(scope.profile.cpu_affinity).issubset(os.sched_getaffinity(0)):
        raise ValueError("SIMULATION_AFFINITY_UNAVAILABLE")
    available = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    if int(available["MemAvailable"].split()[0]) * 1024 < scope.minimum_available_bytes:
        raise ValueError(
            "SIMULATION_MEMAVAILABLE_BELOW_4GIB"
            if scope.resource_policy is None
            else "SIMULATION_MEMAVAILABLE_BELOW_2GIB"
        )
    runtime = runtime or PX4SimulationDockerCLI(scope)
    if not isinstance(runtime, PX4SimulationDockerCLI) or runtime.scope != scope:
        raise ValueError("SIMULATION_APPROVED_ADAPTER_REQUIRED")
    runtime.operation_deadline = session_deadline
    image = json.loads(
        runtime.command(
            ["image", "inspect", scope.profile.local_runtime.image_id], cwd=Path("/")
        ).stdout
    )[0]
    verify_local_runtime_image(image, scope.profile.local_runtime)
    name = "aah-sim-" + str(scope.run_id)
    if runtime.command(
        ["ps", "-aq", "--filter", "name=^/" + name + "$"], cwd=Path("/")
    ).stdout.strip():
        raise ValueError("SIMULATION_CONTAINER_NAME_COLLISION")
    root.mkdir(mode=0o700)
    (root / "execution-marker.json").write_text(
        json.dumps(
            {
                "session_id": str(scope.session_id),
                "run_id": str(scope.run_id),
                "scope_sha256": content_hash(scope.model_dump(mode="json")),
            }
        )
    )
    events = (
        *state.reports.audit,
        SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind="REQUEST",
            subject_sha256=content_hash(request),
            approval_reference=execute_approval.approval_id,
        ),
    )
    try:
        store.save(
            state.model_copy(update={"stage": "RUNNING", "reports": SessionAudit(audit=events)}),
            operation="BEFORE_START",
        )
    except Exception as error:
        with (root / "receipt.json").open("x") as f:
            json.dump(
                {
                    "status": "BLOCKED",
                    "dispatched": False,
                    "first_failure": {"type": type(error).__name__, "reason": str(error)},
                },
                f,
            )
        raise
    first, cleanup_error, envelope, final = None, None, None, None
    created = False
    start = time.monotonic()
    samples = []
    receipt = {"status": "BLOCKED", "scope_sha256": content_hash(scope.model_dump(mode="json"))}
    observer = None
    try:
        if scope.resource_policy is not None:
            receipt["shared_workloads"] = workload_snapshot(Path(scope.project_root))
            if receipt["shared_workloads"]["docker_error"]:
                raise RuntimeError("SIMULATION_DOCKER_RESOURCE_INVENTORY_FAILED")
            receipt["reservation_scope"] = {
                "pending_ram_bytes": 0,
                "source": "fresh single-use session; no queued work in this session",
                "external_manager_reservations": "UNKNOWN",
                "host_wide_exclusive_reservation": False,
            }
            sampler = LinuxBuildHostSampler((Path(scope.project_root),), observe_oom=True)
            observer = BuildObservation(
                sampler.sample,
                scope.resource_policy,
                lambda row: append_attempt_audit(root / "resource-audit.sqlite3", row),
                batch_sink=lambda rows: append_attempt_audit_batch(
                    root / "resource-audit.sqlite3", rows
                ),
            )
            observer.start()
            if not observer.ready.wait(scope.resource_policy.maximum_sample_gap_seconds):
                raise RuntimeError("SIMULATION_RESOURCE_OBSERVER_NOT_READY")
            observer.check()
            admission = simulation_admission(
                observer.latest,
                scope.resource_policy,
                held_ram_bytes=0,
                affinity=os.sched_getaffinity(0),
            )
            receipt["admission"] = admission
            if admission["status"] != "READY_FOR_APPROVAL":
                raise RuntimeError(admission["reason"])
        created = True  # Ambiguous create failure still requires owned cleanup.
        runtime.create(
            name,
            scope.profile.local_runtime.image_id,
            scope.specification,
            simulation_environment(scope),
        )
        runtime.verify_policy(name, scope.specification)
        runtime.operation_deadline = min(
            session_deadline - scope.profile.cleanup_seconds, start + scope.profile.timeout_seconds
        )
        if observer:
            observer.check()
        runtime.start(name, scope.profile.timeout_seconds, 1048576)
        deadline = runtime.operation_deadline
        while time.monotonic() < deadline:
            if observer:
                observer.check()
            final = runtime.inspect(name)
            if not final["State"]["Running"]:
                break
            runtime.verify_policy(name, scope.specification)
            verify_support(scope)
            cpu, memory = runtime.stats(name)
            samples.append(
                dict(
                    elapsed_seconds=time.monotonic() - start,
                    cpu_percent=cpu,
                    memory_usage_bytes=memory,
                )
            )
            time.sleep(0.25)
        else:
            raise TimeoutError("SIMULATION_TIMEOUT")
        output = runtime.logs(name, 1048576)
        if observer:
            observer.check()
        (root / "stdout.json").write_bytes(output.stdout)
        (root / "stderr.log").write_bytes(output.stderr)
        if output.truncated:
            raise ValueError("SIMULATION_OUTPUT_TRUNCATED")
        envelope = json.loads(output.stdout)
        if (
            envelope["first_failure"]
            or len(envelope["cleanup"]) != 4
            or {r["component"] for r in envelope["cleanup"]} != {"gazebo", "px4", "dds", "ros"}
            or not all(r["clean"] for r in envelope["cleanup"])
        ):
            raise ValueError("SIMULATION_COMPONENT_FAILED_OR_UNREAPED")
        if final["State"]["ExitCode"] != 0 or final["State"].get("OOMKilled") is not False:
            raise ValueError("SIMULATION_NONZERO_OR_OOM")
    except Exception as error:
        first = {"type": type(error).__name__, "reason": str(error)}
    finally:
        if created:
            try:
                runtime.cleanup_deadline = min(
                    session_deadline, time.monotonic() + scope.profile.cleanup_seconds
                )
                current = runtime.command(
                    ["ps", "-aq", "--filter", "name=^/" + name + "$"], cwd=Path("/")
                ).stdout.strip()
                if current:
                    if runtime.inspect(name)["State"]["Running"]:
                        runtime.stop(name)
                    if envelope is None and name in runtime._captures:
                        try:
                            output = runtime.logs(name, 1048576)
                            if not (root / "stdout.json").exists():
                                (root / "stdout.json").write_bytes(output.stdout)
                                (root / "stderr.log").write_bytes(output.stderr)
                            if not output.truncated:
                                envelope = json.loads(output.stdout)
                        except Exception as error:
                            receipt["collection_failure"] = {
                                "type": type(error).__name__,
                                "reason": str(error),
                            }
                    runtime.remove(name)
            except Exception as error:
                cleanup_error = {"type": type(error).__name__, "reason": str(error)}
        if observer:
            observation = observer.finish(min(session_deadline, time.monotonic() + 5))
            receipt["host_observation"] = observation
            if not observation["verified"]:
                first = first or {
                    "type": "ResourceObservationFailure",
                    "reason": observation["first_failure"],
                }
    try:
        verify_support(scope)
        if first or cleanup_error:
            raise ValueError("SIMULATION_FAILED_CLOSED")
        evidence = TelemetryRuntimeEvidence(
            approval=execute_approval,
            cleanup_approval=cleanup_approval,
            request=request,
            cleanup_request=cleanup_request,
            exit_code=0,
            timeout=False,
            oom=False,
            policy_verified=True,
            children_reaped=True,
            container_removed=True,
            image_definitions_verified=True,
        )
        adapter = ApprovedPX4TelemetryAdapter(
            scope.profile, lambda: json.dumps(envelope["telemetry"]).encode(), runtime=evidence
        )
        adapter.connect()
        observed = adapter.observe()
        result = TelemetryResult.model_validate(observed.payload["telemetry"])
        adapter.disconnect()
        receipt["adapter"] = {
            "connect": "OK",
            "observe": observed.status,
            "disconnect": "OK",
            "execution_authority": False,
        }
        current = store.load()
        event = SessionEvent(
            sequence=len(current.reports.audit) + 1,
            kind="RESPONSE",
            subject_sha256=content_hash(request),
            result_sha256=content_hash(result.model_dump(mode="json")),
            approval_reference=execute_approval.approval_id,
        )
        store.save(
            current.model_copy(
                update={
                    "stage": "COMPLETED" if result.status == "LIVE_VALIDATED" else "BLOCKED",
                    "result": result,
                    "reports": SessionAudit(audit=(*current.reports.audit, event)),
                }
            ),
            operation="CHECKPOINT",
        )
        receipt.update(status=result.status, result=result.model_dump(mode="json"))
    except Exception as error:
        first = first or {"type": type(error).__name__, "reason": str(error)}
        current = store.load()
        event = SessionEvent(
            sequence=len(current.reports.audit) + 1,
            kind="ERROR",
            subject_sha256=content_hash(request),
            approval_reference=execute_approval.approval_id,
        )
        try:
            store.save(
                current.model_copy(
                    update={
                        "stage": "BLOCKED",
                        "reports": SessionAudit(audit=(*current.reports.audit, event)),
                    }
                ),
                operation="CHECKPOINT",
            )
        except Exception as audit_error:
            receipt["audit_failure"] = {
                "type": type(audit_error).__name__,
                "reason": str(audit_error),
            }
    receipt.update(
        first_failure=first,
        cleanup_failure=cleanup_error,
        elapsed_seconds=time.monotonic() - start,
        samples=samples,
        container_state=final,
        component_evidence=envelope,
        work_mount_attestation=getattr(runtime, "work_mount_attestation", None),
        tmp_mount_attestation=getattr(runtime, "tmp_mount_attestation", None),
        execution_authority=False,
    )
    try:
        with (root / "receipt.json").open("x") as f:
            json.dump(receipt, f, indent=2, allow_nan=False)
    except Exception:
        current = store.load()
        store.save(current.model_copy(update={"stage": "BLOCKED"}), operation="CHECKPOINT")
        raise
    return receipt
