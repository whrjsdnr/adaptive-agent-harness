"""Offline crash windows; injected daemon observations are not Docker evidence."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from tests.unit.test_integrated_platform import integrated as integrated_fixture

from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.runtime_recovery import RuntimeObservation
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.runtime.reconnection import DockerReconnection
from adaptive_agent_harness.storage.harness_state import HarnessStateError


@pytest.fixture
def integrated(container_inputs, tmp_path):
    yield from integrated_fixture.__wrapped__(container_inputs, tmp_path)


def grant(execution):
    return IntegrationApproval(
        status="APPROVED",
        action=IntegrationAction.RECONCILE,
        subject_sha256=execution.subject_sha256,
        approved_by="offline fixture",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )


def restart(integrated):
    platform, execution, record, runtime, available = integrated
    platform.submit(execution)
    platform.dispatch_next(availability=available)
    platform.close()
    runtime.exited.set()
    assert platform._handles[execution.context.run_id]._done.wait(4)
    restored = IntegratedHarnessPlatform.resume(platform.store)
    return restored, execution, record


def observation(decision="REATTACHABLE"):
    now = datetime.now(UTC)
    return RuntimeObservation(
        decision=decision,
        observed_at=now,
        reason="OFFLINE_FIXTURE",
        container_id="container-id",
        image_id="sha256:" + "d" * 64,
        started_at=now - timedelta(seconds=3),
        finished_at=now if decision == "TERMINATED_CONFIRMED" else None,
        exit_code=0 if decision == "TERMINATED_CONFIRMED" else None,
        oom_killed=False if decision == "TERMINATED_CONFIRMED" else None,
        evidence_sha256="e" * 64,
    )


def factory(result):
    class Observer:
        def __init__(self, *args, **kwargs):
            pass

        def reconcile_observation(self):
            return result

        def start(self):
            pytest.fail("Recovery must not start")

        def stop(self):
            pytest.fail("Reconciliation must not stop")

    return Observer


def test_intent_labels_before_start_and_append_only_journal(integrated):
    platform, execution, _, runtime, available = integrated
    platform.submit(execution)
    row = platform.store.load().runs[0]
    assert [e.stage for e in row.recovery.journal] == ["EXECUTION_INTENT"]
    assert runtime.additional_labels["aah.intent"] == row.recovery.identity.digest
    platform.dispatch_next(availability=available)
    stages = [e.stage for e in platform.store.load().runs[0].recovery.journal]
    assert stages[:3] == ["EXECUTION_INTENT", "RESOURCE_RESERVED", "START_REQUESTED"]
    runtime.exited.set()
    assert platform._handles[execution.context.run_id]._done.wait(4)
    platform.poll(execution.context.run_id)
    state = platform.store.load()
    assert state.runs[0].recovery.journal[-1].stage == "RESOURCE_RELEASED"
    altered = state.runs[0].model_copy(update={"recovery": None})
    with pytest.raises(HarnessStateError, match="JOURNAL_REWRITE"):
        platform.store.save(state.model_copy(update={"runs": (altered,)}), operation="RECONCILE")
    assert platform.store.load() == state


def test_dry_run_no_write_no_release_and_approval_required(integrated):
    platform, execution, _ = restart(integrated)
    before = platform.store.path.read_bytes()
    result = platform.recover_runtime(
        execution.context.run_id, recovery_factory=factory(observation())
    )
    assert result.decision == "REATTACHABLE"
    assert platform.store.path.read_bytes() == before
    assert platform.host.list()[0].state == "UNKNOWN"
    with pytest.raises(ValueError, match="RECOVERY_APPROVAL_REQUIRED"):
        platform.recover_runtime(execution.context.run_id, dry_run=False)
    platform.close()


@pytest.mark.parametrize("decision", ["UNKNOWN", "CONFLICT", "UNAUTHORIZED"])
def test_unconfirmed_preserves_reservation_and_blocks_dispatch(integrated, decision):
    platform, execution, _ = restart(integrated)
    result = RuntimeObservation(decision=decision, reason="FIXTURE", observed_at=datetime.now(UTC))
    platform.recover_runtime(
        execution.context.run_id,
        dry_run=False,
        approval=grant(execution),
        recovery_factory=factory(result),
    )
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    with pytest.raises(ValueError, match="RECONCILIATION_REQUIRED"):
        platform.dispatch_next(availability=integrated[-1])
    platform.close()


def test_reattach_reuses_reservation_and_release_once(integrated):
    platform, execution, _ = restart(integrated)
    for _ in range(2):
        platform.recover_runtime(
            execution.context.run_id,
            dry_run=False,
            approval=grant(execution),
            recovery_factory=factory(observation()),
        )
    assert platform.host.list()[0].state == "RUNNING"
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    for _ in range(2):
        platform.recover_runtime(
            execution.context.run_id,
            dry_run=False,
            approval=grant(execution),
            recovery_factory=factory(observation("TERMINATED_CONFIRMED")),
        )
    assert platform.host.resource_snapshot().reserved_cpu_cores == 0
    saved = platform.store.load()
    assert sum(e.stage == "RESOURCE_RELEASED" for e in saved.runs[0].recovery.journal) == 1
    platform.close()


def test_db_failure_before_release_preserves_durable_reservation(integrated, monkeypatch):
    platform, execution, _ = restart(integrated)
    previous = platform.store.load()

    def fail(*args, **kwargs):
        raise OSError("fixture")

    monkeypatch.setattr(platform.store, "save", fail)
    with pytest.raises(OSError):
        platform.recover_runtime(
            execution.context.run_id,
            dry_run=False,
            approval=grant(execution),
            recovery_factory=factory(observation("TERMINATED_CONFIRMED")),
        )
    assert platform.store.load() == previous
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    with pytest.raises(ValueError, match="SESSION_UNAVAILABLE"):
        platform.dispatch_next(availability=integrated[-1])
    platform.close()


def fake_observer(integrated, monkeypatch, *, missing_id=False, state=None, label_change=False):
    platform, execution, record, runtime, _ = integrated
    platform.submit(execution)
    row = (
        platform.store.load()
        .runs[0]
        .model_copy(
            update={
                "container_id": None if missing_id else "container-id",
                "image_id": "sha256:" + "d" * 64,
                "daemon_id": "fixture-daemon",
                "approval_consumed": True,
            }
        )
    )
    observer = DockerReconnection(row, record)
    monkeypatch.setattr(observer, "_tool_and_daemon", lambda: None)
    labels = dict(runtime.additional_labels)
    if label_change:
        labels["aah.approval"] = "f" * 64
    observer.runtime = SimpleNamespace(
        command=lambda *a, **k: SimpleNamespace(stdout=b"container-id\n"),
        inspect=lambda _: {
            "Id": "container-id",
            "Image": row.image_id,
            "Config": {"Labels": labels},
            "State": state
            or {
                "Running": True,
                "Status": "running",
                "Pid": 42,
                "StartedAt": "2026-10-19T00:00:00Z",
            },
        },
        verify_policy=lambda *a: None,
    )
    return observer


def test_missing_id_discovered_only_with_all_labels(integrated, monkeypatch):
    observer = fake_observer(integrated, monkeypatch, missing_id=True)
    result = observer.reconcile_observation()
    assert result.decision == "REATTACHABLE"
    assert result.container_id == "container-id"
    observer.runtime.inspect = lambda _: {
        "Id": "container-id",
        "Image": observer.row.image_id,
        "Config": {"Labels": {"aah.run": str(observer.row.execution.context.run_id)}},
    }
    assert observer.reconcile_observation().decision == "CONFLICT"


def test_forged_approval_label_is_conflict(integrated, monkeypatch):
    observer = fake_observer(integrated, monkeypatch, label_change=True)
    assert observer.reconcile_observation().decision == "CONFLICT"


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_unavailable_never_terminal(integrated, monkeypatch, missing):
    observer = fake_observer(integrated, monkeypatch)

    def query(*args, **kwargs):
        if not missing:
            raise RuntimeError("fixture daemon unavailable")
        return SimpleNamespace(stdout=b"")

    observer.runtime.command = query
    assert observer.reconcile_observation().decision == "UNKNOWN"
    observer.grant = next(
        a for a in observer.row.execution.approvals if a.action == IntegrationAction.TERMINATE
    )
    if missing:
        assert observer.stop() is False


@pytest.mark.parametrize(
    "field,value",
    [("FinishedAt", None), ("ExitCode", None), ("OOMKilled", None), ("Running", True)],
)
def test_incomplete_exit_is_unknown(integrated, monkeypatch, field, value):
    state = {
        "Running": False,
        "Status": "exited",
        "StartedAt": "2026-10-19T00:00:00Z",
        "FinishedAt": "2026-10-19T00:00:05Z",
        "ExitCode": 0,
        "OOMKilled": False,
    }
    state[field] = value
    observer = fake_observer(integrated, monkeypatch, state=state)
    assert observer.reconcile_observation().decision == "UNKNOWN"


def test_readonly_runtime_cli(integrated, capsys):
    from adaptive_agent_harness.cli import main

    platform, execution, _, _, _ = integrated
    platform.submit(execution)
    path = platform.store.path
    platform.close()
    platform.store.close()
    before = path.read_bytes()
    for command in (
        ["list"],
        ["inspect", str(execution.context.run_id)],
        ["reconcile", "--dry-run"],
        ["orphan", "list"],
        ["recovery", "status"],
    ):
        assert main(["runtime", *command, "--db", str(path), "--json"]) == 0
        capsys.readouterr()
        assert before == path.read_bytes()


def test_expired_and_wrong_scope_approval_do_not_observe(integrated):
    platform, execution, _ = restart(integrated)
    for approval in (
        grant(execution).model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        ),
        grant(execution).model_copy(update={"subject_sha256": "a" * 64}),
    ):
        with pytest.raises(ValueError, match="APPROVAL"):
            platform.recover_runtime(
                execution.context.run_id,
                dry_run=False,
                approval=approval,
                recovery_factory=lambda *a: pytest.fail("No query permitted"),
            )
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    platform.close()


def test_orphan_inventory_is_sticky_no_cleanup(integrated):
    platform, execution, _, _, _ = integrated
    platform.submit(execution)

    class Inventory:
        def __init__(self, *args):
            pass

        def orphan_candidates(self, known):
            assert "orphan-id" not in known
            return (
                {
                    "container_id": "orphan-id",
                    "image_id": "sha256:" + "d" * 64,
                    "ownership_sha256": "c" * 64,
                },
            )

    before = platform.store.path.read_bytes()
    assert platform.inspect_orphans(execution.context.run_id, recovery_factory=Inventory)
    assert platform.store.path.read_bytes() == before
    platform.inspect_orphans(
        execution.context.run_id,
        dry_run=False,
        approval=grant(execution),
        recovery_factory=Inventory,
    )

    class Empty(Inventory):
        def orphan_candidates(self, known):
            return ()

    platform.inspect_orphans(
        execution.context.run_id, dry_run=False, approval=grant(execution), recovery_factory=Empty
    )
    assert len(platform.store.load().orphans) == 1
    with pytest.raises(ValueError, match="RECONCILIATION_REQUIRED"):
        platform.dispatch_next(availability=integrated[-1])


def test_daemon_timeout_classified_unknown(integrated, monkeypatch):
    from adaptive_agent_harness.runtime.docker import RuntimeFailure

    observer = fake_observer(integrated, monkeypatch)

    def fail(*args):
        raise RuntimeFailure("COMMAND_TIMEOUT", "fixture")

    monkeypatch.setattr(observer, "present", fail)
    assert observer.reconcile_observation().decision == "UNKNOWN"


def test_terminal_state_without_all_evidence_contract_rejected():
    with pytest.raises(ValueError, match="EVIDENCE_REQUIRED"):
        RuntimeObservation(
            decision="TERMINATED_CONFIRMED", reason="fixture", observed_at=datetime.now(UTC)
        )


def test_cleanup_requires_matching_durable_termination(integrated):
    platform, execution, _ = restart(integrated)
    result = observation("TERMINATED_CONFIRMED")
    platform.recover_runtime(
        execution.context.run_id,
        dry_run=False,
        approval=grant(execution),
        recovery_factory=factory(result),
    )
    called = []

    class Cleanup(factory(result)):
        def stop(self):
            called.append("exact-owned-exited-container-only")
            return True

    termination = next(a for a in execution.approvals if a.action == IntegrationAction.TERMINATE)
    assert platform.cleanup_recovered_runtime(
        execution.context.run_id, approval=termination, recovery_factory=Cleanup
    )
    assert len(called) == 1
    with pytest.raises(ValueError, match="EVIDENCE_CHANGED"):
        platform.cleanup_recovered_runtime(
            execution.context.run_id, approval=termination, recovery_factory=factory(observation())
        )
    platform.close()


def test_journal_stage_reordering_rejected(integrated):
    platform, execution, _, _, _ = integrated
    platform.submit(execution)
    recovery = platform.store.load().runs[0].recovery
    with pytest.raises(ValueError, match="STAGE_ORDER"):
        recovery.append("START_CONFIRMED", datetime.now(UTC), "c" * 64)


def test_observer_uses_exact_id_nonforce_removal(integrated, monkeypatch):
    observer = fake_observer(integrated, monkeypatch)
    observer.grant = next(
        a for a in observer.row.execution.approvals if a.action == IntegrationAction.TERMINATE
    )
    state = {
        "Running": False,
        "Status": "exited",
        "ExitCode": 0,
        "FinishedAt": "2026-10-19T00:00:05Z",
        "StartedAt": "2026-10-19T00:00:00Z",
        "OOMKilled": False,
    }
    monkeypatch.setattr(observer, "observe", lambda: state)
    monkeypatch.setattr(observer, "present", lambda: False)
    calls = []
    observer.runtime.command = lambda argv, **kw: calls.append(argv) or SimpleNamespace(stdout=b"")
    observer.runtime.remove_image = lambda tag: calls.append(["remove_image", tag])
    assert observer.stop()
    assert calls[0] == ["rm", "--volumes", "container-id"]
    assert not any("--force" in call for call in calls)


def test_legacy_stored_run_remains_readable_without_recovery(integrated):
    from adaptive_agent_harness.contracts.integration import StoredIntegratedRun

    platform, execution, _, _, _ = integrated
    platform.submit(execution)
    value = platform.store.load().runs[0].model_dump(mode="json", exclude={"recovery"})
    legacy = StoredIntegratedRun.model_validate(value)
    assert legacy.recovery is None
    assert "recovery" not in legacy.model_dump(mode="json")


def test_discovered_identity_cannot_change_on_same_handle(integrated, monkeypatch):
    observer = fake_observer(integrated, monkeypatch, missing_id=True)
    assert observer.reconcile_observation().decision == "REATTACHABLE"
    observer.runtime.command = lambda *a, **kw: SimpleNamespace(stdout=b"replacement-id\n")
    assert observer.reconcile_observation().decision == "CONFLICT"
