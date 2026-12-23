"""Synthetic evidence tests; these never execute SOC or establish real equivalence."""

import copy
import hashlib
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.benchmark.equivalence import compare_equivalence
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.equivalence import (
    CheckObservation,
    EquivalenceCheck,
    EquivalenceComparison,
    EquivalenceObservation,
    EquivalencePlan,
)
from adaptive_agent_harness.porting import soc_artifacts


@pytest.fixture
def observations():
    plan = EquivalencePlan(
        agent_source_sha256="1" * 64,
        input_sha256="2" * 64,
        artifact_inventory_sha256="3" * 64,
        configuration_sha256="4" * 64,
        evaluator_sha256="5" * 64,
        dependency_versions_sha256="6" * 64,
    )
    checks = {
        check: CheckObservation(
            status="OBSERVED", exact_facts_sha256="7" * 64, reason_code="UNIT_FIXTURE_ONLY"
        )
        for check in EquivalenceCheck
    }
    checks[EquivalenceCheck.INFERENCE] = CheckObservation(
        status="OBSERVED",
        exact_facts_sha256="8" * 64,
        reason_code="UNIT_FIXTURE_ONLY",
        numeric={"quality": (0.1, 0.9), "edge": (0.2, 0.8), "dns": (0.3,)},
    )
    digest = content_hash(plan.model_dump(mode="json"))
    native = EquivalenceObservation(
        run_id=uuid4(), mode="NATIVE", plan_sha256=digest, checks=checks
    )
    container = EquivalenceObservation(
        run_id=uuid4(), mode="CONTAINER", plan_sha256=digest, checks=copy.deepcopy(checks)
    )
    return plan, native, container


def test_exact_match_and_roundtrip(observations):
    result = compare_equivalence(*observations)
    assert result.status == "VERIFIED" and result.optimization_eligible
    assert EquivalenceComparison.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("delta,expected", [(1e-7, "VERIFIED"), (1e-3, "FAILED")])
def test_predeclared_numeric_tolerance(observations, delta, expected):
    plan, native, container = observations
    container.checks[EquivalenceCheck.INFERENCE].numeric["dns"] = (0.3 + delta,)
    assert compare_equivalence(plan, native, container).status == expected


@pytest.mark.parametrize("check", list(EquivalenceCheck))
def test_exact_semantics_cannot_be_relaxed_by_numeric_tolerance(observations, check):
    plan, native, container = observations
    container.checks[check] = container.checks[check].model_copy(
        update={"exact_facts_sha256": "9" * 64}
    )
    result = compare_equivalence(plan, native, container)
    assert result.status == "FAILED" and not result.optimization_eligible


@pytest.mark.parametrize("status", ["NOT_TESTED", "UNSUPPORTED", "FAILED"])
def test_missing_or_failed_check_blocks_optimization(observations, status):
    plan, native, container = observations
    container.checks[EquivalenceCheck.UNKNOWN] = CheckObservation(
        status=status, reason_code="NO_RESTRICTION_PROBE"
    )
    result = compare_equivalence(plan, native, container)
    assert not result.optimization_eligible
    assert result.status == ("FAILED" if status == "FAILED" else "PARTIALLY_VERIFIED")


@pytest.mark.parametrize(
    "field", ["agent_revision", "numeric_absolute_tolerance", "required_checks"]
)
def test_plan_cannot_silently_change_revision_tolerance_or_scope(observations, field):
    values = observations[0].model_dump()
    values[field] = {
        "agent_revision": "0" * 40,
        "numeric_absolute_tolerance": 0.1,
        "required_checks": (),
    }[field]
    with pytest.raises(ValidationError):
        EquivalencePlan.model_validate(values)


def test_provenance_mismatch_same_run_or_historical_report_is_not_fresh_evidence(observations):
    plan, native, container = observations
    for changes in ({"plan_sha256": "0" * 64}, {"run_id": native.run_id}, {"mode": "NATIVE"}):
        with pytest.raises(ValueError, match="PROVENANCE"):
            compare_equivalence(plan, native, container.model_copy(update=changes))
    with pytest.raises(ValidationError):
        EquivalenceObservation.model_validate({"status": "VERIFIED", "past_soc_report": True})


