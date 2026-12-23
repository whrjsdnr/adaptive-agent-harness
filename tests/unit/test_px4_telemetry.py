"""PX4 read-only boundaries and failure/recovery contracts; no ROS, PX4 or Gazebo."""

import hashlib
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.benchmark.px4 import validate_telemetry
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4 import (
    MESSAGE_TYPES,
    PX4TelemetryProfile,
    PX4TelemetryState,
    PX4TopicBinding,
    TelemetryRuntimeEvidence,
)
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.px4 import (
    MockPX4TelemetryAdapter,
    checkpoint_telemetry,
    message_definition_hash,
    require_px4_scope,
    telemetry_progress,
)
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

FIXTURE = Path(__file__).absolute().parents[1] / "fixtures/px4_telemetry_agent"


def profile():
    return PX4TelemetryProfile(
        image_reference="docker.io/px4io/px4-sitl-gazebo-ros2@sha256:" + "a" * 64,
        firmware_revision="a" * 40,
        messages_revision="b" * 40,
        message_evidence="EXPECTED_FROM_FIRMWARE",
        topics=tuple(
            PX4TopicBinding(
                key=k,
                message_version=0 if k == "vehicle_attitude" else 1,
                definition_sha256="c" * 64,
                firmware_definition_sha256="c" * 64,
            )
            for k in MESSAGE_TYPES
        ),
    )


def report(p):
    from adaptive_agent_harness.benchmark.ros2 import PROBES

    events = []
    for n in range(3):
        for binding in p.topics:
            events.append(
                dict(
                    topic=binding.topic,
                    ros_type=binding.ros_type,
                    receive_id=len(events) + 1,
                    timestamp_us=100 + n,
                    received_monotonic_ns=1_000_000_000 + n * 100_000_000,
                    payload_sha256=str(n) * 64,
                    state_sha256="a" * 64,
                    valid=True,
                    publisher_sequence=None,
                )
            )
    return dict(
        resource_probes={key: True for key in PROBES},
        workload_id=str(p.workload_id),
        profile_sha256=content_hash(p.model_dump(mode="json")),
        evidence="SIMULATED",
        start_ns=0,
        finish_ns=2_000_000_000,
        events=events,
    )


def encoded(value):
    return json.dumps(value, allow_nan=False).encode()


def test_four_topics_version_suffix_and_no_fake_clock_or_loss():
    p = profile()
    m = validate_telemetry(encoded(report(p)), p)
    assert m.status == "MOCK_VALIDATED" and not m.execution_authority
    assert p.topics[0].topic == "/fmu/out/vehicle_status_v1"
    assert p.topics[2].topic == "/fmu/out/vehicle_attitude"
    for t in m.topics:
        assert t.received == t.valid == 3
        assert t.absolute_latency_ms is None and t.source_sequence_missing is None
        assert t.clock_status == "UNKNOWN_UNSYNCHRONIZED"
        assert t.interarrival_p50_ms == 100


@pytest.mark.parametrize(
    "failure",
    [
        "PX4_EXITED",
        "DDS_AGENT_EXITED",
        "ROS_NODE_CRASH",
        "TOPIC_TIMEOUT",
        "TYPE_MISMATCH",
        "CONTAINER_TIMEOUT",
        "RESOURCE_VIOLATION",
        "CLEANUP_FAILED",
    ],
)
def test_failures_stay_blocked_and_preserve_metrics(failure):
    p = profile()
    r = report(p)
    r["failure"] = failure
    result = validate_telemetry(encoded(r), p)
    assert result.status == "BLOCKED" and result.error_code == failure
    assert result.topics[0].received == 3


