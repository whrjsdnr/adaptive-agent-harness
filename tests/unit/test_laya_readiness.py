"""Read-only evidence and streaming RECORD fixtures. Never install or run a model."""

import base64
import csv
import hashlib
import io
import os
import zipfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.advisor.readiness import assess_inference_readiness
from adaptive_agent_harness.contracts.environment import DependencyResolution, WheelArtifact
from adaptive_agent_harness.contracts.laya_readiness import (
    InferenceReadinessEvidence,
    ModelAcquisitionFile,
    ModelAcquisitionManifest,
)
from adaptive_agent_harness.porting.build_backends import verified_members, verify_record_stream
from adaptive_agent_harness.porting.dependencies import LocalWheel, validate_wheel_closure


def model():
    return ModelAcquisitionManifest(
        revision="a" * 40,
        source_commit="b" * 40,
        files=tuple(
            ModelAcquisitionFile(path=p, size_bytes=10, git_blob_oid="c" * 40)
            for p in [
                "model.safetensors",
                "encoder/config.json",
                "rl_agent_config.json",
                "tokenizer/tokenizer.json",
                "tokenizer/tokenizer_config.json",
            ]
        ),
    )


def evidence(**change):
    return InferenceReadinessEvidence(
        model_manifest=model(), memory_available_bytes=4 * 1024**3, memory_psi_avg10=0.0, **change
    )


def test_remote_metadata_not_local_execution_authority():
    m = model()
    assert not m.sha256_complete and m.total_bytes == 50
    assert "/resolve/" + m.revision + "/" in m.download_url(m.files[0])
    report = assess_inference_readiness(evidence())
    assert report.status == "BLOCKED_NOT_EXECUTABLE" and not report.execution_authority
    assert "MODEL_FULL_SHA256_INCOMPLETE" in report.blockers
    assert "MEASURED_WORKER_LOADING_PEAK_RSS_BYTES_UNKNOWN" in report.blockers


@pytest.mark.parametrize(
    "change",
    [
        {"files": model().files[:-1]},
        {"files": (*model().files[:-1], model().files[0])},
        {"execution_authority": True},
    ],
)
def test_model_manifest_missing_duplicate_or_authority_rejected(change):
    with pytest.raises(ValidationError):
        ModelAcquisitionManifest.model_validate({**model().model_dump(), **change})


@pytest.mark.parametrize(
    "change,code",
    [
        ({"memory_available_bytes": 1024}, "AVAILABLE_RAM_UNKNOWN_OR_INSUFFICIENT"),
        ({"memory_psi_avg10": 0.2}, "MEMORY_PRESSURE_UNKNOWN_OR_PRESENT"),
        ({"measured_worker_loading_peak_rss_bytes": 3 * 1024**3}, "MEMORY_BUDGET_EXCEEDED"),
        ({"separate_user_namespace_verified": False}, "SEPARATE_USER_NAMESPACE_VERIFIED_REQUIRED"),
        (
            {"fresh_execution_approval_verified": False},
            "FRESH_EXECUTION_APPROVAL_VERIFIED_REQUIRED",
        ),
    ],
)
def test_readiness_blocks_unknown_or_exceeded_conditions(change, code):
    raw = evidence().model_dump()
    raw.update(change)
    report = assess_inference_readiness(InferenceReadinessEvidence.model_validate(raw))
    assert any(x.startswith(code) for x in report.blockers) and not report.execution_authority


