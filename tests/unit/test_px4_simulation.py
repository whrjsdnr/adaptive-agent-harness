"""No Docker/SITL execution: approved-image session, mounts, failure and recovery."""

import hashlib
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from tests.unit.test_edge_porting import inspection
from tests.unit.test_px4_local_runtime_image import local_case as local_case

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4 import PX4TelemetryState
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.porting.px4 import px4_environment, px4_specification
from adaptive_agent_harness.runtime.docker import CommandResult, RuntimeFailure
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.px4_simulation import (
    PX4SimulationDockerCLI,
    run_simulation,
    simulation_requests,
)
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

FIXTURES = Path(__file__).absolute().parents[1] / "fixtures"


@pytest.fixture
def simulation_case(local_case, container_inputs, tmp_path, monkeypatch):
    _, profile, proof, image = local_case
    old, target, host, _, _ = container_inputs
    agent = AgentAnalyzer().analyze(
        FIXTURES / "px4_telemetry_agent", operational_requirements=old.requirements
    )
    spec, support = px4_specification(
        agent,
        host,
        target,
        profile,
        FIXTURES / "px4_telemetry_agent",
        simulation_supervisor=(FIXTURES / "px4_simulation/supervisor.py").read_bytes(),
    )
    project = tmp_path / "project"
    support_root = project / "artifacts/support"
    support_root.mkdir(parents=True)
    support_root.parent.chmod(0o700)
    for name, raw in support.items():
        (support_root / name).write_bytes(raw)
    accepted = project / "artifacts/acceptance.json"
    accepted.write_text(
        json.dumps(
            dict(
                status="RUNTIME_OCI_IMAGE_VERIFIED",
                image_id=proof.image_id,
                source_manifest_sha256=proof.bundle_manifest_sha256,
            )
        )
    )
    scope = PX4SimulationSession(
        session_id=uuid4(),
        run_id=uuid4(),
        project_root=str(project),
        execution_root=str(project / "artifacts/run"),
        support_root=str(support_root),
        profile=profile,
        specification=spec,
        support_sha256={k: hashlib.sha256(v).hexdigest() for k, v in support.items()},
        implementation_sha256=implementation_hash(),
        acceptance_receipt_path=str(accepted),
        acceptance_receipt_sha256=hashlib.sha256(accepted.read_bytes()).hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    request, cleanup = simulation_requests(scope)

    def grant(action, subject):
        return IntegrationApproval(
            action=action,
            subject_sha256=content_hash(subject),
            approved_by="Mock only",
            status="APPROVED",
            review_sha256="f" * 64,
            expires_at=scope.expires_at,
        )

    grants = dict(
        session_approval=grant(IntegrationAction.SESSION_OPEN, scope.model_dump(mode="json")),
        execute_approval=grant(IntegrationAction.EXECUTE, request),
        cleanup_approval=grant(IntegrationAction.TERMINATE, cleanup),
    )
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.px4_simulation.os.sched_getaffinity", lambda _: set((0, 1))
    )
    read_text = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda p, *a, **kw: (
            "MemAvailable: 8388608 kB\n" if str(p) == "/proc/meminfo" else read_text(p, *a, **kw)
        ),
    )
    store = SQLiteHarnessStateStore((project / "artifacts/session.sqlite").resolve())
    store.save(
        PX4TelemetryState(
            session_id=scope.session_id, profile=profile, source_sha256=spec.agent_source_sha256
        ),
        operation="CHECKPOINT",
    )
    yield scope, image, grants, store
    store.close()


def test_prebuilt_preview_needs_no_build_and_exact_readonly_mount(simulation_case):
    scope, _, _, _ = simulation_case
    runtime = PX4SimulationDockerCLI(scope)
    args = runtime.create_arguments(
        runtime.name,
        scope.profile.local_runtime.image_id,
        scope.specification,
        px4_environment(scope.profile),
    )
    assert args[args.index("--pull") + 1] == "never"
    assert "--read-only" in args and "--init" in args
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--mount") + 1].endswith("dst=/opt/harness,readonly")
    for action in (runtime.build, runtime.remove_image):
        with pytest.raises(ValueError, match="FORBIDDEN"):
            action()
    with pytest.raises(ValueError, match="FOREIGN"):
        runtime.command(["rm", "foreign"], cwd=Path("/"))


