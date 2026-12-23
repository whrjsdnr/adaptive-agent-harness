"""Synthetic OCI files only; no Docker, production base reads or execution grants."""

import gzip
import hashlib
import json
import os
import tarfile
import time
from pathlib import Path
from uuid import uuid4

import pytest
from tests.unit.test_buildx_session import oci_case

from adaptive_agent_harness.porting.local_oci import (
    bind_existing_local_base,
    stage_oci_archive,
    verify_local_base_binding,
)
from adaptive_agent_harness.porting.research_oci import research_build_arguments
from adaptive_agent_harness.runtime.buildx_session import local_source_policy
from adaptive_agent_harness.runtime.oci_io import OCIIOControl, process_memory_snapshot


def control(*, observe=lambda: None, sample=lambda: {}):
    now = [0.0]
    return OCIIOControl(
        deadline=60,
        observe=observe,
        clock=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        sample=sample,
        chunk_bytes=4096,
    )


def bound(tmp_path):
    archive, digest, _ = oci_case(tmp_path)
    root = tmp_path / "base"
    proof = stage_oci_archive(archive, root, digest, deadline=time.monotonic() + 5)
    receipt = tmp_path / "prior.json"
    receipt.write_text(json.dumps(proof))
    return root, digest, bind_existing_local_base(root, digest, receipt)


def test_reuse_reads_hashes_without_export_copy_or_inflate(tmp_path, monkeypatch):
    root, digest, binding = bound(tmp_path)
    before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    monkeypatch.setattr(
        gzip, "GzipFile", lambda *a, **k: pytest.fail("must not inflate OCI layers")
    )
    meter = control()
    proof = verify_local_base_binding(binding, deadline=time.monotonic() + 5, io_control=meter)
    assert proof["fresh_hashes_verified"] and proof["manifest_digest"] == digest
    assert proof["exported_bytes"] == proof["copied_bytes"] == proof["decompressed_bytes"] == 0
    assert {f: f.read_bytes() for f in before} == before
    assert [x["stage"] for x in meter.phases] == ["OCI_METADATA_HASH"] * 2 + ["OCI_LAYER_HASH"]
    assert all(x["completed"] for x in meter.phases)


@pytest.mark.parametrize("fault", ["tamper", "link", "hardlink", "receipt", "extra", "binding"])
def test_reuse_binding_refuses_changes(tmp_path, fault):
    root, digest, binding = bound(tmp_path)
    layer = next(
        x
        for x in (root / "blobs/sha256").iterdir()
        if x.stat().st_size == len(b"tiny synthetic layer")
    )
    if fault == "tamper":
        layer.write_bytes(b"Tiny synthetic layer")
    elif fault == "link":
        layer.unlink()
        layer.symlink_to(tmp_path / "outside")
    elif fault == "hardlink":
        os.link(layer, tmp_path / "hardlink")
    elif fault == "receipt":
        Path(binding["prior_receipt"]).write_text("{}")
    elif fault == "extra":
        (root / "unexpected").write_bytes(b"x")
    else:
        binding["root"] = str(tmp_path / "other")
    with pytest.raises((ValueError, KeyError, FileNotFoundError)):
        verify_local_base_binding(binding, deadline=time.monotonic() + 5, io_control=control())


def test_fresh_hash_rejects_same_size_blob_tamper_even_if_metadata_rebound(tmp_path):
    root, digest, binding = bound(tmp_path)
    layer = next(
        x
        for x in (root / "blobs/sha256").iterdir()
        if x.stat().st_size == len(b"tiny synthetic layer")
    )
    layer.write_bytes(b"Tiny synthetic layer")
    binding = bind_existing_local_base(root, digest, Path(binding["prior_receipt"]))
    with pytest.raises(ValueError, match="HASH_MISMATCH") as caught:
        verify_local_base_binding(binding, deadline=time.monotonic() + 5, io_control=control())
    diagnostic = caught.value.oci_io_diagnostics
    assert diagnostic["phases"][-1]["completed"] is False
    assert "HASH_MISMATCH" in diagnostic["phases"][-1]["first_error"]


def test_controlled_copy_and_readback_hash_record_separate_phases(tmp_path):
    archive, digest, _ = oci_case(tmp_path)
    meter = control()
    proof = stage_oci_archive(
        archive, tmp_path / "new", digest, deadline=time.monotonic() + 5, io_control=meter
    )
    assert proof["layers"] == 1
    assert any(x["stage"] == "OCI_CHUNK_COPY" for x in meter.phases)
    assert any(x["stage"] == "OCI_LAYER_HASH" for x in meter.phases)
    assert meter.bytes > proof["layer_bytes"]


def test_controlled_archive_rejects_compressed_wrapper(tmp_path):
    archive, digest, _ = oci_case(tmp_path)
    zipped = tmp_path / "wrapped.tar.gz"
    zipped.write_bytes(gzip.compress(archive.read_bytes()))
    with pytest.raises(tarfile.ReadError):
        stage_oci_archive(
            zipped, tmp_path / "new", digest, deadline=time.monotonic() + 5, io_control=control()
        )


