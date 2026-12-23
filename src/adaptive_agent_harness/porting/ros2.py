"""ROS 2 profiles over existing Analyzer, Builder, runtime lifecycle and SQLite."""

import hashlib
from pathlib import Path

from adaptive_agent_harness.analyzer import CompatibilityEngine
from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.harness import (
    BaseImage,
    ContainerHarnessRequest,
    ContainerHarnessSpecification,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.profiles import AgentProfile, HostProfile, TargetProfile
from adaptive_agent_harness.contracts.ros2 import (
    ROS2BridgePlan,
    ROS2RuntimeProfile,
    ROS2SessionState,
    ROS2TopicMetrics,
)
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.docker_trial import run_container
from adaptive_agent_harness.runtime.docker import DockerCLI
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def profile_hash(profile: ROS2RuntimeProfile) -> str:
    return content_hash(profile.model_dump(mode="json"))


def ros2_environment(profile: ROS2RuntimeProfile) -> dict[str, str]:
    return {
        "ROS_DISTRO": "jazzy",
        "RMW_IMPLEMENTATION": profile.rmw,
        "ROS_DOMAIN_ID": str(profile.domain_id),
        "ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST",
        "FASTRTPS_DEFAULT_PROFILES_FILE": "/opt/harness/fastdds.xml",
        "RMW_FASTRTPS_USE_QOS_FROM_XML": "1",
        "ROS_HOME": "/work/ros",
        "ROS_LOG_DIR": "/work/ros/log",
        "RCUTILS_LOGGING_USE_STDOUT": "0",
        "HOME": "/work",
        "TMPDIR": "/work",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def ros2_request(
    agent: AgentProfile, profile: ROS2RuntimeProfile, fixture: Path
) -> tuple[ContainerHarnessRequest, dict[str, bytes]]:
    xml, _ = read_regular(fixture, "fastdds.xml", 16384, reject_hardlinks=True)
    support = {"fastdds.xml": xml, "ros2-profile.json": profile.model_dump_json().encode()}
    sources = {}
    for name in ("app.py", "pyproject.toml"):
        raw, _ = read_regular(fixture, name, 65536, reject_hardlinks=True)
        sources[name] = hashlib.sha256(raw).hexdigest()
    request = ContainerHarnessRequest(
        image=BaseImage(
            reference=profile.image_reference,
            platforms=(profile.platform,),
            python_version=known("3.12", "Ubuntu Noble ROS recipe; exact patch UNVERIFIED"),
        ),
        argv=(
            "/ros_entrypoint.sh",
            "/usr/bin/python3",
            "-B",
            "-u",
            "/opt/agent/app.py",
            "--profile",
            "/opt/harness/ros2-profile.json",
            "--profile-sha256",
            profile_hash(profile),
        ),
        working_directory=known("/work", "isolated ROS test scratch"),
        resource_limits={"cpu_cores": 2, "ram_bytes": profile.ram_bytes},
        environment_references={
            name: "env://aah_ros2/" + name for name in ros2_environment(profile)
        },
        network={"mode": "DENY"},
        network_required=known(
            False, "No external networking: DDS only within the container loopback"
        ),
        security={
            "pids_limit": profile.pids,
            "read_only_rootfs_compatible": known(True, "fixed fixture uses only /work"),
        },
        placement={"cpu_affinity": profile.cpu_affinity, "scratch_bytes": profile.scratch_bytes},
        source_files=sources,
        source_complete=known(True, "Explicit new synthetic test fixture allowlist"),
        support_files={name: hashlib.sha256(data).hexdigest() for name, data in support.items()},
        installation={"mode": "NONE"},
        version="ros2-jazzy-topic-v1",
    )
    if Path(agent.source.root).resolve() != fixture.resolve():
        raise ValueError("ROS2_AGENT_FIXTURE_MISMATCH")
    return request, support


def ros2_specification(
    agent: AgentProfile,
    host: HostProfile,
    target: TargetProfile,
    profile: ROS2RuntimeProfile,
    fixture: Path,
) -> tuple[ContainerHarnessSpecification, dict[str, bytes]]:
    request, support = ros2_request(agent, profile, fixture)
    engine = CompatibilityEngine()
    # Check the actual candidate budget separately from physical host capacity.
    from adaptive_agent_harness.contracts.profiles import TargetKind

    budget_target = TargetProfile.model_validate(
        {
            **target.model_dump(),
            "kind": TargetKind.RESOURCE_SIMULATION,
            "simulated_limits": request.resource_limits,
        }
    )
    budget_check = engine.assess(agent, budget_target)
    if budget_check.verdict.value in ("UNSUPPORTED", "ADAPT_REQUIRED"):
        raise ValueError("ROS2_CANDIDATE_RESOURCE_REQUIREMENTS_UNSATISFIED")
    compatibility = engine.assess(agent, target)
    specification = HarnessSpecificationGenerator().generate(
        agent, target, host, compatibility, request
    )
    return specification, support


def validate_ros2_specification(
    spec: ContainerHarnessSpecification, profile: ROS2RuntimeProfile, review: dict
) -> None:
    expected_argv = (
        "/ros_entrypoint.sh",
        "/usr/bin/python3",
        "-B",
        "-u",
        "/opt/agent/app.py",
        "--profile",
        "/opt/harness/ros2-profile.json",
        "--profile-sha256",
        profile_hash(profile),
    )
    if (
        spec.argv != expected_argv
        or spec.image.reference != profile.image_reference
        or spec.container_platform.value != profile.platform
        or spec.network.effective_network_mode != "none"
        or spec.network_required.value is not False
        or spec.security.pids_limit != profile.pids
        or spec.security.user_id != 65532
        or spec.security.group_id != 65532
        or spec.security.read_only_rootfs_compatible.value is not True
        or spec.resource_limits.cpu_cores != 2
        or spec.resource_limits.ram_bytes != profile.ram_bytes
        or spec.placement is None
        or spec.placement.cpu_affinity != profile.cpu_affinity
        or spec.placement.scratch_bytes != profile.scratch_bytes
        or spec.installation.mode != "NONE"
        or spec.mounts
        or spec.environment_references
        != {k: "env://aah_ros2/" + k for k in ros2_environment(profile)}
        or spec.compatibility.verdict.value != "FIT"
        or spec.support_files.get("ros2-profile.json")
        != hashlib.sha256(profile.model_dump_json().encode()).hexdigest()
        or review.get("profile_sha256") != profile_hash(profile)
    ):
        raise ValueError("ROS2_RUNTIME_PROFILE_MISMATCH")
    # Verification of actual staged package content remains the existing Builder's responsibility.
    return None


class ROS2ApprovedTrial:
    """Consume exact externally supplied approvals; never issue or expand grants."""

    def __init__(
        self, root: Path, store: SQLiteHarnessStateStore, approvals: tuple[IntegrationApproval, ...]
    ):
        self.root, self.store, self.approvals = root, store, approvals
        no_symlink_ancestors(root)
        if root.stat().st_uid != __import__("os").getuid() or root.stat().st_mode & 0o077:
            raise ValueError("ROS2_PRIVATE_ROOT_REQUIRED")
        if not isinstance(store.load(), ROS2SessionState):
            raise ValueError("ROS2_SESSION_REQUIRED")

    def path(self, path):
        if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(self.root):
            raise ValueError("ROS2_OUTPUT_PATH_ESCAPE")
        no_symlink_ancestors(path)
        return path

    def grant(self, review, action):
        subject = content_hash(review)
        candidates = [
            a for a in self.approvals if a.action == action and a.subject_sha256 == subject
        ]
        if len(candidates) != 1:
            raise ValueError("ROS2_EXACT_APPROVAL_REQUIRED")
        approval = candidates[0]
        approval.require(action, subject)
        self.path(Path(review["output"]))
        state = self.store.load()
        if state.stage in ("COMPLETED", "BLOCKED", "FAILED") or any(
            e.kind == "REQUEST"
            and (e.subject_sha256 == subject or e.approval_reference == approval.approval_id)
            for e in state.reports.audit
        ):
            raise ValueError("ROS2_APPROVAL_ALREADY_USED")
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind="REQUEST",
            subject_sha256=subject,
            approval_reference=approval.approval_id,
            approval_sha256=content_hash(approval.model_dump(mode="json")),
        )
        self.store.save(
            state.model_copy(
                update={
                    "stage": "BUILDING" if action == IntegrationAction.BUILD else "RUNNING",
                    "reports": SessionAudit(audit=(*state.reports.audit, event)),
                }
            ),
            operation="CHECKPOINT",
        )
        return approval

    def record(self, approval, receipt):
        state = self.store.load()
        events = state.reports.audit
        if not any(
            e.kind == "REQUEST" and e.approval_reference == approval.approval_id for e in events
        ) or any(
            e.kind == "RESPONSE" and e.approval_reference == approval.approval_id for e in events
        ):
            raise ValueError("ROS2_RECEIPT_NOT_RESERVED_OR_DUPLICATE")
        event = SessionEvent(
            sequence=len(events) + 1,
            kind="RESPONSE",
            subject_sha256=approval.subject_sha256,
            approval_reference=approval.approval_id,
            result_sha256=content_hash(receipt),
        )
        update = {"reports": SessionAudit(audit=(*events, event))}
        if approval.action == IntegrationAction.BUILD:
            update.update(
                stage="PREPARED" if receipt.get("status") == "PASS" else "BLOCKED",
                image_build_receipt_sha256=content_hash(receipt)
                if receipt.get("status") == "PASS"
                else None,
            )
        if approval.action == IntegrationAction.EXECUTE:
            metrics = (
                ROS2TopicMetrics.model_validate(receipt["ros2_metrics"])
                if receipt.get("ros2_metrics")
                else None
            )
            update.update(
                stage="COMPLETED" if receipt.get("status") == "PASS" else "BLOCKED",
                metrics=metrics,
                receipt_sha256=content_hash(receipt),
            )
        self.store.save(state.model_copy(update=update), operation="CHECKPOINT")

    def run(
        self,
        adapter: DockerCLI,
        review: dict,
        cleanup_review: dict,
        spec: ContainerHarnessSpecification,
        image: str,
    ) -> dict:
        state = self.store.load()
        if (
            review.get("ros2_profile") != state.profile.model_dump(mode="json")
            or review.get("image_id") != image
        ):
            raise ValueError("ROS2_SESSION_BINDING_CHANGED")
        if (
            content_hash(spec.model_dump(mode="json")) != state.specification_sha256
            or spec.agent_source_sha256 != state.source_sha256
        ):
            raise ValueError("ROS2_SESSION_SOURCE_CHANGED")
        validate_ros2_specification(spec, state.profile, review)
        # Reserve cleanup authority before touching the runtime, and retain the shared lifecycle.
        for action, item in (
            (IntegrationAction.EXECUTE, review),
            (IntegrationAction.TERMINATE, cleanup_review),
        ):
            matches = [
                a
                for a in self.approvals
                if a.action == action and a.subject_sha256 == content_hash(item)
            ]
            if len(matches) != 1:
                raise ValueError("ROS2_EXACT_APPROVAL_REQUIRED")
            matches[0].require(action, content_hash(item))
        return run_container(self, adapter, review, cleanup_review, spec, image, 1)


def ros2_progress(database: Path) -> dict:
    with SQLiteHarnessStateStore(database, read_only=True) as store:
        state = store.load()
    if not isinstance(state, ROS2SessionState):
        raise ValueError("ROS2_SESSION_REQUIRED")
    return {
        "runtime": "ROS2_DOCKER",
        "recorded_stage": state.stage,
        "recorded_build_status": "PASS" if state.image_build_receipt_sha256 else "UNKNOWN",
        "recorded_pubsub_status": "TOPIC_VALIDATED"
        if state.metrics and state.metrics.topic_pass
        else "UNKNOWN_OR_FAILED",
        "target_platform": state.profile.platform.value,
        "topic": "/aah/synthetic_sensor",
        "health_topic": "/aah/health",
        "metrics": state.metrics.model_dump(mode="json") if state.metrics else None,
        "current_liveness": "UNKNOWN",
        "execution_authority": False,
        "scope": "READ_ONLY_CHECKPOINT_NOT_LIVE_MONITOR",
    }


def bridge_readiness(plan: ROS2BridgePlan) -> dict:
    """Reuse the simulator boundary as a read-only mapping/compatibility review."""
    blockers = []
    if not plan.px4_revision or not plan.px4_msgs_revision:
        blockers.append("PX4_AND_PX4_MSGS_REVISIONS_REQUIRED")
    if plan.firmware_message_sha256 is None or plan.ros_message_sha256 is None:
        blockers.append("MESSAGE_DEFINITION_HASHES_UNKNOWN")
    elif plan.firmware_message_sha256 != plan.ros_message_sha256:
        blockers.append("MESSAGE_DEFINITIONS_DIFFER_REVIEW_TRANSLATION_NODE")
    if plan.micro_xrce_agent_version is None:
        blockers.append("UXRCE_CLIENT_AGENT_VERSION_COMPATIBILITY_UNKNOWN")
    return {
        "status": "BLOCKED" if blockers else "STATIC_REVIEW_ONLY",
        "blockers": blockers,
        "installed_packages_verified": False,
        "topics": [
            {
                "direction": "PX4_TO_ROS_ONLY",
                "topic": "/fmu/out/vehicle_status",
                "ros_type": "px4_msgs/msg/VehicleStatus",
            },
            {
                "direction": "PX4_TO_ROS_ONLY",
                "topic": "/fmu/out/sensor_combined",
                "ros_type": "px4_msgs/msg/SensorCombined",
            },
            {
                "direction": "GAZEBO_TO_ROS_ONLY",
                "topic": "/clock",
                "ros_type": "rosgraph_msgs/msg/Clock",
                "gazebo_type": "gz.msgs.Clock",
            },
        ],
        "execution_authority": False,
        "integration_verified": False,
    }