@pytest.mark.parametrize("fault", ["source", "extra", "symlink"])
def test_support_tampering_blocks_before_create(simulation_case, fault):
    scope, _, grants, store = simulation_case
    path = Path(scope.support_root) / "simulation_supervisor.py"
    if fault == "source":
        path.write_text("changed")
    elif fault == "extra":
        (path.parent / "extra").write_text("x")
    else:
        path.unlink()
        path.symlink_to("/etc/passwd")
    with pytest.raises(ValueError):
        run_simulation(scope, store=store, **grants)
    assert not Path(scope.execution_root).exists()


@pytest.mark.parametrize("fault", ["requested", "expired", "wrong_review", "wrong_subject"])
def test_no_session_activation_without_exact_grants(simulation_case, fault):
    scope, _, grants, store = simulation_case
    g = grants["session_approval"]
    changes = {
        "requested": {"status": "REQUESTED"},
        "expired": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
        "wrong_review": {"review_sha256": "e" * 64},
        "wrong_subject": {"subject_sha256": "e" * 64},
    }[fault]
    grants["session_approval"] = g.model_copy(update=changes)
    with pytest.raises(ValueError):
        run_simulation(scope, store=store, **grants)
    assert store.load().stage == "PREPARED"
    assert not Path(scope.execution_root).exists()


class FakeSimulation(PX4SimulationDockerCLI):
    def __init__(self, scope, image, failure):
        super().__init__(scope)
        self.image = image
        self.failure = failure
        self.exists = False
        self.removed = False

    def command(self, args, **kw):
        if args[:2] == ["image", "inspect"]:
            return CommandResult(json.dumps([self.image]).encode(), b"", False)
        if args[0] == "ps":
            return CommandResult(b"owned" if self.exists else b"", b"", False)
        raise AssertionError(args)

    def create(self, *_):
        self.exists = True

    def verify_policy(self, *_):
        if self.failure == "policy":
            raise ValueError("POLICY_MISMATCH")

    def start(self, *_):
        if self.failure == "crash":
            raise ValueError("FIRST_START_ERROR")
        if self.failure == "timeout":
            raise TimeoutError("SIMULATION_TIMEOUT")

    def inspect(self, *_):
        return {"State": {"Running": False, "ExitCode": 0, "OOMKilled": self.failure == "oom"}}

    def logs(self, *_):
        from adaptive_agent_harness.benchmark.ros2 import PROBES

        p = self.scope.profile
        report = dict(
            workload_id=str(p.workload_id),
            profile_sha256=content_hash(p.model_dump(mode="json")),
            evidence="MEASURED",
            start_ns=1,
            finish_ns=1_000_000_001,
            resource_probes={k: True for k in PROBES},
            events=[
                dict(
                    topic=t.topic,
                    ros_type=t.ros_type,
                    receive_id=n + 1,
                    timestamp_us=100,
                    received_monotonic_ns=100,
                    payload_sha256="a" * 64,
                    state_sha256="b" * 64,
                    valid=True,
                )
                for n, t in enumerate(p.topics)
            ],
        )
        if self.failure == "topic":
            report["events"] = report["events"][:-1]
        raw = json.dumps(
            dict(
                telemetry=report,
                first_failure=None,
                cleanup=[{"component": k, "clean": True} for k in ("gazebo", "px4", "dds", "ros")],
            )
        ).encode()
        return CommandResult(raw, b"", False)

    def remove(self, *_):
        if self.failure == "cleanup":
            raise ValueError("CLEANUP_ERROR")
        self.removed = True
        self.exists = False


