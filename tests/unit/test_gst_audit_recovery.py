"""Audit latency/locks/dedup and cancellation preserve failure and quarantine bounds."""

import hashlib
import io
import json
import sqlite3
import subprocess
import tarfile
import time

import pytest

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildKitWatchdogPolicy
from adaptive_agent_harness.porting.px4_runtime_image import verify_runtime_image_archive
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit,
    append_attempt_audit_batch,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime import buildx_session
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit
from adaptive_agent_harness.runtime.buildkit_watchdog import claim_build_output, store_build_receipt


def test_batch_durable_chain_has_separate_monotonic_sqlite_stages(tmp_path):
    path = tmp_path / "audit.sqlite"
    timing = append_attempt_audit_batch(path, [{"audit_event_id": f"e{i}"} for i in range(8)])
    assert timing["committed"] == 8
    assert set(timing["stages"]) >= {
        "connect",
        "schema",
        "begin_immediate",
        "select_head",
        "insert",
        "commit",
        "close",
    }
    assert all(s["end"] >= s["start"] and s["seconds"] >= 0 for s in timing["stages"].values())
    assert timing["sqlite_fsync_seconds"] is None  # COMMIT is not a pure fsync measurement.
    assert verify_attempt_audit(path, 8)["chain_verified"]


def test_duplicate_transaction_rolls_back_every_event(tmp_path):
    path = tmp_path / "audit.sqlite"
    append_attempt_audit(path, {"audit_event_id": "same"})
    with pytest.raises(ValueError, match="DUPLICATE"):
        append_attempt_audit_batch(path, [{"audit_event_id": "new"}, {"audit_event_id": "same"}])
    assert verify_attempt_audit(path, 1)["chain_verified"]
    append_attempt_audit(path, {"audit_event_id": "new"})
    assert verify_attempt_audit(path, 2)["chain_verified"]


def test_chain_verifier_detects_duplicate_even_if_dedup_index_was_tampered(tmp_path):
    path = tmp_path / "audit.sqlite"
    append_attempt_audit(path, {"audit_event_id": "same"})
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM audit_event_keys")
    append_attempt_audit(path, {"audit_event_id": "same"})
    with pytest.raises(ValueError, match="DUPLICATE_EVENT"):
        verify_attempt_audit(path, 2)


def test_sqlite_reserved_lock_is_bounded_and_diagnosed(tmp_path):
    path = tmp_path / "audit.sqlite"
    append_attempt_audit(path, {"kind": "first"})
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("BEGIN IMMEDIATE")
    started = time.monotonic()
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            append_attempt_audit(path, {"kind": "blocked"})
        assert time.monotonic() - started < 1
        assert "begin_immediate" in caught.value.audit_timing["stages"]
    finally:
        db.rollback()
        db.close()
    assert verify_attempt_audit(path, 1)["chain_verified"]


def test_over_budget_commit_cannot_be_reported_success(tmp_path, monkeypatch):
    from adaptive_agent_harness.porting import runtime_build_session as module

    now = [0.0]
    original = sqlite3.connect

    class Connection:
        def __init__(self, *a, **kw):
            self.db = original(*a, **kw)

        def __getattr__(self, name):
            return getattr(self.db, name)

        def execute(self, sql, *a):
            result = self.db.execute(sql, *a)
            if sql == "COMMIT":
                now[0] = 8.5
            return result

    monkeypatch.setattr(module.sqlite3, "connect", Connection)
    with pytest.raises(TimeoutError, match="COMMITTED_OVER_DEADLINE") as caught:
        append_attempt_audit_batch(
            tmp_path / "audit.sqlite", [{"kind": "slow"}], clock=lambda: now[0]
        )
    assert caught.value.audit_timing["stages"]["commit"]["seconds"] == 8.5


