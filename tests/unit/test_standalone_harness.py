"""Synthetic contracts and POSIX launcher tests; never run Docker or a real Agent."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.unit.test_px4_local_runtime_image import local_case as local_case
from tests.unit.test_simulation_incubation import historical_live_case as historical_live_case
from tests.unit.test_simulation_incubation import simulation_request as simulation_request

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.px4_simulation import (
    PX4SimulationSession,
    SimulationResourcePolicy,
)
from adaptive_agent_harness.contracts.user_incubation import (
    AgentRegistrationInput,
    HardwareRegistration,
)
from adaptive_agent_harness.orchestration.simulation_incubation import (
    checkpoint_simulation,
    prepare_simulation_incubation,
)
from adaptive_agent_harness.orchestration.user_incubation import (
    create_project,
    generate_harness,
    load_project,
    register_agent,
    register_hardware,
)
from adaptive_agent_harness.porting.px4 import px4_environment
from adaptive_agent_harness.runtime import standalone_agent_entry as worker
from adaptive_agent_harness.runtime.standalone import StandaloneDockerCLI, run_standalone


@pytest.fixture
def prepared(historical_live_case, simulation_request):
    _, state, old_path, receipt_path, _ = historical_live_case
    q = simulation_request
    old = PX4SimulationSession.model_validate_json(old_path.read_bytes())
    base = Path("tests/fixtures/px4_simulation/supervisor.py").read_bytes()
    copied = Path(q.project_root) / "tests/fixtures/px4_simulation"
    copied.mkdir(parents=True)
    (copied / "supervisor.py").write_bytes(base)
    profile_hash = content_hash(q.runtime.model_dump(mode="json"))
    argv = (
        "/usr/bin/python3",
        "-B",
        "-u",
        "/opt/agent/app.py",
        "--role",
        "reader",
        "--profile",
        "/opt/harness/px4-profile.json",
        "--profile-sha256",
        profile_hash,
    )
    support = {
        "px4-profile.json": q.runtime.model_dump_json().encode(),
        "simulation_supervisor.py": base,
        "ros2_policy_probe.py": b"# synthetic policy",
        "gz": b"synthetic CLI; never executed",
        "telemetry_reader.py": Path(q.agent.source_root, "app.py").read_bytes(),
        "simulation-resource-policy.json": SimulationResourcePolicy().model_dump_json().encode(),
    }
    root = Path(old.support_root)
    root.mkdir()
    for name, raw in support.items():
        (root / name).write_bytes(raw)
    hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in support.items()}
    old = PX4SimulationSession.model_validate(
        {
            **old.model_dump(mode="json"),
            "support_sha256": hashes,
            "specification": {
                **old.specification.model_dump(mode="json"),
                "support_files": hashes,
                "argv": [
                    *old.specification.argv,
                    "--resource-policy",
                    "/opt/harness/simulation-resource-policy.json",
                ],
            },
            "resource_policy": SimulationResourcePolicy().model_dump(mode="json"),
            "minimum_available_bytes": 2 * 1024**3,
        }
    )
    (receipt_path.parent.parent / "session-scope.json").write_text(old.model_dump_json())
    prior = json.loads(Path(q.phase13_report_path).read_text())
    prior["evidence_paths"] = {"successful_live_receipt": str(receipt_path)}
    Path(q.phase13_report_path).write_text(json.dumps(prior))
    accepted = Path(q.project_root) / "artifacts/qualified-image.json"
    accepted.write_bytes(Path(q.acceptance_receipt_path).read_bytes())
    q = q.model_copy(
        update={
            "phase13_report_sha256": hashlib.sha256(
                Path(q.phase13_report_path).read_bytes()
            ).hexdigest(),
            "agent": q.agent.model_copy(update={"argv": argv}),
            "harness_request": q.harness_request.model_copy(update={"argv": argv}),
            "acceptance_receipt_path": str(accepted),
        }
    )
    template = Path(q.project_root) / "template"
    template.mkdir(mode=0o700)
    checkpoint_simulation(prepare_simulation_incubation(q), template / "state.sqlite")
    path = create_project(
        Path(q.project_root),
        Path(q.project_root) / "artifacts/standalone",
        "Synthetic Standalone contract",
    )
    register_agent(
        path,
        AgentRegistrationInput(
            origin="FIXTURE",
            kind="ROS2",
            source_root=q.agent.source_root,
            entrypoint="app.py",
            argv=argv,
            image=q.harness_request.image,
            requirements=q.agent.requirements,
            input_topics=q.agent.input_topics,
            output_schema=q.agent.output_schema,
            network_required=known(False, "Synthetic isolated fixture"),
            source_complete=known(True, "Synthetic closure"),
        ),
    )
    register_hardware(path, HardwareRegistration(target=q.target))
    s = generate_harness(
        path, cpu=2.0, ram_bytes=3 * 1024**3, host=q.host, runtime_state=template / "state.sqlite"
    )
    review_path = Path(s.simulation_review_path)
    review = json.loads(review_path.read_text())
    return path, s, review_path, review


def test_generated_specification_is_exact_executable_scope_and_manifest(prepared):
    path, s, review_path, review = prepared
    scope = PX4SimulationSession.model_validate_json(Path(review["scope_path"]).read_bytes())
    assert scope.specification == s.harness.specification
    assert scope.standalone_support
    assert review["budget"]["max_runs"] == 1
    runtime = StandaloneDockerCLI(scope, review)
    assert (
        runtime.create_arguments(
            runtime.name,
            scope.profile.local_runtime.image_id,
            scope.specification,
            px4_environment(scope.profile),
        )
        == review["exact_create_argv"]
    )
    assert not (review_path.parent / "authority.sqlite").exists()
    assert not Path(scope.execution_root).exists()
    assert load_project(path).reports.audit[-1].kind == "RESPONSE"
    assert (
        Path(s.harness.package_directory, "agent/app.py").read_bytes()
        == Path(s.agent.source_root, "app.py").read_bytes()
    )


@pytest.mark.parametrize("change", ["agent", "tool", "package", "command", "mount"])
def test_tampered_inputs_and_policy_are_rejected(prepared, change, monkeypatch):
    _, s, _, review = prepared
    scope = PX4SimulationSession.model_validate_json(Path(review["scope_path"]).read_bytes())
    runtime = StandaloneDockerCLI(scope, review)
    if change == "mount":
        monkeypatch.setattr(
            runtime,
            "owned",
            lambda: {
                "Mounts": [
                    {"Type": "bind", "Source": "/foreign", "Destination": "/opt/agent", "RW": True}
                ]
            },
        )
        with pytest.raises(ValueError, match="MOUNTS"):
            runtime.verify_policy(runtime.name, scope.specification)
        return
    if change == "command":
        runtime.review = {**review, "exact_create_argv": ["unreviewed"]}
        with pytest.raises(ValueError, match="COMMAND"):
            runtime.create_arguments(
                runtime.name,
                scope.profile.local_runtime.image_id,
                scope.specification,
                px4_environment(scope.profile),
            )
        return
    target = {
        "agent": Path(s.agent.source_root) / "app.py",
        "tool": Path(review["tools_root"]) / "gz",
        "package": Path(s.harness.package_directory) / "harness.yaml",
    }[change]
    if change == "tool":
        target.chmod(0o755)  # Mutate only this test's private fixture.
    target.write_bytes(b"changed")
    with pytest.raises((ValueError, RuntimeError)):
        runtime.verify_inputs()


@pytest.mark.parametrize(
    "grant_problem", ["missing", "requested", "wrong_sha", "expired", "wrong_subject"]
)
def test_invalid_approval_cannot_activate_authority(prepared, grant_problem):
    _, _, path, review = prepared
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    grants = tuple(
        IntegrationApproval(
            action=a,
            status="APPROVED",
            subject_sha256=content_hash(review),
            review_sha256=sha,
            approved_by="SYNTHETIC_UNIT_ONLY",
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
        )
        for a in review["required_actions"]
    )
    if grant_problem == "missing":
        grants = grants[:2]
    elif grant_problem == "requested":
        grants = (grants[0].model_copy(update={"status": "REQUESTED"}), *grants[1:])
    elif grant_problem == "wrong_sha":
        grants = (grants[0].model_copy(update={"review_sha256": "a" * 64}), *grants[1:])
    elif grant_problem == "expired":
        grants = (
            grants[0].model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}),
            *grants[1:],
        )
    else:
        grants = (grants[0].model_copy(update={"subject_sha256": "a" * 64}), *grants[1:])
    with pytest.raises(ValueError):
        run_standalone(path, sha, grants)
    assert not (path.parent / "authority.sqlite").exists()
    assert not (path.parent / "policy.json").exists()


def test_dispatch_failure_consumes_reservation_and_cannot_reset(prepared, monkeypatch):
    from adaptive_agent_harness.runtime import standalone
    from adaptive_agent_harness.runtime.simulation_development import SimulationDevelopmentAuthority

    _, _, path, review = prepared
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    grants = tuple(
        IntegrationApproval(
            action=a,
            status="APPROVED",
            subject_sha256=content_hash(review),
            review_sha256=sha,
            approved_by="SYNTHETIC_UNIT_ONLY",
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
        )
        for a in review["required_actions"]
    )

    def fail_without_docker(*args, **kwargs):
        raise RuntimeError("SYNTHETIC_DISPATCH_FAILURE")

    monkeypatch.setattr(standalone, "run_simulation", fail_without_docker)
    with pytest.raises(RuntimeError, match="SYNTHETIC_DISPATCH_FAILURE"):
        run_standalone(path, sha, grants)
    policy = standalone.StandaloneSessionPolicy.model_validate_json(
        (path.parent / "policy.json").read_bytes()
    )
    authority = SimulationDevelopmentAuthority(path.parent / "authority.sqlite", policy)
    try:
        snapshot = authority.snapshot()
        assert snapshot["used"] == 1 and snapshot["halted"] and not snapshot["pending"]
        assert snapshot["chain_verified"]
    finally:
        authority.close()
    original = (path.parent / "authority.sqlite").read_bytes()
    with pytest.raises(ValueError, match="ALREADY_ACTIVATED"):
        run_standalone(path, sha, grants)
    assert (path.parent / "authority.sqlite").read_bytes() == original


def test_historical_inspection_checks_physical_audit_and_accepted_payload(prepared):
    from adaptive_agent_harness.porting.runtime_build_session import (
        append_attempt_audit,
        verify_attempt_audit,
    )
    from adaptive_agent_harness.runtime.simulation_development import SimulationDevelopmentAuthority
    from adaptive_agent_harness.runtime.standalone import (
        StandaloneSessionPolicy,
        inspect_standalone,
    )

    _, _, path, review = prepared
    root = path.parent
    scope = PX4SimulationSession.model_validate_json(Path(review["scope_path"]).read_bytes())
    execution = Path(scope.execution_root)
    execution.mkdir()
    audit_path = execution / "resource-audit.sqlite3"
    append_attempt_audit(audit_path, {"synthetic_unit_only": True})
    accepted = {"resource_audit": verify_attempt_audit(audit_path, 1)}
    raw_path = execution / "receipt.json"
    raw_path.write_text(json.dumps({"host_observation": {"audit": {"committed": 1}}}))
    raw_sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    review_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    policy = StandaloneSessionPolicy(
        authority="EXPLICIT_USER_AUTONOMOUS_SIMULATION",
        project_root=scope.project_root,
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
        review_sha256=review_sha,
        review_subject_sha256=content_hash(review),
    )
    (root / "policy.json").write_text(policy.model_dump_json())
    authority = SimulationDevelopmentAuthority(root / "authority.sqlite", policy, create=True)
    try:
        authority.reserve(scope, rationale="Synthetic unit evidence; no Docker dispatch")
        authority.settle(scope.run_id, receipt_sha256=raw_sha)
        authority.complete(raw_sha)
        ledger = authority.snapshot()
    finally:
        authority.close()
    evidence_path = Path(review["project_state"]).parent / "standalone-live-evidence.json"
    evidence_path.write_text(
        json.dumps(
            {
                **accepted,
                "raw_receipt_path": str(raw_path),
                "raw_receipt_sha256": raw_sha,
                "review_path": str(path),
                "review_sha256": review_sha,
            }
        )
    )
    evidence_sha = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    result = {
        "ledger": ledger,
        "project_evidence_sha256": evidence_sha,
        "raw_receipt_sha256": raw_sha,
        "status": "STANDALONE_HARNESS_VERIFIED",
        "review_sha256": review_sha,
        "accepted": accepted,
    }
    result_path = root / "session-receipt.json"
    result_path.write_text(json.dumps(result))
    assert inspect_standalone(path, evidence_sha) == result
    result["accepted"]["resource_audit"]["events"] = 999
    result_path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="PROJECT_EVIDENCE_CHANGED"):
        inspect_standalone(path, evidence_sha)
    result["accepted"]["resource_audit"]["events"] = 1
    result_path.write_text(json.dumps(result))
    append_attempt_audit(audit_path, {"unexpected_extra_event": True})
    with pytest.raises(ValueError, match="AUDIT_COUNT_MISMATCH"):
        inspect_standalone(path, evidence_sha)


@pytest.mark.parametrize("outcome", ["success", "exit", "timeout"])
def test_launcher_reaps_only_synthetic_child_and_preserves_exit(tmp_path, monkeypatch, outcome):
    original_path = Path
    kernel = tmp_path / "kernel"
    kernel.mkdir()
    for key, value in {
        "cpu.max": "200000 100000",
        "memory.max": str(3 * 1024**3),
        "memory.swap.max": "0",
        "pids.max": "128",
    }.items():
        (kernel / key).write_text(value)

    def mapped(*args):
        path = original_path(*args)
        if str(path).startswith("/sys/fs/cgroup/"):
            return kernel / path.name
        if str(path).startswith("/work/"):
            return tmp_path / path.name
        return path

    monkeypatch.setattr(worker, "Path", mapped)
    monkeypatch.setattr(
        worker, "checked_json", lambda _: {"argv": ["synthetic child"], "timeout_seconds": 0.05}
    )
    monkeypatch.setattr(worker, "verify_binding", lambda _: {"fixture": "synthetic"})

    def fake_exec(*_):
        if outcome == "timeout":
            __import__("time").sleep(2)
        os._exit(7 if outcome == "exit" else 0)

    monkeypatch.setattr(os, "execvpe", fake_exec)
    code = worker.main()
    data = json.loads((tmp_path / "standalone-agent.json").read_text())
    assert data["child_reaped"]
    assert data["final_cpu_seconds"] >= 0
    assert data["timeout"] == (outcome == "timeout")
    assert code == (0 if outcome == "success" else 7 if outcome == "exit" else 1)
    with pytest.raises(ChildProcessError):
        os.waitpid(-1, os.WNOHANG)
