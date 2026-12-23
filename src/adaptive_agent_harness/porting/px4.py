"""PX4 telemetry preparation and checkpoints over existing Core/Builder/SQLite."""

import hashlib
from collections.abc import Callable
from pathlib import Path

from adaptive_agent_harness.analyzer import CompatibilityEngine
from adaptive_agent_harness.benchmark.px4 import validate_telemetry
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash, known
from adaptive_agent_harness.contracts.harness import (
    BaseImage,
    ContainerHarnessRequest,
    ContainerHarnessSpecification,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.profiles import (
    AgentProfile,
    HostProfile,
    TargetKind,
    TargetProfile,
)
from adaptive_agent_harness.contracts.px4 import (
    PX4TelemetryProfile,
    PX4TelemetryState,
    TelemetryResult,
    TelemetryRuntimeEvidence,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.simulator import (
    SimulatorCapability,
    SimulatorOperation,
    SimulatorResponse,
)
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.porting.simulator import SimulatorAdapter
from adaptive_agent_harness.runtime.px4 import PX4DockerCLI
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def px4_environment(profile: PX4TelemetryProfile) -> dict[str, str]:
    environment = {
        "HEADLESS": "1",
        "PX4_SIM_MODEL": "gz_x500",
        "ROS_DISTRO": "jazzy",
        "ROS_DOMAIN_ID": str(profile.domain_id),
        "ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST",
        "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp",
        "HOME": "/work",
        "TMPDIR": "/work",
        "ROS_HOME": "/work/ros",
        "ROS_LOG_DIR": "/work/ros/log",
        "GZ_IP": "127.0.0.1",
        "GZ_PARTITION": "aah_" + profile.workload_id.hex,
        "GZ_FUEL_CACHE_PATH": "/work/fuel",
        "LIBGL_ALWAYS_SOFTWARE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if profile.local_runtime is not None:
        from adaptive_agent_harness.porting.px4_runtime_finalization import (
            finalized_runtime_environment,
        )

        environment.update(finalized_runtime_environment())
    return environment


def px4_specification(
    agent: AgentProfile,
    host: HostProfile,
    target: TargetProfile,
    profile: PX4TelemetryProfile,
    fixture: Path,
    *,
    simulation_supervisor: bytes | None = None,
) -> tuple[ContainerHarnessSpecification, dict[str, bytes]]:
    if Path(agent.source.root).resolve() != fixture.resolve():
        raise ValueError("PX4_AGENT_SOURCE_MISMATCH")
    sources = {}
    for name in ("app.py", "pyproject.toml"):
        raw, _ = read_regular(fixture, name, 65536, reject_hardlinks=True)
        sources[name] = hashlib.sha256(raw).hexdigest()
    support = {"px4-profile.json": profile.model_dump_json().encode()}
    # Reuse the exact Phase 12 kernel policy probe without editing its verified fixture.
    policy_probe, _ = read_regular(
        fixture.parent / "ros2_topic_agent", "app.py", 65536, reject_hardlinks=True
    )
    support["ros2_policy_probe.py"] = policy_probe
    argv = (
        "/usr/local/bin/ros2-entrypoint.sh",
        "/usr/bin/python3",
        "-B",
        "-u",
        "/opt/agent/app.py",
        "--profile",
        "/opt/harness/px4-profile.json",
        "--profile-sha256",
        content_hash(profile.model_dump(mode="json")),
    )
    if simulation_supervisor is not None:
        support["simulation_supervisor.py"] = simulation_supervisor
        argv = (
            "/usr/bin/python3",
            "-B",
            "-u",
            "/opt/harness/simulation_supervisor.py",
            "--profile",
            "/opt/harness/px4-profile.json",
            "--profile-sha256",
            content_hash(profile.model_dump(mode="json")),
        )
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference=profile.image_reference,
            platforms=("linux/amd64",),
            python_version=known("3.12", "Declared Noble ABI; local image check required"),
        ),
        argv=argv,
        working_directory=known("/work", "Private scratch; original sources remain read-only"),
        resource_limits={"cpu_cores": 2, "ram_bytes": profile.ram_bytes},
        environment_references={k: "env://aah_px4/" + k for k in px4_environment(profile)},
        network={"mode": "DENY"},
        network_required=known(False, "PX4/Gazebo/XRCE/ROS share one container loopback"),
        security={
            "pids_limit": profile.pids,
            "read_only_rootfs_compatible": known(
                True, "Proposed /work-only writes; Live unverified"
            ),
        },
        placement={"cpu_affinity": profile.cpu_affinity, "scratch_bytes": profile.scratch_bytes},
        source_files=sources,
        source_complete=known(True, "Explicit read-only telemetry fixture"),
        support_files={k: hashlib.sha256(v).hexdigest() for k, v in support.items()},
        installation={"mode": "NONE"},
        version="px4-readonly-telemetry-v1",
    )
    engine = CompatibilityEngine()
    budget = TargetProfile.model_validate(
        {
            **target.model_dump(),
            "kind": TargetKind.RESOURCE_SIMULATION,
            "simulated_limits": request.resource_limits,
        }
    )
    for actual in (target, budget):
        if engine.assess(agent, actual).verdict.value != "FIT":
            raise ValueError("PX4_CORE_FIT_REQUIRED")
    return HarnessSpecificationGenerator().generate(
        agent, target, host, engine.assess(agent, target), request
    ), support


def checkpoint_telemetry(
    store: SQLiteHarnessStateStore, raw: bytes, *, runtime: TelemetryRuntimeEvidence | None = None
) -> TelemetryResult:
    """Store validated data, never dispatch, mint approval, or resume an action."""
    state = store.load()
    if not isinstance(state, PX4TelemetryState) or state.stage != "PREPARED":
        raise ValueError("PX4_SESSION_ALREADY_USED_OR_INVALID")
    if runtime is not None:
        if runtime.request.get("source_sha256") != state.source_sha256:
            raise ValueError("PX4_AGENT_SOURCE_CHANGED")
        if state.profile.message_evidence != "IMAGE_DEFINITIONS_VERIFIED":
            raise ValueError("PX4_IMAGE_DEFINITIONS_UNVERIFIED")
        if any(e.approval_reference == runtime.approval.approval_id for e in state.reports.audit):
            raise ValueError("PX4_APPROVAL_ALREADY_USED")
    result = validate_telemetry(raw, state.profile, runtime=runtime)
    event = SessionEvent(
        sequence=len(state.reports.audit) + 1,
        kind="RESPONSE" if result.status != "BLOCKED" else "ERROR",
        subject_sha256=result.profile_sha256,
        result_sha256=content_hash(result.model_dump(mode="json")),
        approval_reference=runtime.approval.approval_id if runtime else None,
    )
    store.save(
        state.model_copy(
            update={
                "stage": "BLOCKED" if result.status == "BLOCKED" else "COMPLETED",
                "result": result,
                "reports": SessionAudit(audit=(*state.reports.audit, event)),
            }
        ),
        operation="CHECKPOINT",
    )
    return result


def telemetry_progress(path: Path) -> dict:
    with SQLiteHarnessStateStore(path, read_only=True) as store:
        state = store.load()
    if not isinstance(state, PX4TelemetryState):
        raise ValueError("PX4_TELEMETRY_SESSION_REQUIRED")
    return {
        "runtime": "PX4_GAZEBO_ROS2",
        "recorded_stage": state.stage,
        "px4_sitl": "UNKNOWN",
        "gazebo": "UNKNOWN",
        "dds_connection": "UNKNOWN",
        "ros_node": "UNKNOWN",
        "current_liveness": "UNKNOWN",
        "resource_budget": {
            "cpu_cores": 2,
            "ram_bytes": state.profile.ram_bytes,
            "pids": state.profile.pids,
        },
        "result": state.result.model_dump(mode="json") if state.result else None,
        "audit_events": len(state.reports.audit),
        "execution_authority": False,
        "scope": "READ_ONLY_CHECKPOINT_NOT_CURRENT_PROCESS_OBSERVATION",
    }


def require_px4_scope(
    approval: IntegrationApproval, review: dict, action: IntegrationAction
) -> None:
    """Existing exact approval gate, without issuing a new permission."""
    if review.get("kind") != "PX4_TELEMETRY" or review.get("flight_control") is not False:
        raise ValueError("PX4_READONLY_SCOPE_REQUIRED")
    approval.require(action, content_hash(review))


def message_definition_hash(raw: bytes) -> str:
    """Preserve field/constant ordering and types; comments are not wire schema."""
    if len(raw) > 65536:
        raise ValueError("PX4_MESSAGE_DEFINITION_TOO_LARGE")
    normalized = (
        "\n".join(
            line.split("#", 1)[0].strip()
            for line in raw.decode().splitlines()
            if line.split("#", 1)[0].strip()
        )
        + "\n"
    )
    return hashlib.sha256(normalized.encode()).hexdigest()


class MockPX4TelemetryAdapter(SimulatorAdapter):
    """Existing SimulatorAdapter port, restricted to non-executing read-only Mock data."""

    def __init__(self, profile: PX4TelemetryProfile, report_provider: Callable[[], bytes]):
        self.profile, self.report_provider, self.connected = profile, report_provider, False
        readable = {
            SimulatorOperation.CONNECT,
            SimulatorOperation.DISCONNECT,
            SimulatorOperation.OBSERVE,
            SimulatorOperation.GET_STATUS,
        }
        super().__init__(
            SimulatorCapability(
                simulator_name="PX4_READONLY_TELEMETRY",
                adapter_version="mock-v1",
                operations={
                    op: known(op in readable, "Explicit Mock read-only capabilities")
                    for op in SimulatorOperation
                },
            )
        )

    def _read_result(self):
        result = validate_telemetry(self.report_provider(), self.profile)
        if result.evidence != EvidenceKind.SIMULATED:
            raise ValueError("PX4_MOCK_CANNOT_CLAIM_OBSERVATION")
        return result

    def _perform(self, operation, payload):
        if payload:
            return SimulatorResponse(
                operation=operation,
                status="ERROR",
                evidence=EvidenceKind.SIMULATED,
                error_code="PX4_MOCK_PAYLOAD_NOT_ALLOWED",
            )
        if operation == SimulatorOperation.CONNECT:
            self.connected = True
        elif operation == SimulatorOperation.DISCONNECT:
            self.connected = False
        elif operation == SimulatorOperation.OBSERVE:
            if not self.connected:
                return SimulatorResponse(
                    operation=operation,
                    status="ERROR",
                    evidence=EvidenceKind.SIMULATED,
                    error_code="DDS_NOT_CONNECTED",
                )
            result = self._read_result()
            return SimulatorResponse(
                operation=operation,
                status="ERROR" if result.status == "BLOCKED" else "OK",
                evidence=EvidenceKind.SIMULATED,
                error_code=result.error_code,
                payload={"telemetry": result.model_dump(mode="json")},
            )
        return SimulatorResponse(
            operation=operation,
            status="OK",
            evidence=EvidenceKind.SIMULATED,
            payload={"connected": self.connected, "execution_authority": False},
        )


class ApprovedPX4TelemetryAdapter(MockPX4TelemetryAdapter):
    """Observe a separately approved execution; Adapter operations grant no dispatch."""

    def __init__(self, profile, report_provider, *, runtime: TelemetryRuntimeEvidence):
        super().__init__(profile, report_provider)
        self.runtime_evidence = runtime
        self.capability = self.capability.model_copy(update={"adapter_version": "observed-v1"})

    def _read_result(self):
        result = validate_telemetry(
            self.report_provider(), self.profile, runtime=self.runtime_evidence
        )
        if result.evidence != EvidenceKind.MEASURED:
            raise ValueError("PX4_APPROVED_OBSERVATION_REQUIRES_MEASURED_DATA")
        return result


def run_approved_telemetry(
    store: SQLiteHarnessStateStore,
    runtime: PX4DockerCLI,
    package: Path,
    *,
    request: dict,
    cleanup_request: dict,
    execute_approval: IntegrationApproval,
    build_approval: IntegrationApproval,
    cleanup_approval: IntegrationApproval,
    agent: AgentProfile,
    host: HostProfile,
    target: TargetProfile,
    plan: BaselinePlan,
) -> TelemetryResult:
    """Reuse BaselineRunner. Every external approval must preexist; no grant is created here."""
    import os
    from uuid import UUID

    from adaptive_agent_harness.orchestration.baseline import BaselineRunner
    from adaptive_agent_harness.porting.docker_trial import write_new
    from adaptive_agent_harness.runtime.managed import implementation_hash
    from adaptive_agent_harness.runtime.px4 import PX4DockerCLI
    from adaptive_agent_harness.storage.baseline import JsonResultStore

    state = store.load()
    if not isinstance(state, PX4TelemetryState) or state.stage != "PREPARED":
        raise ValueError("PX4_SESSION_ALREADY_USED_OR_INVALID")
    if not isinstance(runtime, PX4DockerCLI):
        raise ValueError("PX4_APPROVED_DOCKER_ADAPTER_REQUIRED")
    for approval, action, item in (
        (execute_approval, IntegrationAction.EXECUTE, request),
        (build_approval, IntegrationAction.BUILD, request),
        (cleanup_approval, IntegrationAction.TERMINATE, cleanup_request),
    ):
        require_px4_scope(approval, item, action)
    if execute_approval.review_sha256 is None or any(
        a.review_sha256 != execute_approval.review_sha256
        for a in (build_approval, cleanup_approval)
    ):
        raise ValueError("PX4_EXACT_LIVE_REVIEW_REQUIRED")
    p = state.profile
    if getattr(runtime, "local_runtime", None) != p.local_runtime:
        raise ValueError("PX4_LOCAL_RUNTIME_PROFILE_ADAPTER_MISMATCH")
    run_id = UUID(request["run_id"])
    expected_directory = store.path.parent / ("run-" + str(run_id))
    if (
        p.message_evidence != "IMAGE_DEFINITIONS_VERIFIED"
        or request.get("profile_sha256") != content_hash(p.model_dump(mode="json"))
        or request.get("source_sha256") != state.source_sha256
        or state.source_sha256 != agent.source.content_sha256
        or request.get("implementation_sha256") != implementation_hash()
        or request.get("image_reference") != p.image_reference
        or request.get("output") != str(expected_directory)
        or cleanup_request.get("run_id") != str(run_id)
        or cleanup_request.get("output") != str(expected_directory)
        or runtime.approval.run_id != run_id
        or runtime.approval.execution.approval_id != execute_approval.approval_id
        or runtime.approval.plan_sha256 != content_hash(plan.model_dump(mode="json"))
        or runtime.approval.pids_budget != p.pids
        or runtime.approval.max_run_seconds != p.timeout_seconds
        or runtime.approval.max_build_seconds != 60
        or runtime.approval.resource_budget is None
        or runtime.approval.resource_budget.cpu_cores != 2
        or runtime.approval.resource_budget.ram_bytes != p.ram_bytes
        or plan.repetitions != 1
        or plan.warmups != 0
        or plan.timeout_seconds != p.timeout_seconds
        or plan.build_timeout_seconds != 60
        or plan.log_limit_bytes != 1048576
        or not set(p.cpu_affinity).issubset(os.sched_getaffinity(0))
    ):
        raise ValueError("PX4_EXECUTION_BINDING_CHANGED")
    from adaptive_agent_harness.harness import ContainerHarnessBuilder

    ContainerHarnessBuilder().verify(package)
    expected, _ = px4_specification(agent, host, target, p, Path(agent.source.root))
    actual = ContainerHarnessSpecification.model_validate_json(
        (package / "harness.yaml").read_bytes()
    )
    if content_hash(actual.model_dump(mode="json")) != content_hash(
        expected.model_dump(mode="json")
    ):
        raise ValueError("PX4_CANONICAL_SPECIFICATION_CHANGED")
    available = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    if int(available["MemAvailable"].split()[0]) * 1024 < 4 * 1024**3:
        raise ValueError("PX4_MEMAVAILABLE_BELOW_4GIB")
    if any(e.approval_reference == execute_approval.approval_id for e in state.reports.audit):
        raise ValueError("PX4_APPROVAL_ALREADY_USED")
    expected_directory.mkdir(mode=0o700)
    write_new(
        expected_directory / "execution.marker",
        {
            "approval_id": str(execute_approval.approval_id),
            "subject_sha256": content_hash(request),
        },
    )
    event = SessionEvent(
        sequence=len(state.reports.audit) + 1,
        kind="REQUEST",
        subject_sha256=content_hash(request),
        approval_reference=execute_approval.approval_id,
        approval_sha256=content_hash(execute_approval.model_dump(mode="json")),
    )
    store.save(
        state.model_copy(
            update={
                "stage": "RUNNING",
                "reports": SessionAudit(audit=(*state.reports.audit, event)),
            }
        ),
        operation="BEFORE_START",
    )
    update = {"stage": "BLOCKED"}
    try:
        results = BaselineRunner(runtime, JsonResultStore(expected_directory)).run(
            package,
            approval=runtime.approval.execution,
            agent=agent,
            host=host,
            target=target,
            plan=plan,
            bindings={"env://aah_px4/" + k: v for k, v in px4_environment(p).items()},
            max_total_seconds=215,
            run_id=run_id,
        )
        record = results[0].runtime
        evidence = TelemetryRuntimeEvidence(
            approval=execute_approval,
            cleanup_approval=cleanup_approval,
            request=request,
            cleanup_request=cleanup_request,
            exit_code=record.exit_code.value if record.exit_code.value is not None else -1,
            timeout=record.timed_out,
            oom=record.oom_killed.value is not False,
            policy_verified=record.limits_verified.value is True and not record.telemetry_errors,
            children_reaped=record.termination_confirmed,
            container_removed=record.cleanup_verified and not record.cleanup_errors,
            image_definitions_verified=p.message_evidence == "IMAGE_DEFINITIONS_VERIFIED",
        )
        raw = runtime.raw_telemetry
        if raw is None or record.logs_truncated or record.error_code or record.cleanup_errors:
            raise ValueError("PX4_RUNTIME_RESULT_UNAVAILABLE_OR_UNSAFE")
        # Reuse the checkpoint acceptance path without granting a second dispatch.
        result = validate_telemetry(raw, p, runtime=evidence)
        from adaptive_agent_harness.contracts.px4 import TelemetryReport

        write_new(
            expected_directory / "telemetry-evidence.json",
            {
                "acceptance": result.status,
                "original_stdout_sha256": hashlib.sha256(raw).hexdigest(),
                "report": TelemetryReport.model_validate_json(raw).model_dump(mode="json"),
            },
        )
        write_new(expected_directory / "validated-telemetry.json", result.model_dump(mode="json"))
        update = {
            "stage": "BLOCKED" if result.status == "BLOCKED" else "COMPLETED",
            "result": result,
        }
    except Exception as exc:
        update = {"stage": "BLOCKED"}
        write_new(
            expected_directory / "failure-receipt.json",
            {
                "status": "BLOCKED",
                "error_code": getattr(exc, "code", type(exc).__name__),
                "approval_id": str(execute_approval.approval_id),
                "request_sha256": content_hash(request),
            },
        )
        raise
    finally:
        current = store.load()
        event = SessionEvent(
            sequence=len(current.reports.audit) + 1,
            kind="RESPONSE",
            subject_sha256=content_hash(request),
            approval_reference=execute_approval.approval_id,
            result_sha256=content_hash(current.model_copy(update=update).model_dump(mode="json")),
        )
        store.save(
            current.model_copy(
                update={**update, "reports": SessionAudit(audit=(*current.reports.audit, event))}
            ),
            operation="CHECKPOINT",
        )
    return result