def test_bounded_chunks_rate_deadline_and_watchdog_propagation():
    meter = control()
    with meter.phase("COPY"):
        with pytest.raises(ValueError, match="CHUNK_LIMIT"):
            meter.advance(4097)
        meter.advance(4096)
    assert meter.clock() >= 4096 / meter.rate
    assert meter.report()["bytes"] == 4096
    meter = control(observe=lambda: (_ for _ in ()).throw(RuntimeError("HOST_MEMORY_PRESSURE")))
    with pytest.raises(RuntimeError, match="HOST_MEMORY_PRESSURE"):
        with meter.phase("HASH"):
            pass
    meter = control()
    meter.deadline = 0
    with pytest.raises(TimeoutError):
        meter.check()


def test_clock_crossing_rate_target_never_passes_negative_sleep():
    ticks = [0.0]
    sleeps = []

    def clock():
        current = ticks[0]
        ticks[0] += 0.0004
        return current

    def sleep(seconds):
        assert seconds >= 0
        sleeps.append(seconds)
        ticks[0] += seconds

    meter = OCIIOControl(
        deadline=60, observe=lambda: None, sample=lambda: {}, clock=clock, sleep=sleep
    )
    meter.advance(2048)
    assert meter.bytes == 2048
    assert all(seconds >= 0 for seconds in sleeps)


def test_sampling_error_cannot_mask_first_failure():
    calls = [0]

    def sample():
        calls[0] += 1
        if calls[0] > 1:
            raise OSError("snapshot failed")
        return {}

    meter = control(sample=sample)
    with pytest.raises(RuntimeError, match="first error"):
        with meter.phase("HASH"):
            raise RuntimeError("first error")
    assert "first error" in meter.phases[0]["first_error"]
    assert "snapshot failed" in meter.phases[0]["sampling_error"]


def test_existing_balanced_full_psi_limit_remains_ten_percent():
    from tests.unit.test_buildkit_watchdog import observation

    from adaptive_agent_harness.contracts.buildkit_watchdog import ResearchRecoveryWatchdogPolicy
    from adaptive_agent_harness.runtime.buildkit_watchdog import pressure_violation

    policy = ResearchRecoveryWatchdogPolicy()
    assert policy.maximum_memory_full_avg10 == 10
    baseline = observation(oom_kill_count=0)
    assert (
        pressure_violation(observation(memory_full_avg10=9.99, oom_kill_count=0), baseline, policy)
        is None
    )

    def observe():
        reason = pressure_violation(
            observation(memory_full_avg10=12.12, oom_kill_count=0), baseline, policy
        )
        if reason:
            raise RuntimeError(reason)

    with pytest.raises(RuntimeError, match="HOST_MEMORY_PRESSURE"):
        control(observe=observe).check()


def test_metrics_separate_rss_group_file_cache_and_host_psi():
    def sample():
        return {
            "process": {"VmRSS": 100},
            "cgroup": {
                "memory.current": 200,
                "memory.peak": 300,
                "memory.stat": {"anon": 10, "file": 190},
            },
            "host": {"memory_some_avg10": 2.0, "memory_full_avg10": 1.0},
        }

    meter = control(sample=sample)
    with meter.phase("HASH"):
        meter.advance(4096)
    assert meter.phases[0]["observed_max"] == {
        "RSS": 100,
        "cgroup_current": 200,
        "cgroup_peak": 300,
        "cgroup_anon": 10,
        "cgroup_file": 190,
        "PSI_some": 2.0,
        "PSI_full": 1.0,
    }
    assert meter.phases[0]["before"]["cgroup"]["memory.stat"]["file"] == 190
    assert "cgroup_scope" in process_memory_snapshot()


def test_build_context_reuses_exact_oci_provider_and_denies_image_registry(tmp_path, monkeypatch):
    import adaptive_agent_harness.harness._utils as helpers
    import adaptive_agent_harness.runtime.buildx_session as buildx

    payload = b"fixedbuildx"
    monkeypatch.setattr(helpers, "read_regular", lambda *a, **k: (payload, 0o500))
    monkeypatch.setattr(buildx, "BUILDX_BYTES", len(payload))
    monkeypatch.setattr(buildx, "BUILDX_SHA256", hashlib.sha256(payload).hexdigest())
    base = tmp_path / "artifacts/base"
    plan = research_build_arguments(
        project=tmp_path,
        output=tmp_path / "new",
        context=tmp_path / "context",
        session_id=uuid4(),
        local_base_root=base,
    )
    assert "local_base_export" not in plan
    assert (
        "=oci-layout://" + str(base) + "@sha256:"
        in plan["argv"][plan["argv"].index("--build-context") + 1]
    )
    assert not plan["local_base_reuse"]["export_required"]
    assert (
        local_source_policy(plan["local_base_reuse"]["digest"])["rules"][0]["selector"][
            "identifier"
        ]
        == "*"
    )
    assert all(
        "docker-image://" not in r["selector"]["identifier"]
        for r in local_source_policy(plan["local_base_reuse"]["digest"])["rules"]
    )
    with pytest.raises(ValueError, match="PATH_DENIED"):
        research_build_arguments(
            project=tmp_path,
            output=tmp_path / "new",
            context=tmp_path / "context",
            session_id=uuid4(),
            local_base_root=tmp_path / "foreign",
        )
