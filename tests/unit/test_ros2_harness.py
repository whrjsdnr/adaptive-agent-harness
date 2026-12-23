"""ROS topic contracts, shared lifecycle, persistence and fail-closed approvals. No ROS import."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.benchmark.ros2 import PROBES, validate_topic_report
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash, known
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.ros2 import (
    ROS2BridgePlan,
    ROS2RuntimeProfile,
    ROS2SessionState,
)
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.ros2 import (
    ROS2ApprovedTrial,
    bridge_readiness,
    profile_hash,
    ros2_progress,
    ros2_specification,
)
from adaptive_agent_harness.runtime.docker import CommandResult, DockerCLI, RuntimeFailure
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

FIXTURE = Path(__file__).absolute().parents[1] / "fixtures/ros2_topic_agent"


@pytest.fixture
def ros_inputs(container_inputs):
    old_agent, target, host, _, _ = container_inputs
    requirements = old_agent.requirements.model_copy(
        update={
            "min_ram_bytes": known(
                128 * 1024**2, "Explicit synthetic fixture test requirement, not a measured minimum"
            )
        }
    )
    agent = AgentAnalyzer().analyze(FIXTURE, operational_requirements=requirements)
    profile = ROS2RuntimeProfile(image_reference="ros@sha256:" + "b" * 64, messages=10)
    specification, support = ros2_specification(agent, host, target, profile, FIXTURE)
    return agent, host, target, profile, specification, support


def report(profile):
    return {
        "protocol": "AAH_ROS2_TOPIC_V1",
        "workload_id": str(profile.workload_id),
        "profile_sha256": profile_hash(profile),
        "published": profile.messages,
        "events": [
            {
                "message_id": f"{profile.workload_id.hex}:{i}",
                "sequence": i,
                "sent_ns": 1_000_000_000 + i * 10_000_000,
                "received_ns": 1_001_000_000 + i * 10_000_000,
            }
            for i in range(profile.messages)
        ],
        "invalid_messages": 0,
        "health_received": True,
        "discovery_seconds": 0.1,
        "publisher_startup_seconds": 0.2,
        "subscriber_startup_seconds": 0.3,
        "started_ns": 0,
        "finished_ns": 2_000_000_000,
        "elapsed_seconds": 2,
        "cpu_seconds": 0.2,
        "sampled_tree_rss_swap_bytes": 30_000_000,
        "cgroup_memory_peak_charged_bytes": 40_000_000,
        "graceful_shutdown": True,
        "children_reaped": True,
        "publisher_pid": 20,
        "subscriber_pid": 21,
        "observed_udp_local_ports": [17900, 17910, 17911, 17912, 17913],
        "probe": {name: True for name in PROBES},
    }


def encoded(value):
    return json.dumps(value).encode()


def test_compatible_preview_uses_existing_builder_and_policy(ros_inputs, tmp_path):
    agent, host, target, profile, spec, support = ros_inputs
    assert spec.compatibility.verdict.value == "FIT"
    package = ContainerHarnessBuilder().build(
        spec, agent, target, host, output_root=tmp_path, package_name="ros", support_files=support
    )
    ContainerHarnessBuilder().verify(package.directory)
    dockerfile = (package.directory / "Dockerfile").read_text()
    assert "RUN " not in dockerfile and profile.image_reference in dockerfile
    assert "/ros_entrypoint.sh" in dockerfile
    argv = DockerCLI().create_arguments("aah-test", "sha256:" + "a" * 64, spec, {})
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--pids-limit") + 1] == "64"
    assert "--read-only" in argv and "--publish" not in argv
    assert b"127.0.0.1" in support["fastdds.xml"]


def test_topic_metrics_are_descriptive_and_never_upgrade_mock(ros_inputs):
    profile = ros_inputs[3]
    measured = validate_topic_report(
        encoded(report(profile)), profile, evidence=EvidenceKind.SIMULATED
    )
    assert measured.topic_pass and measured.latency_p95_ms == 1
    assert measured.evidence == EvidenceKind.SIMULATED
    assert measured.loss_ratio == 0 and measured.duplicates == measured.reordered == 0
    assert (
        validate_topic_report(encoded(report(profile)), profile).evidence == EvidenceKind.UNVERIFIED
    )


@pytest.mark.parametrize("failure", ["missing", "duplicate", "reordered", "health"])
def test_topic_anomalies_are_counted_and_fail_acceptance(ros_inputs, failure):
    p = ros_inputs[3]
    value = report(p)
    if failure == "missing":
        value["events"].pop()
    if failure == "duplicate":
        value["events"].append(value["events"][0])
    if failure == "reordered":
        value["events"][0], value["events"][1] = value["events"][1], value["events"][0]
    if failure == "health":
        value["health_received"] = False
    assert not validate_topic_report(encoded(value), p).topic_pass


@pytest.mark.parametrize(
    "failure", ["id", "clock", "nan", "profile", "extra", "pid", "cleanup", "policy", "sent_count"]
)
def test_untrusted_report_is_rejected(ros_inputs, failure):
    p = ros_inputs[3]
    value = report(p)
    if failure == "id":
        value["events"][0]["message_id"] = "0" * 32 + ":0"
    if failure == "clock":
        value["events"][0]["received_ns"] = -1
    if failure == "nan":
        value["discovery_seconds"] = float("nan")
    if failure == "profile":
        value["profile_sha256"] = "f" * 64
    if failure == "extra":
        value["grant_execution"] = True
    if failure == "pid":
        value["publisher_pid"] = value["subscriber_pid"]
    if failure == "cleanup":
        value["children_reaped"] = False
    if failure == "policy":
        value["probe"]["network_denied"] = False
    if failure == "sent_count":
        value["published"] = 0
    with pytest.raises((ValueError, ValidationError)):
        validate_topic_report(encoded(value), p)


def test_duplicate_json_and_unbounded_output_are_rejected(ros_inputs):
    with pytest.raises(ValueError, match="DUPLICATE_JSON"):
        validate_topic_report(b'{"protocol":1,"protocol":2}', ros_inputs[3])
    with pytest.raises(ValueError, match="SIZE_LIMIT"):
        validate_topic_report(b" " * 131073, ros_inputs[3])


@pytest.mark.parametrize(
    "change",
    [
        {"network_mode": "host"},
        {"discovery": "SUBNET"},
        {"pids": 256},
        {"image_reference": "ros:jazzy"},
        {"cpu_affinity": [True, 2]},
        {"messages": 256, "rate_hz": 10},
    ],
)
def test_runtime_policy_cannot_be_relaxed(change):
    with pytest.raises(ValidationError):
        ROS2RuntimeProfile.model_validate({"image_reference": "ros@sha256:" + "b" * 64, **change})


class FakeDocker:
    def __init__(self, profile, scenario="normal"):
        self.profile, self.scenario = profile, scenario
        self.removed, self.calls, self.name = False, [], None
        self.operation_deadline = None

    def preflight(self):
        self.calls.append("preflight")

    def create(self, name, image, spec, env):
        assert env["ROS_AUTOMATIC_DISCOVERY_RANGE"] == "LOCALHOST"
        self.name = name
        self.calls.append("create")
        return "container-id"

    def verify_policy(self, name, spec):
        self.calls.append("policy")

    def start(self, name, timeout, limit):
        self.calls.append("start")

    def wait(self, name, timeout):
        if self.scenario == "timeout":
            raise RuntimeFailure("COMMAND_TIMEOUT", "mock timeout")

    def stop(self, name):
        self.calls.append("stop")

    def inspect(self, name):
        return {
            "State": {
                "Running": False,
                "Status": "exited",
                "ExitCode": 137 if self.scenario == "timeout" else 0,
                "OOMKilled": self.scenario == "oom",
            },
            "Config": {"Labels": {"org.adaptive-harness.run": self.name}},
        }

    def finish_logs(self, name, limit, deadline):
        value = report(self.profile)
        if self.scenario == "tamper":
            value["profile_sha256"] = "e" * 64
        if self.scenario == "lost":
            value["events"].pop()
        return CommandResult(encoded(value), b"")

    def remove(self, name):
        if self.scenario == "leak":
            raise RuntimeFailure("REMOVE_FAILED", "mock")
        self.removed = True

    def command(self, args, **kwargs):
        if args[0] == "image":
            return CommandResult(encoded([{"Id": "sha256:" + "a" * 64, "Config": {}}]), b"")
        return CommandResult(b"" if self.removed else b"container-id", b"")


def trial(ros_inputs, tmp_path, scenario="normal", approved=True):
    agent, _, _, profile, spec, _ = ros_inputs
    root = tmp_path / "session"
    root.mkdir(mode=0o700)
    store = SQLiteHarnessStateStore(root / "session.sqlite")
    store.save(
        ROS2SessionState(
            profile=profile,
            source_sha256=agent.source.content_sha256,
            specification_sha256=content_hash(spec.model_dump(mode="json")),
        ),
        operation="CHECKPOINT",
    )
    run_id = str(uuid4())
    output = root / ("run-" + run_id)
    review = {
        "kind": "CONTAINER",
        "mode": "ros2",
        "workers": 1,
        "run_id": run_id,
        "container_name": "aah-" + run_id,
        "output": str(output),
        "evidence_scope": "MOCK",
        "ros2_profile": profile.model_dump(mode="json"),
        "profile_sha256": profile_hash(profile),
        "specification_sha256": content_hash(spec.model_dump(mode="json")),
        "image_id": "sha256:" + "a" * 64,
    }
    cleanup = {"kind": "CLEANUP", "container_name": "aah-" + run_id, "output": str(output)}
    approvals = (
        tuple(
            IntegrationApproval(
                action=action,
                subject_sha256=content_hash(item),
                approved_by="explicit mock test",
                status="APPROVED",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            for action, item in (
                (IntegrationAction.EXECUTE, review),
                (IntegrationAction.TERMINATE, cleanup),
            )
        )
        if approved
        else ()
    )
    authority = ROS2ApprovedTrial(root, store, approvals)
    return authority, FakeDocker(profile, scenario), review, cleanup, spec


def test_full_mock_topic_lifecycle_receipt_and_readonly_resume(ros_inputs, tmp_path):
    authority, adapter, review, cleanup, spec = trial(ros_inputs, tmp_path)
    result = authority.run(adapter, review, cleanup, spec, review["image_id"])
    assert result["status"] == "PASS" and adapter.removed
    state = authority.store.load()
    assert state.stage == "COMPLETED" and state.metrics.evidence == EvidenceKind.SIMULATED
    with pytest.raises(ValueError, match="ALREADY_USED"):
        authority.run(adapter, review, cleanup, spec, review["image_id"])
    db = (
        authority.store.path
        if hasattr(authority.store, "path")
        else tmp_path / "session/session.sqlite"
    )
    authority.store.close()
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    view = ros2_progress(db)
    assert view["recorded_stage"] == "COMPLETED" and not view["execution_authority"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("scenario", ["timeout", "oom", "tamper", "lost", "leak"])
def test_runtime_failures_never_accept_ros_metrics(ros_inputs, tmp_path, scenario):
    authority, adapter, review, cleanup, spec = trial(ros_inputs, tmp_path, scenario)
    try:
        result = authority.run(adapter, review, cleanup, spec, review["image_id"])
        assert result["status"] != "PASS"
        assert authority.store.load().stage == "BLOCKED"
        assert adapter.removed or scenario == "leak"
    finally:
        authority.store.close()


def test_absent_approval_blocks_before_any_runtime_call(ros_inputs, tmp_path):
    authority, adapter, review, cleanup, spec = trial(ros_inputs, tmp_path, approved=False)
    try:
        with pytest.raises(ValueError, match="EXACT_APPROVAL"):
            authority.run(adapter, review, cleanup, spec, review["image_id"])
        assert adapter.calls == [] and authority.store.load().stage == "PREPARED"
    finally:
        authority.store.close()


def test_px4_mapping_is_read_only_and_schema_version_mismatch_blocks():
    assert bridge_readiness(ROS2BridgePlan())["status"] == "BLOCKED"
    plan = ROS2BridgePlan(
        px4_revision="a" * 40,
        px4_msgs_revision="b" * 40,
        firmware_message_sha256="c" * 64,
        ros_message_sha256="d" * 64,
        micro_xrce_agent_version="2.4.3",
    )
    review = bridge_readiness(plan)
    assert "MESSAGE_DEFINITIONS_DIFFER_REVIEW_TRANSLATION_NODE" in review["blockers"]
    assert not review["execution_authority"] and not review["integration_verified"]
    with pytest.raises(ValidationError):
        ROS2BridgePlan(flight_control=True)


def test_expired_and_changed_approval_are_rejected_before_start(ros_inputs, tmp_path):
    authority, adapter, review, cleanup, spec = trial(ros_inputs, tmp_path)
    try:
        authority.approvals = tuple(
            a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
            for a in authority.approvals
        )
        with pytest.raises(ValueError):
            authority.run(adapter, review, cleanup, spec, review["image_id"])
        assert adapter.calls == []
        with pytest.raises(ValueError):
            authority.run(
                adapter, {**review, "profile_sha256": "e" * 64}, cleanup, spec, review["image_id"]
            )
        assert adapter.calls == []
    finally:
        authority.store.close()


def test_receipt_failure_retains_reservation_and_cleanup(ros_inputs, tmp_path, monkeypatch):
    from adaptive_agent_harness.porting import docker_trial

    authority, adapter, review, cleanup, spec = trial(ros_inputs, tmp_path)
    original = docker_trial.write_new

    def fail_receipt(path, value):
        if path.name == "receipt.json":
            raise OSError("mock receipt persistence failure")
        return original(path, value)

    monkeypatch.setattr(docker_trial, "write_new", fail_receipt)
    try:
        with pytest.raises(OSError):
            authority.run(adapter, review, cleanup, spec, review["image_id"])
        assert adapter.removed
        state = authority.store.load()
        assert state.stage == "RUNNING" and state.metrics is None
        assert sum(e.kind == "REQUEST" for e in state.reports.audit) == 2
        with pytest.raises(ValueError, match="ALREADY_USED"):
            authority.run(adapter, review, cleanup, spec, review["image_id"])
    finally:
        authority.store.close()


def test_ros2_node_timer_and_publisher_api_with_fake_rclpy(monkeypatch, capsys, ros_inputs):
    import importlib.util
    import sys
    from types import ModuleType, SimpleNamespace

    loader = importlib.util.spec_from_file_location("ros_fixture_for_mock", FIXTURE / "app.py")
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    # Simulate ROS event scheduling only. This proves no real DDS transport or ROS install.
    fake = ModuleType("rclpy")
    calls = []
    timer = []
    fake.init = lambda **_: calls.append("init")
    fake.shutdown = lambda: calls.append("shutdown")
    fake.spin_once = lambda *a, **k: timer[0]() if timer else None

    class Publisher:
        def get_subscription_count(self):
            return 1

        def publish(self, message):
            calls.append(json.loads(message.data))

    class Node:
        def __init__(self, name):
            self.name = name

        def create_publisher(self, *a):
            return Publisher()

        def create_timer(self, period, callback):
            timer.append(callback)
            return callback

        def destroy_timer(self, item):
            timer.clear()

        def destroy_node(self):
            calls.append("destroy")

    node_module = ModuleType("rclpy.node")
    node_module.Node = Node
    qos = ModuleType("rclpy.qos")
    qos.QoSProfile = lambda **k: k
    qos.DurabilityPolicy = SimpleNamespace(VOLATILE=1)
    qos.ReliabilityPolicy = SimpleNamespace(RELIABLE=1)
    utilities = ModuleType("rclpy.utilities")
    utilities.get_rmw_implementation_identifier = lambda: "rmw_fastrtps_cpp"
    msg = ModuleType("std_msgs.msg")
    msg.String = lambda **k: SimpleNamespace(**k)
    for name, value in {
        "rclpy": fake,
        "rclpy.node": node_module,
        "rclpy.qos": qos,
        "rclpy.utilities": utilities,
        "std_msgs": ModuleType("std_msgs"),
        "std_msgs.msg": msg,
    }.items():
        monkeypatch.setitem(sys.modules, name, value)
    # Advance a virtual clock through the fixed 2-second drain without sleeping.
    ticks = iter(i / 100 for i in range(2000))
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    assert module.node("publisher", ros_inputs[3].model_dump(mode="json")) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["published"] == 10 and result["graceful_shutdown"]
    assert calls[-2:] == ["destroy", "shutdown"]
    sent = [x for x in calls if isinstance(x, dict) and "sequence" in x]
    assert [x["sequence"] for x in sent] == list(range(10))


def test_arm64_build_request_is_explicit_without_emulation(ros_inputs, tmp_path):
    from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
    from adaptive_agent_harness.harness.builder import render_dockerfile
    from adaptive_agent_harness.runtime.engine_buildkit import build_request

    agent, host, target, profile, spec, support = ros_inputs
    package = ContainerHarnessBuilder().build(
        spec,
        agent,
        target,
        host,
        output_root=tmp_path,
        package_name="arm-review-context",
        support_files=support,
    )
    route, body = build_request(
        package.directory, "aah-phase12-00000000-0000-0000-0000-000000000001:trial", "linux/arm64"
    )
    assert "platform=linux%2Farm64" in route and "pull=0" in route and body
    # Request serialization is not a build or permission to use an amd64 base.
    assert "RUN " not in render_dockerfile(spec).decode()
    raw = spec.model_dump()
    raw["container_platform"] = known("linux/arm64", "static target declaration").model_dump()
    arm = ContainerHarnessSpecification.model_validate(raw)
    assert arm.container_platform.value.value == "linux/arm64"


def test_core_rejects_budget_below_declared_agent_requirement(container_inputs):
    agent, target, host, _, _ = container_inputs
    actual = AgentAnalyzer().analyze(FIXTURE, operational_requirements=agent.requirements)
    profile = ROS2RuntimeProfile(image_reference="ros@sha256:" + "b" * 64)
    with pytest.raises(ValueError, match="RESOURCE_REQUIREMENTS"):
        ros2_specification(actual, host, target, profile, FIXTURE)


def test_ros_natural_preparation_keeps_draft_until_confirmation(
    container_inputs, tmp_path, monkeypatch
):
    from tests.unit.test_guided_preparation import guided as guided_fixture
    from tests.unit.test_natural_preparation import parser, payload

    fixture = guided_fixture.__wrapped__(container_inputs, tmp_path, monkeypatch)
    guided = next(fixture)
    try:
        natural = parser(guided, payload(cpu="2", ram="512MiB", entrypoint="app.py"))
        before = guided.state.draft.model_dump_json()
        review = natural.propose("ROS 2 Jazzy 합성 센서 Agent를 CPU 2코어, RAM 512MiB로 준비해줘")
        assert guided.state.draft.model_dump_json() == before
        assert guided.session.state.preparation_proposal.status == "PENDING"
        assert review
    finally:
        try:
            next(fixture)
        except StopIteration:
            pass
