"""Offline environment contract checks; no Agent, Loader or real Payload execution."""

import copy
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from scripts import run_wheel_payload_materialization as runner
from tests.unit.test_wheel_payload_policy import review as review
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.io_adaptation import StorageProfile
from adaptive_agent_harness.runtime.resource_reassessment import (
    EnvironmentFingerprintMismatch,
    compare_storage_profile,
    inspect_storage_profile,
    require_storage_profile,
)


def profile(tmp_path, *, dynamic=True, delta=0):
    total = 10429775872 + delta
    data = {
        "identity": {"root": str(tmp_path), "filesystem": "ext4", "windows_mount": False},
        "hardware": {
            "architecture": "x86_64",
            "kernel": "fixture-kernel",
            "os": "Linux",
            "cpu_count": 4,
            "cpu_quota": "max 100000",
            "python_abi": "cpython-312-x86_64-linux-gnu",
        },
        "observations": {"monotonic": 1.0},
    }
    if dynamic:
        data["protocol"] = "OBSERVED_STORAGE_PROFILE_V2"
        data["observations"]["ram_total_bytes"] = total
        data["memory_capacity"] = {"reference_bytes": total, "maximum_delta_bytes": 8192}
    else:
        data["hardware"]["ram_total_bytes"] = total
    return StorageProfile.model_validate(data)


def test_legacy_hash_and_memory_exactness_are_preserved(tmp_path):
    legacy = profile(tmp_path, dynamic=False)
    assert legacy.hardware_fingerprint == content_hash(legacy.hardware)
    assert "memory_capacity" not in legacy.model_dump()
    failure = compare_storage_profile(legacy, profile(tmp_path, dynamic=False, delta=-8192))
    assert failure["differences"] == [
        {"field": "hardware.ram_total_bytes", "expected": 10429775872, "actual": 10429767680}
    ]


@pytest.mark.parametrize(
    "delta,accepted",
    [(0, True), (-8192, True), (8192, True), (8193, False), (-(2**30), False), (2**30, False)],
)
def test_explicit_dynamic_capacity_is_bounded(tmp_path, delta, accepted):
    baseline, actual = profile(tmp_path), profile(tmp_path, delta=delta)
    result = compare_storage_profile(baseline, actual)
    assert (not result["differences"]) is accepted
    assert baseline.hardware_fingerprint == actual.hardware_fingerprint
    assert result["memory_capacity"]["resource_preflight_required"]
    assert result["execution_authority"] is False


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("hardware", "architecture", "aarch64"),
        ("hardware", "python_abi", "cpython-313-x86_64-linux-gnu"),
        ("hardware", "kernel", "different-kernel"),
        ("hardware", "cpu_count", 2),
        ("hardware", "cpu_quota", "200000 100000"),
        ("identity", "root", "/other"),
        ("identity", "windows_mount", 0),
        ("identity", "mode", 511),
    ],
)
def test_security_fields_remain_exact_and_diagnostic(tmp_path, section, key, value):
    before = profile(tmp_path)
    raw = before.model_dump()
    raw[section][key] = value
    after = StorageProfile.model_validate(raw)
    difference = compare_storage_profile(before, after)["differences"]
    assert difference == [
        {
            "field": f"{section}.{key}",
            "expected": getattr(before, section).get(key),
            "actual": value,
        }
    ]


def test_capacity_policy_is_bound_and_cannot_be_inferred(tmp_path):
    raw = profile(tmp_path).model_dump()
    digest = content_hash(raw)
    raw["memory_capacity"]["maximum_delta_bytes"] = 16384
    assert content_hash(StorageProfile.model_validate(raw).model_dump()) != digest
    raw.pop("memory_capacity")
    with pytest.raises(ValueError, match="EXPLICIT_CAPACITY"):
        StorageProfile.model_validate(raw)
    legacy = profile(tmp_path, dynamic=False).model_dump()
    legacy["memory_capacity"] = {"reference_bytes": 10429775872, "maximum_delta_bytes": 8192}
    with pytest.raises(ValueError, match="LEGACY_PROFILE"):
        StorageProfile.model_validate(legacy)


def test_real_sampler_separates_memtotal_and_abi(tmp_path):
    legacy = inspect_storage_profile(tmp_path)
    current = inspect_storage_profile(tmp_path, memory_tolerance_bytes=8192)
    assert "ram_total_bytes" in legacy.hardware
    assert "ram_total_bytes" not in current.hardware
    assert current.hardware["python_abi"]
    assert current.observations["ram_total_bytes"] == current.memory_capacity.reference_bytes
    assert require_storage_profile(current, tmp_path / "new").protocol == current.protocol


def test_require_does_not_ignore_dynamic_capacity_failure(tmp_path, monkeypatch):
    from adaptive_agent_harness.runtime import resource_reassessment as module

    monkeypatch.setattr(
        module, "inspect_storage_profile", lambda *a, **kw: profile(tmp_path, delta=-(2**30))
    )
    with pytest.raises(EnvironmentFingerprintMismatch) as error:
        require_storage_profile(profile(tmp_path), tmp_path / "new")
    assert error.value.evidence["differences"][0]["field"] == "observations.ram_total_bytes"


@pytest.mark.parametrize("audit_fails", [False, True])
def test_execution_rejection_preserves_first_error_and_independent_audit(
    tmp_path, monkeypatch, audit_fails
):
    from adaptive_agent_harness.porting import runtime_build_session as audit_module

    event = compare_storage_profile(profile(tmp_path), profile(tmp_path, delta=-(2**30)))

    def reject(*args, **kwargs):
        raise EnvironmentFingerprintMismatch(event)

    monkeypatch.setattr(runner, "validate", reject)
    if audit_fails:

        def fail(*args):
            raise OSError("synthetic audit write failure")

        monkeypatch.setattr(audit_module, "append_attempt_audit", fail)
    with pytest.raises(OSError if audit_fails else EnvironmentFingerprintMismatch):
        runner.validate_for_execution(tmp_path / "review.json", "a" * 64, {})
    (root,) = tmp_path.glob("environment-rejection-*")
    failure = json.loads((root / "failure.json").read_text())
    assert failure["differences"] == event["differences"]
    assert failure["review_sha256"] == "a" * 64
    assert not (tmp_path / "execution").exists()
    if audit_fails:
        assert json.loads((root / "audit-failure.json").read_text())["status"] == "DRAIN_UNKNOWN"
    else:
        with sqlite3.connect(f"file:{root / 'audit.sqlite3'}?mode=ro", uri=True) as db:
            recorded = json.loads(db.execute("SELECT payload FROM audit").fetchone()[0])
        assert recorded["differences"] == event["differences"]
        assert (root / "audit-proof.json").is_file()


def test_resource_policy_artifact_and_expiry_still_invalidate_exact_review(review):
    path, digest, auth = review
    original = path.read_bytes()
    packet = json.loads(original)
    for key, value in [
        ("resource_policy", {"maximum_pause_seconds": 999}),
        ("plan_file_sha256", "0" * 64),
    ]:
        changed = copy.deepcopy(packet)
        changed["scope"][key] = value
        path.write_text(json.dumps(changed))
        with pytest.raises(ValueError, match="FILE_SHA_CHANGED"):
            runner.validate(path, digest, auth)
    path.write_bytes(original)
    with pytest.raises(ValueError, match="REVIEW_NOT_EXECUTABLE"):
        runner.validate(path, digest, auth, now=datetime.now(UTC) + timedelta(days=2))
    assert not (path.parent / "execution").exists()