def test_bounded_queue_batches_and_never_duplicates(tmp_path):
    path = tmp_path / "audit.sqlite"
    writer = QueuedBuildAudit(
        lambda e: append_attempt_audit(path, e),
        BuildKitWatchdogPolicy(),
        batch_sink=lambda events: append_attempt_audit_batch(path, events),
    )
    for i in range(9):
        assert writer.submit({"audit_event_id": str(i)})
    writer.start()
    report = writer.finish(time.monotonic() + 3)
    assert report["drained"] and report["committed"] == 9
    assert max(t["batch_size"] for t in report["timings"]) == 8
    assert verify_attempt_audit(path, 9)["chain_verified"]


def test_duplicate_queue_submission_latches_error():
    writer = QueuedBuildAudit(lambda _: None, BuildKitWatchdogPolicy())
    assert writer.submit({"audit_event_id": "same"})
    assert not writer.submit({"audit_event_id": "same"})
    writer.start()
    assert not writer.finish(time.monotonic() + 2)["drained"]


@pytest.mark.parametrize("kill_fails", [False, True])
def test_audit_failure_is_not_replaced_by_exit_timeout(monkeypatch, kill_fails):
    class Child:
        pid = 2147483647
        returncode = None
        killed = False

        def poll(self):
            return self.returncode

        def terminate(self):
            pass

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            if not self.killed or kill_fails:
                raise subprocess.TimeoutExpired("fixture", timeout)
            self.returncode = -9
            return -9

    monkeypatch.setattr(buildx_session, "process_group_members", lambda _: [])
    child = Child()

    def stalled():
        raise RuntimeError("AUDIT_WRITER_STALLED")

    result = buildx_session.observe_owned_process(
        child, deadline=time.monotonic() + 5, cleanup_seconds=1, observe=stalled
    )
    assert result["first_failure"]["reason"] == "AUDIT_WRITER_STALLED"
    assert result["cleanup_errors"][0]["type"] == "TimeoutExpired"
    assert result["cleanup_verified"] is not kill_fails


def test_receipt_failure_is_preserved_when_audit_reporting_also_fails(tmp_path, monkeypatch):
    from pathlib import Path

    original = Path.open

    def denied(path, *a, **kw):
        if path.name == "receipt.json":
            raise PermissionError("primary receipt failure")
        return original(path, *a, **kw)

    monkeypatch.setattr(Path, "open", denied)

    def failed_sink(_):
        raise RuntimeError("secondary audit failure")

    with pytest.raises(PermissionError, match="primary receipt"):
        store_build_receipt(tmp_path, {"first_failure": "AUDIT_WRITER_STALLED"}, failed_sink)
    evidence = json.loads((tmp_path / "receipt-write-failure.json").read_text())
    assert evidence["first_failure"] == "AUDIT_WRITER_STALLED"
    assert evidence["secondary_errors"][0]["stage"] == "AUDIT_FAILURE_REPORT"


def test_receipt_write_and_fsync_have_distinct_timings(tmp_path):
    timing = {}
    store_build_receipt(tmp_path, {"status": "fixture"}, lambda _: None, timings=timing)
    assert timing["receipt_write_seconds"] >= 0 and timing["fsync_seconds"] >= 0


def test_duplicate_acceptance_marker_never_overwrites_prior_receipt(tmp_path):
    root = tmp_path / "acceptance"
    claim_build_output(root, "fixture", "a" * 64)
    store_build_receipt(root, {"status": "previous"}, lambda _: None)
    with pytest.raises(FileExistsError):
        claim_build_output(root, "fixture", "a" * 64)
    assert json.loads((root / "receipt.json").read_bytes())["status"] == "previous"


def test_rate_limited_export_uses_only_immutable_local_GET(tmp_path, monkeypatch):
    calls = []

    class Socket:
        def __init__(self, family, kind):
            calls.append((family, kind))

        def settimeout(self, timeout):
            pass

        def connect(self, path):
            assert path == "/var/run/docker.sock"

        def close(self):
            pass

    class Response(io.BytesIO):
        status = 200

    class Connection:
        def __init__(self, _):
            pass

        def request(self, method, path):
            calls.append((method, path))

        def getresponse(self):
            return Response(b"bounded local archive")

        def close(self):
            pass

    monkeypatch.setattr(buildx_session.socket, "socket", Socket)
    monkeypatch.setattr(buildx_session.http.client, "HTTPConnection", Connection)
    path = tmp_path / "archive"
    result = buildx_session.stream_local_image_archive(
        "sha256:" + "a" * 64, path, deadline=time.monotonic() + 5
    )
    assert calls[1] == ("GET", "/v1.52/images/sha256:" + "a" * 64 + "/get")
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        buildx_session.stream_local_image_archive(
            "sha256:" + "a" * 64, path, deadline=time.monotonic() + 5
        )


