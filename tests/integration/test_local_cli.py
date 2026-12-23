"""Read-only CLI over Mock checkpoints; no Agent, process, Docker or network."""

import hashlib
import json
import os
import sqlite3
from uuid import uuid4

import pytest
from tests.integration.test_central_management import add, central
from tests.integration.test_mock_workflow import observation
from tests.integration.test_mock_workflow import prepared as prepared

from adaptive_agent_harness.cli import main
from adaptive_agent_harness.contracts.persistence import PersistentHarnessState
from adaptive_agent_harness.orchestration.management import CentralHarnessManager
from adaptive_agent_harness.orchestration.recovery import PersistentMockWorkflow
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


@pytest.fixture
def database(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    return directory / "central.sqlite"


@pytest.fixture
def checkpoint(database, prepared):
    store, manager = central(database)
    key, req = add(manager, prepared[1])
    assert manager.dispatch_next() == key
    manager.advance(60)
    manager.set_observation(key, observation(manager, key, risk="high"))
    manager.tick()
    manager.advance(66)
    assert manager.snapshot(key).reporting.freshness == "STALE"
    # Registration only: distinct unknown Harness; no source execution.
    unknown = manager.register_harness(
        harness_id=uuid4(), agent_id=req.plan.context.agent_id, resource_budget=req.limits
    )
    state = store.load()
    store.close()
    return database, req.plan.context.harness_id, unknown.harness_id, state


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "command",
    [
        ["status"],
        ["harness", "list"],
        ["harness", "inspect"],
        ["host", "resources"],
        ["security", "reports"],
        ["security", "stale"],
        ["audit", "list"],
    ],
)
def test_each_command_json_and_table_preserves_db(checkpoint, capsys, command):
    path, harness, _, state = checkpoint
    command = [*command, str(harness)] if command[-1] == "inspect" else command
    before, metadata = digest(path), path.stat()
    assert main([*command, "--db", str(path), "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["read_only"] is True
    assert output["as_of"] == state.clock.isoformat()
    assert output["host_liveness"] == "UNKNOWN"
    assert output["scope"] == "RECORDED_SIMULATED_CHECKPOINT"
    assert output["phase6a"] == {"installation": "BLOCKED", "overall": "INCONCLUSIVE"}
    assert main(["--db", str(path), *command]) == 0
    text = capsys.readouterr().out
    assert "읽기 전용" in text and "UNKNOWN" in text
    assert digest(path) == before
    assert path.stat().st_mtime_ns == metadata.st_mtime_ns
    assert path.stat().st_mode == metadata.st_mode
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]


def test_stale_unknown_reservations_and_safe_output(checkpoint, capsys):
    path, harness, unknown, state = checkpoint
    assert main(["--db", str(path), "--json", "harness", "list"]) == 0
    raw = capsys.readouterr().out
    rows = {r["harness_id"]: r for r in json.loads(raw)["data"]}
    assert rows[str(harness)]["recorded_execution_state"] == "RUNNING"
    assert rows[str(harness)]["execution_state"] == "UNKNOWN"
    assert rows[str(harness)]["reserved_cpu_cores"] == 2
    assert rows[str(harness)]["reserved_ram_bytes"] == 2**30
    assert rows[str(harness)]["recorded_freshness"] == "STALE"
    assert rows[str(harness)]["reported_risk"] == "high"
    assert rows[str(harness)]["current_risk"] == "UNKNOWN"
    assert rows[str(unknown)]["last_report_id"] is None
    assert rows[str(unknown)]["recorded_freshness"] == "UNKNOWN"
    assert state.workflows[0].request.plan.agent.source.root not in raw
    assert "fixtures" not in raw and "authentication_requirement" not in raw
    assert main(["security", "stale", "--db", str(path), "--json"]) == 0
    assert [r["harness_id"] for r in json.loads(capsys.readouterr().out)["data"]] == [str(harness)]


def test_read_only_reuses_public_manager_queries_without_resume_or_checkpoint(
    checkpoint, monkeypatch
):
    path, harness, _, _ = checkpoint

    def forbidden(*args, **kwargs):
        pytest.fail("Query must not resume, checkpoint, run or poll")

    monkeypatch.setattr(PersistentMockWorkflow, "resume", forbidden)
    monkeypatch.setattr(PersistentMockWorkflow, "_checkpoint", forbidden)
    before = digest(path)
    with SQLiteHarnessStateStore(path, read_only=True) as store:
        manager = CentralHarnessManager.inspect_read_only(store)
        recorded = store.load()
        assert manager.harness_status(harness).registration.harness_id == harness
        assert manager.list_harnesses()
        assert manager.host_status(recorded.management.host_id).resources.reserved_cpu_cores == 2
        assert manager.unknown_harnesses()
        assert tuple(manager.recent_audit()) == tuple(reversed(recorded.reports.audit))[:100]
        for mutation in (
            lambda: manager.advance(1),
            lambda: manager.dispatch_next(),
            lambda: manager.cancel(recorded.workflows[0].request.plan.context.workflow_id),
            lambda: manager.confirm_termination(
                uuid4(), expected_request_sha256="a" * 64, exit_code=0
            ),
        ):
            with pytest.raises(HarnessStateError, match="READ_ONLY"):
                mutation()
        with pytest.raises(HarnessStateError, match="READ_ONLY"):
            store.save(recorded, operation="CHECKPOINT")
        with pytest.raises(sqlite3.OperationalError):
            store._connection.execute("DELETE FROM snapshot")
    assert digest(path) == before


def test_writer_busy_has_no_effect_on_running_manager(database, capsys):
    store, manager = central(database)
    try:
        before, generation = digest(database), store.generation
        assert main(["status", "--db", str(database), "--json"]) == 2
        error = json.loads(capsys.readouterr().err)
        assert error["error"]["code"] == "STATE_DB_BUSY"
        assert store.generation == generation and digest(database) == before
        manager.advance(1)  # Reader failure did not disrupt the owning writer.
        assert store.generation > generation
    finally:
        store.close()


def test_multiple_readers_and_writer_exclusion(database):
    store, _ = central(database)
    store.close()
    with SQLiteHarnessStateStore(database, read_only=True) as first:
        with SQLiteHarnessStateStore(database, read_only=True) as second:
            assert first.load() == second.load()
            with pytest.raises(HarnessStateError, match="ALREADY_OWNED"):
                SQLiteHarnessStateStore(database)
    with SQLiteHarnessStateStore(database) as writer:
        assert writer.load() is not None


@pytest.mark.parametrize(
    "command",
    [
        ["status"],
        ["harness", "list"],
        ["host", "resources"],
        ["security", "reports"],
        ["security", "stale"],
        ["audit", "list"],
    ],
)
def test_initialized_empty_store_does_not_create_registry(database, command, capsys):
    SQLiteHarnessStateStore(database).close()  # Test setup only; CLI cannot create this.
    before = digest(database)
    assert main([*command, "--db", str(database), "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["database_status"] == "EMPTY" and output["as_of"] is None
    assert digest(database) == before


def test_nonexistent_database_is_never_created(database, capsys):
    assert main(["--db", str(database), "status", "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "STATE_DB_NOT_FOUND"
    assert list(database.parent.iterdir()) == []


@pytest.mark.parametrize(
    "damage,code",
    [
        ("corrupt", "STATE_DB_OPEN_FAILED"),
        ("schema", "STATE_SCHEMA_VERSION_UNSUPPORTED"),
        ("audit", "STATE_AUDIT_TAMPERED"),
        ("snapshot", "STATE_SNAPSHOT_TAMPERED"),
        ("blob", "STATE_DB_CORRUPT"),
        ("journal", "STATE_DB_RECOVERY_REQUIRED"),
    ],
)
def test_invalid_databases_fail_closed_without_repair(checkpoint, capsys, damage, code):
    path, _, _, _ = checkpoint
    if damage == "corrupt":
        path.write_bytes(b"not sqlite")
    elif damage == "journal":
        path.with_name(path.name + "-journal").write_bytes(b"unrecovered")
        path.with_name(path.name + "-journal").chmod(0o600)
    else:
        with sqlite3.connect(path) as db:
            if damage == "schema":
                db.execute("PRAGMA user_version=999")
            elif damage == "audit":
                db.execute("UPDATE audit SET digest=? WHERE sequence=1", ("b" * 64,))
            elif damage == "blob":
                db.execute(
                    "UPDATE audit SET payload=? WHERE sequence=1", (sqlite3.Binary(b"private"),)
                )
            else:
                db.execute("UPDATE snapshot SET payload='{}'")
    before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    assert main(["status", "--db", str(path), "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == code
    assert {p.name: p.read_bytes() for p in path.parent.iterdir()} == before


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "parent", "traversal", "mode"])
def test_path_alias_and_permission_attacks(checkpoint, tmp_path, capsys, attack):
    path, _, _, _ = checkpoint
    original = path.read_bytes()
    if attack == "symlink":
        alias = path.parent / "link.sqlite"
        alias.symlink_to(path)
    elif attack == "hardlink":
        alias = path.parent / "hard.sqlite"
        os.link(path, alias)
    elif attack == "parent":
        parent = tmp_path / "alias"
        parent.symlink_to(path.parent, target_is_directory=True)
        alias = parent / path.name
    elif attack == "traversal":
        alias = path.parent / ".." / path.parent.name / path.name
    else:
        path.chmod(0o644)
        alias = path
    assert main(["status", "--db", str(alias)]) == 2
    assert capsys.readouterr().err
    assert path.read_bytes() == original


def test_invalid_ids_limits_and_sensitive_arguments_are_not_echoed(checkpoint, capsys):
    path, _, _, _ = checkpoint
    before = digest(path)
    for command in (
        ["harness", "inspect", str(uuid4())],
        ["audit", "list", "--limit", "0"],
        ["audit", "list", "--limit", "513"],
        ["harness", "inspect", "private-token-value"],
        ["status", "--password", "private-token-value"],
    ):
        assert main([*command, "--db", str(path), "--json"]) == 2
        output = capsys.readouterr()
        assert not output.out and "private-token-value" not in output.err
        assert "error" in json.loads(output.err)
    assert digest(path) == before


def test_legacy_workflow_cannot_be_implicitly_upgraded(database, capsys):
    from tests.integration.test_persistent_recovery import create

    store, _ = create(database)
    store.close()
    before = digest(database)
    assert main(["status", "--db", str(database), "--json"]) == 2
    assert "CENTRAL_REGISTRY_MISSING" in capsys.readouterr().err
    assert digest(database) == before


def test_uri_metacharacters_are_literal_not_connection_options(database, capsys):
    path = database.parent / "state #?mode=rw%20.sqlite"
    store, _ = central(path)
    store.close()
    before = digest(path)
    assert main(["--db", str(path), "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["database_status"] == "OK"
    assert digest(path) == before


def test_empty_file_and_missing_options_fail_without_initializing(database, capsys):
    database.touch(mode=0o600)
    for args in (["status"], ["status", "--db", str(database)], ["harness"]):
        assert main([*args, "--json"]) == 2
        assert not capsys.readouterr().out
    assert database.read_bytes() == b""


def test_wal_header_rejected_before_sqlite_can_create_sidecars(database, capsys):
    SQLiteHarnessStateStore(database).close()
    connection = sqlite3.connect(database)
    assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    connection.close()
    assert [p.name for p in database.parent.iterdir()] == [database.name]
    before = digest(database)
    assert main(["status", "--db", str(database), "--json"]) == 2
    assert (
        json.loads(capsys.readouterr().err)["error"]["code"] == "STATE_DB_READ_JOURNAL_UNSUPPORTED"
    )
    assert digest(database) == before
    assert [p.name for p in database.parent.iterdir()] == [database.name]


def test_full_audit_checkpoint_can_be_queried_without_memory_audit_writes(checkpoint, monkeypatch):
    from adaptive_agent_harness.storage.reporting import MemorySecurityReportStore

    path, harness, _, state = checkpoint
    data = state.model_dump()
    data["reports"]["max_audit"] = len(state.reports.audit)
    data["reports"]["sources"][0].update(last_host="QUEUED", stale=False)
    with SQLiteHarnessStateStore(path) as writer:
        writer.save(PersistentHarnessState.model_validate(data), operation="CHECKPOINT")
    before = digest(path)

    def forbidden(*args, **kwargs):
        pytest.fail("Read-only queries must not append even an in-memory Audit")

    monkeypatch.setattr(MemorySecurityReportStore, "append", forbidden)
    with SQLiteHarnessStateStore(path, read_only=True) as store:
        manager = CentralHarnessManager.inspect_read_only(store)
        assert manager.harness_status(harness).report_freshness == "STALE"
        source = next(iter(manager.collector._sources.values()))
        assert source.last_host == "QUEUED" and source.stale is False
        assert len(manager.recent_audit()) == len(state.reports.audit)
        assert store.load().reports.audit == state.reports.audit
    assert digest(path) == before
