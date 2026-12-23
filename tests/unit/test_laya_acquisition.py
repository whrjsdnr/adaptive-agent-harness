"""Pure metadata and synthetic observation tests. No download, sandbox or model execution."""

import copy
import hashlib

import pytest

from adaptive_agent_harness.advisor.acquisition import (
    FIXTURE_CHECKS,
    acquisition_closure,
    assess_sandbox_fixture,
    audit_acquired_wheel,
    verify_model_bytes,
)
from adaptive_agent_harness.contracts.laya_readiness import ModelAcquisitionFile


def package(name="tiny", version="1.0", requirements=()):
    filename = f"{name}-{version}-py3-none-any.whl"
    return {
        "name": name,
        "version": version,
        "filename": filename,
        "size_bytes": 12,
        "sha256": "a" * 64,
        "local_path": None,
        "url": "https://files.pythonhosted.org/packages/" + filename,
        "requires_python": ">=3.10",
        "requires_dist": list(requirements),
    }


def test_reachable_lock_only_and_unknown_not_installable():
    p = package()
    p["requires_python"] = None
    r = acquisition_closure([p, package("unused")], ("tiny==1.0",))
    assert [x["name"] for x in r["packages"]] == ["tiny"]
    assert r["excluded_unused"] == ["unused"]
    assert r["requires_python_unknown"] == ["tiny"]
    assert not r["execution_authority"] and not r["original_wheel_closure_verified"]


@pytest.mark.parametrize(
    "change",
    [
        {"url": "https://evil.invalid/tiny-1.0-py3-none-any.whl"},
        {"url": "https://files.pythonhosted.org/packages/wrong.whl"},
        {"sha256": ""},
        {"requires_python": ">=3.13"},
        {"size_bytes": 0},
        {"filename": "tiny-1.0-cp311-cp311-win_amd64.whl"},
        {"requires_dist": ["absent>=1"]},
        {"requires_dist": ["tiny>=2"]},
        {"requires_dist": ["tiny[unreviewed]"]},
    ],
)
def test_lock_fail_closed(change):
    p = package() | change
    with pytest.raises(ValueError):
        acquisition_closure([p], ("tiny==1.0",))


def test_duplicate_and_cpu_variant_rejected():
    with pytest.raises(ValueError, match="DUPLICATE"):
        acquisition_closure([package(), package()], ("tiny",))
    with pytest.raises(ValueError, match="CPU_ONLY"):
        acquisition_closure([package("torch")], ("torch",))


def test_original_git_bytes_not_reserialized_json():
    raw = b'{"x": 1}\n'
    item = ModelAcquisitionFile(
        path="encoder/config.json",
        size_bytes=len(raw),
        git_blob_oid=hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
    )
    assert verify_model_bytes(item, raw)["sha256"] == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        verify_model_bytes(item, b'{"x": 2}\n')
    with pytest.raises(ValueError):
        verify_model_bytes(item, b'{"x":1}\n')


def report():
    return {
        "checks": dict.fromkeys(FIXTURE_CHECKS, True),
        "exit_code": 0,
        "cleanup_verified": True,
        "timeout": False,
        "oom_killed": False,
    }


def test_mock_does_not_establish_enforcement():
    assert not assess_sandbox_fixture(report(), evidence_kind="MOCK")["enforcement_verified"]
    assert not assess_sandbox_fixture(report(), evidence_kind="MOCK")["execution_authority"]
    with pytest.raises(ValueError):
        assess_sandbox_fixture(report(), evidence_kind="OBSERVED")
    with pytest.raises(ValueError):
        assess_sandbox_fixture(report() | {"exit_code": False}, evidence_kind="MOCK")


@pytest.mark.parametrize("key", sorted(FIXTURE_CHECKS))
def test_isolation_failure(key):
    r = report()
    r["checks"][key] = False
    assert assess_sandbox_fixture(r, evidence_kind="MOCK")["status"] == "ISOLATION_NOT_CONFIRMED"


@pytest.mark.parametrize(
    "change,status",
    [
        ({"timeout": True}, "TIMEOUT"),
        ({"oom_killed": True}, "OOM"),
        ({"cleanup_verified": False}, "CLEANUP_UNKNOWN"),
        ({"exit_code": 70}, "ISOLATION_NOT_CONFIRMED"),
    ],
)
def test_failure_classification(change, status):
    assert assess_sandbox_fixture(report() | change, evidence_kind="MOCK")["status"] == status


def test_missing_or_malformed_probe_rejected():
    for change in ({"checks": {}}, {"checks": dict.fromkeys(FIXTURE_CHECKS, "true")}):
        with pytest.raises(ValueError):
            assess_sandbox_fixture(copy.deepcopy(report()) | change, evidence_kind="MOCK")


def test_acquired_metadata_binding_keeps_managed_hash_contract(tmp_path):
    from tests.unit.test_laya_readiness import wheel_fixture

    from adaptive_agent_harness.porting.dependencies import audit_wheel

    _, wheel = wheel_fixture(tmp_path)
    # The managed audit correctly refuses an unbound expected metadata digest.
    with pytest.raises(ValueError, match="WHEEL_METADATA_HASH_MISMATCH"):
        audit_wheel(tmp_path, wheel.filename, expected=wheel)
    record, audit = audit_acquired_wheel(tmp_path, wheel)
    assert record["record_valid"]
    assert audit.distribution.artifact.metadata_sha256 is not None
    assert not audit.installation_authorized
    # Publisher archive identity remains mandatory even during evidence binding.
    with pytest.raises(ValueError):
        audit_acquired_wheel(tmp_path, wheel.model_copy(update={"sha256": "f" * 64}))
