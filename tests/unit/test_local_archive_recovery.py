"""Archive quarantine inspection and opt-in export I/O controls, offline only."""

import hashlib
import io
import json
import tarfile
import time

import pytest

from adaptive_agent_harness.porting.local_oci import inspect_quarantined_archive
from adaptive_agent_harness.runtime import buildx_session


def make_archive(path, *, tamper=False, missing_index=False):
    config = json.dumps({"architecture": "amd64", "os": "linux"}).encode()
    layer = b"reviewed blob"

    def digest(raw):
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    config_d, layer_d = digest(config), digest(layer)
    manifest = json.dumps(
        {
            "config": {"digest": config_d, "size": len(config)},
            "layers": [{"digest": layer_d, "size": len(layer)}],
        }
    ).encode()
    wanted = digest(manifest)
    files = {
        "oci-layout": b'{"imageLayoutVersion":"1.0.0"}',
        "blobs/sha256/" + config_d[7:]: config,
        "blobs/sha256/" + layer_d[7:]: b"changed bytes" if tamper else layer,
        "blobs/sha256/" + wanted[7:]: manifest,
    }
    if not missing_index:
        files["index.json"] = json.dumps({"manifests": [{"digest": wanted}]}).encode()
    with tarfile.open(path, "w") as tar:
        for name, raw in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            tar.addfile(member, io.BytesIO(raw))
    return wanted


@pytest.mark.parametrize("fault", [None, "blob", "index", "truncate"])
def test_quarantine_check_cannot_modify_or_authorize_input(tmp_path, fault):
    path = tmp_path / "archive.tar"
    wanted = make_archive(path, tamper=fault == "blob", missing_index=fault == "index")
    if fault == "truncate":
        path.write_bytes(path.read_bytes()[:700])
    original = path.read_bytes()
    result = inspect_quarantined_archive(path, wanted, deadline=time.monotonic() + 5)
    assert result["sha256"] == hashlib.sha256(original).hexdigest()
    assert result["integrity_verified"] is (fault is None)
    assert not result["reuse_authority"] and not result["historical_failure_reclassified"]
    assert path.read_bytes() == original


@pytest.mark.parametrize("fail_sync", [False, True])
def test_export_incremental_sync_only_releases_its_own_synced_file(
    tmp_path, monkeypatch, fail_sync
):
    raw = b"x" * (2 * 1024**2 + 123)
    calls, advice = [], []

    class Socket:
        def __init__(self, *_):
            pass

        def settimeout(self, *_):
            pass

        def connect(self, path):
            assert path == "/var/run/docker.sock"

        def close(self):
            pass

    class Response(io.BytesIO):
        status = 200

    class Connection:
        def __init__(self, *_):
            pass

        def request(self, method, path):
            calls.append((method, path))

        def getresponse(self):
            return Response(raw)

        def close(self):
            pass

    monkeypatch.setattr(buildx_session.socket, "socket", Socket)
    monkeypatch.setattr(buildx_session.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(
        buildx_session.os,
        "posix_fadvise",
        lambda fd, start, size, flag: advice.append((start, size)),
    )
    path = tmp_path / "owned-export.tar"
    if fail_sync:

        def failed_fsync(_fd):
            raise OSError("injected export fsync failure")

        monkeypatch.setattr(buildx_session.os, "fsync", failed_fsync)
        with pytest.raises(OSError, match="injected") as caught:
            buildx_session.stream_local_image_archive(
                "sha256:" + "a" * 64,
                path,
                deadline=time.monotonic() + 5,
                sync_interval_bytes=1024**2,
                release_synced_cache=True,
                diagnostics=True,
            )
        assert path.exists() and path.stat().st_size == 1024**2
        assert not advice
        assert caught.value.export_io_timing["summary"]["archive_incremental_fsync"]["count"] == 1
        return
    result = buildx_session.stream_local_image_archive(
        "sha256:" + "a" * 64,
        path,
        deadline=time.monotonic() + 5,
        sync_interval_bytes=1024**2,
        release_synced_cache=True,
        diagnostics=True,
    )
    assert calls == [("GET", "/v1.52/images/sha256:" + "a" * 64 + "/get")]
    assert path.read_bytes() == raw
    assert result["incremental_sync_count"] == 2
    assert advice == [(0, 1024**2), (1024**2, 1024**2)]
    assert result["synced_cache_released_bytes"] == 2 * 1024**2
    assert result["io_summary"]["archive_write"]["count"] > 2
    assert result["io_summary"]["archive_final_fsync"]["count"] == 1
    assert len(result["latest_io_timings"]) <= 32
    with pytest.raises(ValueError, match="EXPORT_SCOPE_INVALID"):
        buildx_session.stream_local_image_archive(
            "sha256:" + "a" * 64,
            tmp_path / "invalid",
            deadline=time.monotonic() + 1,
            release_synced_cache=True,
        )
    assert not (tmp_path / "invalid").exists()