@pytest.mark.parametrize("case", ["topic", "type", "id", "clock", "profile", "extra", "capture"])
def test_tampered_telemetry_rejected(case):
    p = profile()
    r = report(p)
    if case == "topic":
        r["events"][0]["topic"] = "/fmu/in/vehicle_command"
    if case == "type":
        r["events"][0]["ros_type"] = "px4_msgs/msg/BatteryStatus"
    if case == "id":
        r["events"][1]["receive_id"] = 1
    if case == "clock":
        r["events"][0]["received_monotonic_ns"] = 9_000_000_000
    if case == "profile":
        r["profile_sha256"] = "d" * 64
    if case == "extra":
        r["execute_command"] = "commander arm"
    if case == "capture":
        r["events"] = r["events"] * 1000
    with pytest.raises((ValueError, ValidationError)):
        validate_telemetry(encoded(r), p)


@pytest.mark.parametrize("case", ["duplicate", "regression", "invalid", "missing", "capture_limit"])
def test_bad_metrics_never_accepted(case):
    p = profile()
    r = report(p)
    if case == "duplicate":
        r["events"][4].update(timestamp_us=100, payload_sha256="0" * 64)
    if case == "regression":
        r["events"][4]["timestamp_us"] = 1
    if case == "invalid":
        r["events"][0]["valid"] = False
    if case == "missing":
        r["events"] = [e for e in r["events"] if e["topic"] != p.topics[0].topic]
    if case == "capture_limit":
        r["dropped_after_capture_limit"] = 1
    assert validate_telemetry(encoded(r), p).status == "BLOCKED"


def test_wire_schema_and_network_policy_are_exact():
    assert message_definition_hash(b"uint64 timestamp # us\n\n") == message_definition_hash(
        b"uint64 timestamp\n"
    )
    assert message_definition_hash(b"uint64 timestamp\n") != message_definition_hash(
        b"uint32 timestamp\n"
    )
    with pytest.raises(ValidationError, match="TRANSLATION"):
        PX4TopicBinding(
            key="vehicle_status",
            message_version=1,
            definition_sha256="a" * 64,
            firmware_definition_sha256="b" * 64,
        )
    raw = profile().model_dump(mode="json")
    raw["network"] = "host"
    with pytest.raises(ValidationError):
        PX4TelemetryProfile.model_validate(raw)
    raw = profile().model_dump(mode="json")
    raw["topics"].append(raw["topics"][0])
    with pytest.raises(ValidationError):
        PX4TelemetryProfile.model_validate(raw)


def test_mock_adapter_disconnect_recovery_and_flight_operations_denied():
    p = profile()
    adapter = MockPX4TelemetryAdapter(p, lambda: encoded(report(p)))
    assert adapter.observe().error_code == "DDS_NOT_CONNECTED"
    assert adapter.connect().status == "OK" and adapter.observe().evidence.value == "SIMULATED"
    assert adapter.send_action({"arming": True}).status == "UNSUPPORTED"
    assert adapter.step().status == adapter.reset().status == "UNSUPPORTED"
    adapter.disconnect()
    assert adapter.observe().status == "ERROR"
    adapter.connect()
    assert adapter.observe().status == "OK"