@pytest.mark.parametrize("failure", [None, "policy", "crash", "cleanup", "topic", "timeout", "oom"])
def test_single_durable_attempt_cleanup_and_sqlite_resume(simulation_case, failure):
    scope, image, grants, store = simulation_case
    runtime = FakeSimulation(scope, image, failure)
    receipt = run_simulation(scope, store=store, runtime=runtime, **grants)
    assert receipt["status"] == ("LIVE_VALIDATED" if failure is None else "BLOCKED")
    assert store.load().stage == ("COMPLETED" if failure is None else "BLOCKED")
    assert runtime.removed == (failure != "cleanup")
    if failure == "crash":
        assert receipt["first_failure"]["reason"] == "FIRST_START_ERROR"
    if failure == "cleanup":
        assert receipt["cleanup_failure"]["reason"] == "CLEANUP_ERROR"
    with pytest.raises(ValueError, match="ALREADY_USED"):
        run_simulation(scope, store=store, runtime=runtime, **grants)
    if failure is None:
        for t in receipt["result"]["topics"]:
            assert t["absolute_latency_ms"] is None and t["source_sequence_missing"] is None
    stage = store.load().stage
    store.close()
    with SQLiteHarnessStateStore(store.path, read_only=True) as resumed:
        assert resumed.load().stage == stage


def test_supervisor_import_inert_order_and_no_control_commands():
    spec = importlib.util.spec_from_file_location(
        "session_supervisor", FIXTURES / "px4_simulation/supervisor.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = module.commands("a" * 64)
    assert [name for name, _ in rows] == ["gazebo", "px4", "dds", "ros"]
    assert rows[0][1][2:4] == ["-s", "-r"]
    assert not any(word in ("arm", "offboard", "commander") for _, argv in rows for word in argv)
    assert module.reap([]) == []


@pytest.mark.parametrize("fault", [None, "writable", "source", "ipc", "memory", "network", "owner"])
def test_bound_mount_does_not_weaken_generic_docker_policy(simulation_case, monkeypatch, fault):
    scope, _, _, _ = simulation_case
    runtime = PX4SimulationDockerCLI(scope)
    data = inspection(scope.specification)
    data.update(Image=scope.profile.local_runtime.image_id)
    data["Config"]["Labels"] = {
        "org.adaptive-harness.run": runtime.name,
        "org.adaptive-harness.simulation-session": str(scope.session_id),
    }
    data["HostConfig"].update(IpcMode="private", CgroupnsMode="private", Init=True)
    bind = {
        "Type": "bind",
        "Source": scope.support_root,
        "Destination": "/opt/harness",
        "RW": False,
    }
    data["Mounts"].append(bind)
    if fault == "writable":
        bind["RW"] = True
    if fault == "source":
        bind["Source"] = "/etc"
    if fault == "ipc":
        data["HostConfig"]["IpcMode"] = "host"
    if fault == "memory":
        data["HostConfig"]["Memory"] *= 2
    if fault == "network":
        data["HostConfig"]["NetworkMode"] = "host"
    if fault == "owner":
        data["Config"]["Labels"] = {}
    monkeypatch.setattr(runtime, "inspect", lambda _: data)
    if fault:
        with pytest.raises(RuntimeFailure):
            runtime.verify_policy(runtime.name, scope.specification)
    else:
        runtime.verify_policy(runtime.name, scope.specification)


def test_sqlite_write_failure_prevents_dispatch(simulation_case, monkeypatch):
    scope, image, grants, store = simulation_case
    runtime = FakeSimulation(scope, image, None)
    monkeypatch.setattr(
        store, "save", lambda *a, **k: (_ for _ in ()).throw(OSError("AUDIT_UNAVAILABLE"))
    )
    with pytest.raises(OSError, match="AUDIT_UNAVAILABLE"):
        run_simulation(scope, store=store, runtime=runtime, **grants)
    assert not runtime.exists
    receipt = json.loads((Path(scope.execution_root) / "receipt.json").read_text())
    assert receipt["status"] == "BLOCKED" and receipt["dispatched"] is False


def test_receipt_write_failure_blocks_sqlite_success(simulation_case, monkeypatch):
    scope, image, grants, store = simulation_case
    runtime = FakeSimulation(scope, image, None)
    original = Path.open

    def fail(path, *a, **kw):
        if path == Path(scope.execution_root) / "receipt.json":
            raise OSError("RECEIPT_UNAVAILABLE")
        return original(path, *a, **kw)

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(OSError, match="RECEIPT_UNAVAILABLE"):
        run_simulation(scope, store=store, runtime=runtime, **grants)
    assert runtime.removed and store.load().stage == "BLOCKED"