@pytest.mark.parametrize(
    "fault", [None, "file", "link", "link-mode", "directory-mode", "owner", "missing", "extra"]
)
def test_strict_archive_acceptance_rejects_payload_metadata_tampering(tmp_path, fault):
    from tests.unit.test_px4_local_runtime_image import local_case

    proof = local_case.__wrapped__()[2]

    def digest(raw):
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def layer(base=False):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            if base:
                entry = tarfile.TarInfo("etc/base-file")
                entry.size = 4
                tar.addfile(entry, io.BytesIO(b"base"))
            else:
                for name, mode in [
                    ("opt", 0o755),
                    ("opt/aah-runtime", 0o755),
                    ("opt/aah-runtime/bin", 0o555),
                ]:
                    entry = tarfile.TarInfo(name)
                    entry.type = tarfile.DIRTYPE
                    entry.mode = (
                        0o755 if fault == "directory-mode" and name.endswith("/bin") else mode
                    )
                    tar.addfile(entry)
                if fault != "missing":
                    entry = tarfile.TarInfo("opt/aah-runtime/bin/px4")
                    entry.mode = 0o555
                    entry.uid = 1 if fault == "owner" else 0
                    entry.size = 3
                    tar.addfile(entry, io.BytesIO(b"bad" if fault == "file" else b"px4"))
                link = tarfile.TarInfo("opt/aah-runtime/bin/px4-link")
                link.type = tarfile.SYMTYPE
                link.mode = 0o444 if fault == "link-mode" else 0o777
                link.linkname = "tampered" if fault == "link" else "px4"
                tar.addfile(link)
                if fault == "extra":
                    tar.addfile(tarfile.TarInfo("opt/aah-runtime/unreviewed"))
        return buf.getvalue()

    base, copied = layer(True), layer()
    cfg = json.dumps({"rootfs": {"diff_ids": [digest(base), digest(copied)]}}).encode()
    manifest = json.dumps(
        {
            "config": {"digest": digest(cfg)},
            "layers": [
                {"digest": digest(raw), "mediaType": "application/vnd.oci.image.layer.v1.tar"}
                for raw in (base, copied)
            ],
        }
    ).encode()
    proof = proof.model_copy(
        update={"manifest_digest": digest(manifest), "base_rootfs_diff_ids": (digest(base),)}
    )
    path = tmp_path / "image.tar"
    with tarfile.open(path, "w") as tar:
        for raw in (base, copied, cfg, manifest):
            entry = tarfile.TarInfo("blobs/sha256/" + digest(raw)[7:])
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
    inv = {
        "runtime": {"kind": "directory", "mode": 0o555},
        "runtime/bin": {"kind": "directory", "mode": 0o555},
        "runtime/bin/px4": {
            "kind": "regular",
            "mode": 0o555,
            "bytes": 3,
            "sha256": hashlib.sha256(b"px4").hexdigest(),
        },
        "runtime/bin/px4-link": {"kind": "symlink", "target": "px4"},
    }
    if fault:
        with pytest.raises(ValueError):
            verify_runtime_image_archive(
                path, proof, inv, deadline=time.monotonic() + 5, strict_metadata=True
            )
    else:
        result = verify_runtime_image_archive(
            path, proof, inv, deadline=time.monotonic() + 5, strict_metadata=True
        )
        assert result["base_layers"] == 1 and result["verified_copied_files_and_links"] == 2
        assert result["verified_payload_directories"] == 2