def test_full_core_builder_sqlite_mock_and_replay_block(container_inputs, tmp_path):
    old_agent, target, host, _, _ = container_inputs
    p = profile()
    agent = AgentAnalyzer().analyze(FIXTURE, operational_requirements=old_agent.requirements)
    spec, support = PortingManager().plan_px4_telemetry_harness(agent, host, target, p, FIXTURE)
    assert spec.compatibility.verdict.value == "FIT"
    assert spec.network.effective_network_mode == "none" and spec.security.pids_limit == 128
    package = ContainerHarnessBuilder().build(
        spec, agent, target, host, output_root=tmp_path, support_files=support
    )
    ContainerHarnessBuilder().verify(package.directory)
    assert "RUN " not in (package.directory / "Dockerfile").read_text()
    directory = tmp_path / "session"
    directory.mkdir(mode=0o700)
    db = directory / "state.sqlite"
    with SQLiteHarnessStateStore(db) as store:
        store.save(
            PX4TelemetryState(profile=p, source_sha256=agent.source.content_sha256),
            operation="CHECKPOINT",
        )
        result = checkpoint_telemetry(store, encoded(report(p)))
        assert result.status == "MOCK_VALIDATED"
        with pytest.raises(ValueError, match="ALREADY_USED"):
            checkpoint_telemetry(store, encoded(report(p)))
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    view = telemetry_progress(db)
    assert view["recorded_stage"] == "COMPLETED" and view["current_liveness"] == "UNKNOWN"
    assert not view["execution_authority"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_receipt_storage_failure_cannot_become_success(tmp_path, monkeypatch):
    p = profile()
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    with SQLiteHarnessStateStore(directory / "state.sqlite") as store:
        store.save(PX4TelemetryState(profile=p, source_sha256="a" * 64), operation="CHECKPOINT")
        monkeypatch.setattr(
            store, "save", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        )
        with pytest.raises(OSError):
            checkpoint_telemetry(store, encoded(report(p)))
        assert store.load().stage == "PREPARED"


def test_expired_requested_and_different_approval_do_not_execute():
    request = {"kind": "PX4_TELEMETRY", "flight_control": False}
    for status, expiry, digest in [
        ("REQUESTED", datetime.now(UTC) + timedelta(hours=1), content_hash(request)),
        ("APPROVED", datetime.now(UTC) - timedelta(seconds=1), content_hash(request)),
        ("APPROVED", datetime.now(UTC) + timedelta(hours=1), "a" * 64),
    ]:
        approval = IntegrationApproval(
            action=IntegrationAction.EXECUTE,
            status=status,
            expires_at=expiry,
            subject_sha256=digest,
            approved_by="test only",
        )
        with pytest.raises(ValueError):
            require_px4_scope(approval, request, IntegrationAction.EXECUTE)


def runtime_for(p):
    request = {
        "kind": "PX4_TELEMETRY",
        "run_id": "test-run",
        "output": "/test",
        "profile_sha256": content_hash(p.model_dump(mode="json")),
        "image_reference": p.image_reference,
        "implementation_sha256": implementation_hash(),
        "source_sha256": "a" * 64,
    }
    cleanup = {"run_id": "test-run", "output": "/test"}

    def grant(action, subject):
        return IntegrationApproval(
            action=action,
            subject_sha256=content_hash(subject),
            approved_by="Synthetic runtime attestation unit test only",
            review_sha256="f" * 64,
            status="APPROVED",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    return TelemetryRuntimeEvidence(
        approval=grant(IntegrationAction.EXECUTE, request),
        cleanup_approval=grant(IntegrationAction.TERMINATE, cleanup),
        request=request,
        cleanup_request=cleanup,
        exit_code=0,
        timeout=False,
        oom=False,
        policy_verified=True,
        children_reaped=True,
        container_removed=True,
        image_definitions_verified=True,
    )


def test_guest_cannot_self_attest_measured_result():
    p = profile()
    r = report(p)
    r["evidence"] = "MEASURED"
    assert validate_telemetry(encoded(r), p).error_code == "APPROVED_RUNTIME_ATTESTATION_REQUIRED"
    assert validate_telemetry(encoded(r), p, runtime=runtime_for(p)).status == "BLOCKED"


@pytest.mark.parametrize(
    "field,value",
    [
        ("exit_code", 1),
        ("timeout", True),
        ("oom", True),
        ("policy_verified", False),
        ("children_reaped", False),
        ("container_removed", False),
        ("image_definitions_verified", False),
    ],
)
def test_external_runtime_safety_is_not_replaced_by_exit_zero(field, value):
    p = profile().model_copy(update={"message_evidence": "IMAGE_DEFINITIONS_VERIFIED"})
    r = report(p)
    r["evidence"] = "MEASURED"
    runtime = runtime_for(p)
    assert validate_telemetry(encoded(r), p, runtime=runtime).status == "LIVE_VALIDATED"
    assert (
        validate_telemetry(encoded(r), p, runtime=runtime.model_copy(update={field: value})).status
        == "BLOCKED"
    )


def test_fixture_import_is_inert_and_invalid_quaternion_is_recorded():
    spec = importlib.util.spec_from_file_location("px4_fixture", FIXTURE / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (
        module.summarize("vehicle_attitude", SimpleNamespace(q=[float("nan"), 0, 0, 0]))[0] is False
    )

    class Float32Like:
        def __float__(self):
            return 1.0

    # A non-JSON-native scalar must be converted before payload hashing.
    assert module.summarize("vehicle_attitude", SimpleNamespace(q=[Float32Like(), 0, 0, 0]))[0]
    assert (
        module.summarize("battery_status", SimpleNamespace(connected=True, voltage_v=float("inf")))[
            0
        ]
        is False
    )


def test_px4_runtime_tag_translation_and_unrelated_tag_denied():
    from uuid import uuid4

    from adaptive_agent_harness.runtime.px4 import PX4DockerCLI

    adapter = object.__new__(PX4DockerCLI)
    run_id = uuid4()
    adapter.approval = SimpleNamespace(run_id=run_id)
    assert adapter._tag(f"adaptive-baseline:{run_id}") == f"aah-phase12-{run_id}:trial"
    with pytest.raises(ValueError, match="NOT_APPROVED"):
        adapter._tag(f"adaptive-baseline:{uuid4()}")


def test_px4_runtime_preserves_raw_json_before_generic_log_redaction(monkeypatch):
    import time

    from adaptive_agent_harness.runtime.docker import CommandResult
    from adaptive_agent_harness.runtime.px4 import PX4DockerCLI

    adapter = object.__new__(PX4DockerCLI)
    expected = b'{"timestamp_us": 12345}'

    def finish(name, limit, deadline):
        assert 0 < deadline - time.monotonic() <= 5
        return CommandResult(expected, b"")

    monkeypatch.setattr(adapter, "finish_logs", finish)
    assert adapter.logs("aah-test", 1024).stdout == expected
    assert adapter.raw_telemetry == expected


def test_live_dispatch_is_not_available_from_mock_state(tmp_path):
    from adaptive_agent_harness.porting.px4 import run_approved_telemetry

    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    with SQLiteHarnessStateStore(directory / "session.sqlite") as store:
        store.save(
            PX4TelemetryState(profile=profile(), source_sha256="a" * 64), operation="CHECKPOINT"
        )
        with pytest.raises(ValueError, match="ADAPTER_REQUIRED"):
            run_approved_telemetry(
                store,
                object(),
                Path("/unused"),
                request={},
                cleanup_request={},
                execute_approval=None,
                build_approval=None,
                cleanup_approval=None,
                agent=None,
                host=None,
                target=None,
                plan=None,
            )
        assert store.load().stage == "PREPARED"


@pytest.mark.parametrize("failure", [False, True])
def test_scoped_runner_mock_end_to_end_and_failed_dispatch_persisted(
    container_inputs, tmp_path, monkeypatch, failure
):
    from uuid import uuid4

    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.contracts.runtime import BaselinePlan
    from adaptive_agent_harness.orchestration.baseline import BaselineRunner
    from adaptive_agent_harness.porting.px4 import run_approved_telemetry
    from adaptive_agent_harness.runtime.px4 import PX4DockerCLI

    old, target, host, _, _ = container_inputs
    p = profile().model_copy(update={"message_evidence": "IMAGE_DEFINITIONS_VERIFIED"})
    agent = AgentAnalyzer().analyze(FIXTURE, operational_requirements=old.requirements)
    spec, support = PortingManager().plan_px4_telemetry_harness(agent, host, target, p, FIXTURE)
    package = ContainerHarnessBuilder().build(
        spec, agent, target, host, output_root=tmp_path, support_files=support
    )
    private = tmp_path / "session"
    private.mkdir(mode=0o700)
    run_id = uuid4()
    request = dict(
        kind="PX4_TELEMETRY",
        flight_control=False,
        run_id=str(run_id),
        output=str(private / f"run-{run_id}"),
        source_sha256=agent.source.content_sha256,
        image_reference=p.image_reference,
        profile_sha256=content_hash(p.model_dump(mode="json")),
        implementation_sha256=implementation_hash(),
    )
    cleanup = dict(request)

    def grant(action):
        return IntegrationApproval(
            action=action,
            subject_sha256=content_hash(request),
            approved_by="Mock dispatch only",
            status="APPROVED",
            review_sha256="f" * 64,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    execute, build, terminate = (
        grant(a)
        for a in (IntegrationAction.EXECUTE, IntegrationAction.BUILD, IntegrationAction.TERMINATE)
    )
    plan = BaselinePlan(
        input_sha256="e" * 64,
        timeout_seconds=150,
        build_timeout_seconds=60,
        log_limit_bytes=1048576,
    )
    runtime = object.__new__(PX4DockerCLI)
    runtime.raw_telemetry = encoded(report(p))
    runtime.approval = SimpleNamespace(
        run_id=run_id,
        execution=SimpleNamespace(approval_id=execute.approval_id),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        pids_budget=128,
        resource_budget=SimpleNamespace(cpu_cores=2, ram_bytes=p.ram_bytes),
        max_run_seconds=150,
        max_build_seconds=60,
    )
    calls = []

    def mocked_run(*args, **kwargs):
        calls.append(kwargs["run_id"])
        if failure:
            raise OSError("simulated receipt failure")
        return (
            SimpleNamespace(
                runtime=SimpleNamespace(
                    exit_code=known(0, "Mock exit"),
                    timed_out=False,
                    oom_killed=known(False, "Mock"),
                    limits_verified=known(True, "Mock"),
                    telemetry_errors=(),
                    termination_confirmed=True,
                    cleanup_verified=True,
                    cleanup_errors=(),
                    logs_truncated=False,
                    error_code=None,
                )
            ),
        )

    monkeypatch.setattr(BaselineRunner, "run", mocked_run)
    read_text = Path.read_text

    def memory(path, *args, **kwargs):
        return (
            "MemAvailable: 5000000 kB\n"
            if path == Path("/proc/meminfo")
            else read_text(path, *args, **kwargs)
        )

    monkeypatch.setattr(Path, "read_text", memory)
    with SQLiteHarnessStateStore(private / "state.sqlite") as store:
        store.save(
            PX4TelemetryState(profile=p, source_sha256=agent.source.content_sha256),
            operation="CHECKPOINT",
        )
        kwargs = dict(
            request=request,
            cleanup_request=cleanup,
            execute_approval=execute,
            build_approval=build,
            cleanup_approval=terminate,
            agent=agent,
            host=host,
            target=target,
            plan=plan,
        )
        if failure:
            with pytest.raises(OSError):
                run_approved_telemetry(store, runtime, package.directory, **kwargs)
        else:
            assert (
                run_approved_telemetry(store, runtime, package.directory, **kwargs).status
                == "MOCK_VALIDATED"
            )
        state = store.load()
        assert state.stage == ("BLOCKED" if failure else "COMPLETED")
        assert [e.kind for e in state.reports.audit] == ["REQUEST", "RESPONSE"]
        with pytest.raises(ValueError, match="ALREADY_USED"):
            run_approved_telemetry(store, runtime, package.directory, **kwargs)
        assert calls == [run_id]


@pytest.mark.parametrize("case", ["missing", "false", "source_sequence"])
def test_measured_guest_cannot_omit_kernel_policy_or_invent_upstream_sequence(case):
    p = profile().model_copy(update={"message_evidence": "IMAGE_DEFINITIONS_VERIFIED"})
    r = report(p)
    r["evidence"] = "MEASURED"
    if case == "missing":
        r["resource_probes"] = {}
    if case == "false":
        r["resource_probes"]["memory_max"] = False
    if case == "source_sequence":
        r["events"][0]["publisher_sequence"] = 12
        with pytest.raises(ValueError, match="SEQUENCE_NOT_DEFINED"):
            validate_telemetry(encoded(r), p, runtime=runtime_for(p))
    else:
        assert (
            validate_telemetry(encoded(r), p, runtime=runtime_for(p)).error_code
            == "PX4_GUEST_POLICY_UNVERIFIED"
        )