def test_missing_model_nonfinite_shape_mismatch_and_security_numbers_rejected(observations):
    plan, native, container = observations
    for numeric in (
        {"quality": (0.1,)},
        {"quality": (float("nan"),), "edge": (0.2,), "dns": (0.3,)},
    ):
        with pytest.raises(ValidationError):
            EquivalenceObservation.model_validate(
                container.model_copy(
                    update={
                        "checks": {
                            **container.checks,
                            EquivalenceCheck.INFERENCE: container.checks[
                                EquivalenceCheck.INFERENCE
                            ].model_copy(update={"numeric": numeric}),
                        }
                    }
                ).model_dump()
            )
    container.checks[EquivalenceCheck.INFERENCE].numeric["dns"] = (0.3, 0.3)
    assert compare_equivalence(plan, native, container).status == "FAILED"
    container.checks[EquivalenceCheck.POLICY] = CheckObservation(
        status="OBSERVED",
        reason_code="UNIT_ONLY",
        exact_facts_sha256="1" * 64,
        numeric={"policy": (1.0,)},
    )
    with pytest.raises(ValidationError):
        compare_equivalence(plan, native, container)


@pytest.fixture
def model_files(tmp_path, monkeypatch):
    root = tmp_path / "original"
    root.mkdir()
    records = {}
    for index in range(10):
        name, data = f"fixture-{index}.bin", b"not a real model" + bytes([index])
        (root / name).write_bytes(data)
        records[name] = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    catalog = json.dumps(
        {
            "bundles": {
                name: {"files": records} for name in ("network-quality", "network-edge", "dns")
            }
        }
    ).encode()
    monkeypatch.setattr(soc_artifacts, "CATALOG_SHA256", hashlib.sha256(catalog).hexdigest())
    return root, catalog, tmp_path / "review"


def test_artifact_review_hashes_original_unchanged_readonly_copy_no_model_loading(model_files):
    root, catalog, output = model_files
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    report = json.loads(soc_artifacts.review_artifacts(root, catalog, output).read_bytes())
    assert report["verified_files"] == 10 and not report["models_loaded"]
    assert before == {p.name: p.read_bytes() for p in root.iterdir()}
    assert all(p.stat().st_mode & 0o777 == 0o444 for p in (output / "models").iterdir())
    with pytest.raises(ValueError, match="OUTPUT_EXISTS"):
        soc_artifacts.review_artifacts(root, catalog, output)


def test_artifact_output_must_be_separate_from_original(model_files):
    root, catalog, _ = model_files
    before = set(root.iterdir())
    with pytest.raises(ValueError, match="OVERLAPS_ORIGINAL"):
        soc_artifacts.review_artifacts(root, catalog, root / "new-results")
    assert set(root.iterdir()) == before


@pytest.mark.parametrize(
    "attack", ["symlink", "ancestor", "tamper", "catalog", "file_limit", "total_limit"]
)
def test_artifact_review_rejects_attack_without_partial_output(
    model_files, tmp_path, monkeypatch, attack
):
    root, catalog, output = model_files
    item = root / "fixture-0.bin"
    if attack == "symlink":
        outside = tmp_path / "outside.bin"
        outside.write_bytes(item.read_bytes())
        item.unlink()
        item.symlink_to(outside)
    elif attack == "ancestor":
        link = tmp_path / "link"
        link.symlink_to(root, target_is_directory=True)
        root = link
    elif attack == "tamper":
        item.write_bytes(b"replacement")
    elif attack == "catalog":
        catalog += b" "
    elif attack == "file_limit":
        monkeypatch.setattr(soc_artifacts, "MAX_FILE_BYTES", 1)
    elif attack == "total_limit":
        monkeypatch.setattr(soc_artifacts, "MAX_TOTAL_BYTES", 1)
    with pytest.raises(ValueError):
        soc_artifacts.review_artifacts(root, catalog, output)
    assert not output.exists()