def wheel_fixture(tmp_path, mutation=None):
    prefix = "tiny-1.0.dist-info/"
    files = {
        "tiny/__init__.py": b"# inert fixture only\n",
        prefix + "METADATA": b"Name: tiny\nVersion: 1.0\n",
        prefix + "WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
    }
    rows = [
        [
            n,
            "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(v).digest()).decode().rstrip("="),
            str(len(v)),
        ]
        for n, v in files.items()
    ]
    rows.append([prefix + "RECORD", "", ""])
    if mutation == "missing_row":
        rows.pop(0)
    if mutation == "duplicate":
        rows.append(rows[0])
    if mutation == "self_hash":
        rows[-1][1] = "sha256=invalid"
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    files[prefix + "RECORD"] = out.getvalue().encode()
    if mutation == "body":
        files["tiny/__init__.py"] = b"# changed\n"
    if mutation == "missing_record":
        del files[prefix + "RECORD"]
    if mutation == "escape":
        files["../escape"] = b""
    path = tmp_path / "tiny-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    w = WheelArtifact(
        name="tiny",
        version="1.0",
        filename=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        size_bytes=path.stat().st_size,
        origin="LOCAL",
    )
    return path, w


def test_record_stream_matches_existing_verifier_without_staging(tmp_path):
    p, w = wheel_fixture(tmp_path)
    result = verify_record_stream(tmp_path, w)
    assert result["members_verified"] == len(verified_members(tmp_path, w))
    assert result["record_valid"] and not result["installation_authority"]
    assert list(tmp_path.iterdir()) == [p]


@pytest.mark.parametrize(
    "mutation", ["body", "missing_row", "duplicate", "self_hash", "missing_record", "escape"]
)
def test_record_corruption_rejected(tmp_path, mutation):
    _, w = wheel_fixture(tmp_path, mutation)
    with pytest.raises(ValueError):
        verify_record_stream(tmp_path, w)


@pytest.mark.parametrize("kind", ["hash", "hardlink", "limit"])
def test_record_source_and_expansion_guards(tmp_path, kind):
    p, w = wheel_fixture(tmp_path)
    if kind == "hash":
        w = w.model_copy(update={"sha256": "f" * 64})
    if kind == "hardlink":
        os.link(p, tmp_path / "other-link")
    with pytest.raises(ValueError):
        verify_record_stream(tmp_path, w, expanded_limit=1 if kind == "limit" else 1024**2)


@pytest.mark.parametrize("python,requirements", [("3.11.9", ()), ("3.12.14", ("tiny>=2",))])
def test_existing_dependency_graph_rejects_python_or_constraint_conflict(
    tmp_path, python, requirements
):
    _, w = wheel_fixture(tmp_path)
    dist = LocalWheel(w, requirements, requires_python=">=3.12,<3.13")
    if python == "3.11.9":
        from adaptive_agent_harness.advisor.readiness import verify_cpu_wheel_compatibility

        with pytest.raises(ValueError, match="PYTHON_VERSION_MISMATCH"):
            verify_cpu_wheel_compatibility(w, dist.requires_python, python_version=python)
        return
    status, reasons, _ = validate_wheel_closure(
        DependencyResolution(wheels=(w,)), (dist,), python_version=python
    )
    assert status != "SATISFIABLE" and reasons


def test_auxiliary_model_hash_mismatch_uses_existing_worker(agent, target, tmp_path):
    from tests.unit.test_laya_worker import execute
    from tests.unit.test_laya_worker import setup as setup_fixture

    request, manager, admission = setup_fixture.__wrapped__(agent, target, tmp_path)
    (Path(request.plan.model_root) / "encoder/config.json").write_bytes(b"XX")
    receipt, backend, _ = execute((request, manager, admission))
    assert receipt.status != "SUCCESS" and backend.calls == 0


def test_native_python_abi_tag_mismatch_rejected(tmp_path):
    from adaptive_agent_harness.advisor.readiness import verify_cpu_wheel_compatibility

    _, w = wheel_fixture(tmp_path)
    raw = w.model_dump(mode="json")
    raw["filename"] = "tiny-1.0-cp311-cp311-manylinux_2_28_x86_64.whl"
    with pytest.raises(ValueError, match="ABI_TAG_MISMATCH"):
        verify_cpu_wheel_compatibility(WheelArtifact.model_validate(raw), ">=3.10")
