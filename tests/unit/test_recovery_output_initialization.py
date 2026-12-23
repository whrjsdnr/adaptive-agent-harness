"""Offline output initialization; never invoke Docker or a real Agent."""

import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from adaptive_agent_harness.storage.baseline import (
    JsonResultStore,
    check_output_child,
    create_private_output,
)


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "private"
    path.mkdir(mode=0o700)
    return path


def test_creation_and_legacy_store(root):
    destination = root / "results"
    with pytest.raises(FileNotFoundError):
        JsonResultStore(destination)
    assert check_output_child(root, destination)["status"] == "CREATION_REQUIRED_NOT_RUNTIME_READY"
    assert not destination.exists()
    create_private_output(root, destination)
    store = JsonResultStore(destination)
    store.require_private_directory()
    assert destination.stat().st_mode & 0o777 == 0o700
    assert destination.stat().st_uid == os.getuid()
    with pytest.raises(FileExistsError):
        create_private_output(root, destination)


@pytest.mark.parametrize("kind", ["file", "directory", "symlink", "hardlink"])
def test_collisions(root, kind):
    destination = root / "results"
    original = root / "original"
    original.write_text("preserve")
    if kind == "file":
        destination.write_text("existing")
    elif kind == "directory":
        destination.mkdir()
    elif kind == "symlink":
        destination.symlink_to(original)
    else:
        os.link(original, destination)
    with pytest.raises(FileExistsError):
        create_private_output(root, destination)
    assert original.read_text() == "preserve"


@pytest.mark.parametrize("mode", [0o500, 0o600, 0o770, 0o777])
def test_root_permissions(root, mode):
    root.chmod(mode)
    try:
        with pytest.raises((ValueError, PermissionError)):
            create_private_output(root, root / "results")
    finally:
        root.chmod(0o700)
    assert not (root / "results").exists()


def test_escape_and_symlink_ancestor(root):
    with pytest.raises(ValueError):
        create_private_output(root, root / ".." / "escape")
    alias = root.parent / "alias"
    alias.symlink_to(root, target_is_directory=True)
    with pytest.raises(OSError):
        create_private_output(alias, alias / "results")
    assert not (root / "results").exists()


def test_owner_mismatch(root, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: root.stat().st_uid + 123)
    with pytest.raises(ValueError):
        create_private_output(root, root / "results")


def test_mkdir_permission_denied(root, monkeypatch):
    def deny(*args, **kwargs):
        raise PermissionError("fixture permission denied")

    monkeypatch.setattr(os, "mkdir", deny)
    with pytest.raises(PermissionError):
        create_private_output(root, root / "results")


def test_concurrent_creation(root):
    def attempt():
        try:
            create_private_output(root, root / "results")
            return True
        except FileExistsError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(), range(2))) == [False, True]


def test_root_replacement_during_mkdir(root, monkeypatch):
    original = os.mkdir
    moved = root.with_name("moved")

    def replace(name, mode=0o777, *, dir_fd=None):
        root.rename(moved)
        original(root, 0o700)
        original(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", replace)
    with pytest.raises(ValueError, match="OUTPUT_ROOT_CHANGED"):
        create_private_output(root, root / "results")
    assert not (root / "results").exists()


def load_runner():
    spec = importlib.util.spec_from_file_location(
        "recovery_review", Path("examples/run_recovery_review.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sqlite_failure_prevents_platform_and_runtime(root, monkeypatch):
    runner = load_runner()
    order = []

    class BrokenSQLite:
        def __init__(self, path):
            assert (root / "runtime-results").is_dir()
            store = JsonResultStore(root / "runtime-results")
            store.require_private_directory()
            order.append("result_store_ready")
            raise RuntimeError("SQLITE_FIXTURE_FAILURE")

    def forbidden(*args, **kwargs):
        pytest.fail("Platform/runtime reached after SQLite failure")

    monkeypatch.setattr(runner, "SQLiteHarnessStateStore", BrokenSQLite)
    monkeypatch.setattr(runner, "IntegratedHarnessPlatform", forbidden)
    ticket = SimpleNamespace(output_directory=str(root / "runtime-results"))
    with pytest.raises(RuntimeError, match="SQLITE_FIXTURE_FAILURE"):
        runner.worker({}, None, ticket, None, root)
    assert order == ["result_store_ready"]


def test_sqlite_audit_load_failure_blocks_runtime(root, monkeypatch):
    runner = load_runner()

    class BrokenAudit:
        def __init__(self, path):
            assert (root / "runtime-results").is_dir()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def load(self):
            raise RuntimeError("AUDIT_INVALID")

    monkeypatch.setattr(runner, "SQLiteHarnessStateStore", BrokenAudit)
    monkeypatch.setattr(
        runner, "sample_admission_pool", lambda *args: pytest.fail("Runtime preparation reached")
    )
    ticket = SimpleNamespace(output_directory=str(root / "runtime-results"))
    with pytest.raises(RuntimeError, match="AUDIT_INVALID"):
        runner.worker({}, None, ticket, None, root)
    assert not (root / "initialization.json").exists()


def test_initialization_completes_before_submission(root, monkeypatch):
    runner = load_runner()
    order = []

    class Store:
        def __init__(self, path):
            JsonResultStore(root / "runtime-results").require_private_directory()
            order.append("json_store")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def load(self):
            order.append("sqlite_audit")

    class Platform:
        def __init__(self, *args, **kwargs):
            assert (root / "initialization.json").is_file()
            order.append("platform")

        def register(self, record):
            order.append("register")

        def submit(self, ticket):
            order.append("submit")
            raise RuntimeError("OFFLINE_STOP_BEFORE_DISPATCH")

    monkeypatch.setattr(runner, "SQLiteHarnessStateStore", Store)
    monkeypatch.setattr(runner, "IntegratedHarnessPlatform", Platform)
    monkeypatch.setattr(runner, "sample_admission_pool", lambda *args: None)
    ticket = SimpleNamespace(output_directory=str(root / "runtime-results"))
    with pytest.raises(RuntimeError, match="OFFLINE_STOP_BEFORE_DISPATCH"):
        runner.worker({}, None, ticket, SimpleNamespace(capacity=None), root)
    assert order == ["json_store", "sqlite_audit", "platform", "register", "submit"]
