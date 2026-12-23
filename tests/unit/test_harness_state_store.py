"""Local SQLite atomicity, integrity and ownership boundaries; no runtime backend."""

import os
import sqlite3
from pathlib import Path

import pytest
from tests.integration.test_persistent_recovery import create

from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


@pytest.fixture
def database(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    return directory / "state.sqlite"


def test_empty_store_roundtrip_schema_and_permissions(database):
    store, workflow = create(database)
    try:
        state = store.load()
        assert state.clock == workflow.clock.now()
        assert state.execution_evidence == "SIMULATED"
        assert not state.real_execution_authorized
        assert database.stat().st_mode & 0o777 == 0o600
        assert database.parent.stat().st_mode & 0o777 == 0o700
        assert store._connection.execute("PRAGMA user_version").fetchone() == (1,)
    finally:
        store.close()


def test_transaction_rollback_keeps_old_generation_and_state(database):
    store, _ = create(database)
    try:
        before, generation = store.load(), store.generation
        db = store._connection
        db.execute(
            "CREATE TRIGGER injected_failure BEFORE UPDATE ON snapshot BEGIN SELECT RAISE(ABORT, 'fixture'); END"
        )
        with pytest.raises(HarnessStateError, match="COMMIT_FAILED"):
            store.save(before, operation="CHECKPOINT")
        assert not db.in_transaction
        assert store.load() == before
        assert store.generation == generation
        assert db.execute("SELECT count(*) FROM commits").fetchone()[0] == generation
    finally:
        store.close()


def test_second_owner_rejected_until_close(database):
    first = SQLiteHarnessStateStore(database)
    try:
        with pytest.raises(HarnessStateError, match="ALREADY_OWNED"):
            SQLiteHarnessStateStore(database)
    finally:
        first.close()
    with SQLiteHarnessStateStore(database) as second:
        assert second.load() is None


@pytest.mark.parametrize("version", [0, 2, 999])
def test_no_implicit_schema_migration(database, version):
    store, _ = create(database)
    store.close()
    db = sqlite3.connect(database)
    db.execute(f"PRAGMA user_version={version}")
    db.close()
    before = database.read_bytes()
    with pytest.raises(HarnessStateError, match="SCHEMA_VERSION_UNSUPPORTED"):
        SQLiteHarnessStateStore(database)
    assert database.read_bytes() == before


@pytest.mark.parametrize("content", [b"not a database", b"SQLite format 3\0" + b"\0" * 200])
def test_corruption_detected_without_replacement(database, content):
    database.write_bytes(content)
    database.chmod(0o600)
    with pytest.raises(HarnessStateError):
        SQLiteHarnessStateStore(database)
    assert database.read_bytes() == content


def test_missing_snapshot_is_not_empty_success(database):
    store, _ = create(database)
    store._connection.execute("DELETE FROM snapshot")
    try:
        with pytest.raises(HarnessStateError, match="SNAPSHOT_MISSING"):
            store.load()
    finally:
        store.close()


@pytest.mark.parametrize(
    "table,column,value",
    [
        ("snapshot", "payload", "{}"),
        ("commits", "payload_sha", "a" * 64),
        ("commits", "previous", "b" * 64),
    ],
)
def test_state_and_commit_chain_tamper_detected(database, table, column, value):
    store, _ = create(database)
    store._connection.execute(f"UPDATE {table} SET {column}=?", (value,))
    try:
        with pytest.raises(HarnessStateError, match="TAMPERED"):
            store.load()
    finally:
        store.close()


def test_relative_and_traversal_paths_rejected(database):
    for path in (Path("relative.sqlite"), database.parent / ".." / "private" / "other.sqlite"):
        with pytest.raises(HarnessStateError, match="PATH_INVALID"):
            SQLiteHarnessStateStore(path)


@pytest.mark.parametrize("target", ["database", "parent", "ancestor"])
def test_symlink_paths_blocked(database, tmp_path, target):
    original = tmp_path / "untouched"
    original.write_bytes(b"source")
    if target == "database":
        database.symlink_to(original)
        path = database
    elif target == "parent":
        linked = tmp_path / "linked"
        linked.symlink_to(database.parent, target_is_directory=True)
        path = linked / database.name
    else:
        linked = tmp_path / "ancestor"
        linked.symlink_to(tmp_path, target_is_directory=True)
        path = linked / "private" / database.name
    with pytest.raises(HarnessStateError):
        SQLiteHarnessStateStore(path)
    assert original.read_bytes() == b"source"


def test_hardlinked_database_blocked(database, tmp_path):
    original = tmp_path / "original"
    original.write_bytes(b"untouched")
    original.chmod(0o600)
    os.link(original, database)
    with pytest.raises(HarnessStateError, match="FILE_UNSAFE"):
        SQLiteHarnessStateStore(database)
    assert original.read_bytes() == b"untouched"


@pytest.mark.parametrize("mode", [0o755, 0o770, 0o777])
def test_shared_directory_rejected(database, mode):
    database.parent.chmod(mode)
    with pytest.raises(HarnessStateError, match="PRIVATE_DIRECTORY_REQUIRED"):
        SQLiteHarnessStateStore(database)
    assert not database.exists()


def test_database_mode_not_silently_fixed(database):
    store, _ = create(database)
    store.close()
    database.chmod(0o644)
    with pytest.raises(HarnessStateError, match="FILE_UNSAFE"):
        SQLiteHarnessStateStore(database)
    assert database.stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_sidecar_symlink_blocked(database, tmp_path, suffix):
    store, _ = create(database)
    original = tmp_path / "source"
    original.write_bytes(b"preserve")
    Path(str(database) + suffix).symlink_to(original)
    try:
        with pytest.raises(HarnessStateError, match="JOURNAL_UNSAFE"):
            store.load()
        assert original.read_bytes() == b"preserve"
    finally:
        store.close()


def test_parent_replacement_after_open_blocks_commit(database):
    store, _ = create(database)
    state = store.load()
    moved = database.parent.with_name("old-private")
    database.parent.rename(moved)
    database.parent.mkdir(mode=0o700)
    try:
        with pytest.raises(HarnessStateError, match="DIRECTORY_REPLACED"):
            store.save(state, operation="CHECKPOINT")
        assert not database.exists()
    finally:
        store.close()


def test_database_inode_replacement_blocks_commit(database):
    store, _ = create(database)
    state = store.load()
    database.rename(database.with_suffix(".old"))
    database.write_bytes(b"other")
    database.chmod(0o600)
    try:
        with pytest.raises(HarnessStateError, match="PATH_CHANGED"):
            store.save(state, operation="CHECKPOINT")
        assert database.read_bytes() == b"other"
    finally:
        store.close()


def test_snapshot_size_limit_is_fail_closed(database, monkeypatch):
    store, _ = create(database)
    state, generation = store.load(), store.generation
    monkeypatch.setattr("adaptive_agent_harness.storage.harness_state.MAX_STATE_BYTES", 10)
    try:
        with pytest.raises(HarnessStateError, match="SIZE_LIMIT"):
            store.save(state, operation="CHECKPOINT")
        assert store.generation == generation
    finally:
        store.close()


def test_closed_store_cannot_be_reused(database):
    store = SQLiteHarnessStateStore(database)
    store.close()
    with pytest.raises(HarnessStateError, match="CLOSED"):
        store.load()
