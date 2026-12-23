"""Acceptance scope gates and user-device intake; no network/Agent/Docker."""

import pytest
from scripts.phase18_acceptance import REQUIRED_X86, evaluate, intake_template, validate_intake


def passed():
    return {
        key: {"status": "PASS", "scope": "CURRENT_LIVE", "evidence_sha256": "a" * 64}
        for key in REQUIRED_X86
    }


def test_arm64_partial_does_not_block_accepted_x86_or_enable_optimization():
    items = passed()
    items["ARM64_RUNTIME"] = {"status": "BLOCKED"}
    result = evaluate(items)
    assert result["X86_CORE_ACCEPTED"] == "ACCEPTED" and not result["x86_blockers"]
    assert result["PORTING_SUPPORT_PARTIAL"].startswith("PARTIAL")
    assert result["OPTIMIZATION_VERIFIED"] == "HOLD" and not result["execution_authority"]


@pytest.mark.parametrize(
    "key", ["AGENT_STANDALONE_ACCEPTED", "SCHEDULER_ACCEPTED", "LIFECYCLE_ACCEPTED"]
)
@pytest.mark.parametrize("scope", ["HISTORICAL_PINNED_LIVE", "CURRENT_OFFLINE_CONTRACT"])
def test_historical_or_mock_evidence_never_passes_current_runtime(key, scope):
    items = passed()
    items[key]["scope"] = scope
    result = evaluate(items)
    assert result["X86_CORE_ACCEPTED"] == "BLOCKED" and key in result["x86_blockers"]


def test_camera_and_benchmark_can_reuse_exact_historical_evidence_without_current_live_claim():
    items = passed()
    for key in ("CAMERA_E2E_ACCEPTED", "BENCHMARK_ACCEPTED"):
        items[key]["scope"] = "HISTORICAL_PINNED_LIVE"
    for key in (
        "HARDWARE_PROFILE_ACCEPTED",
        "COMPATIBILITY_ACCEPTED",
        "HARNESS_GENERATION_ACCEPTED",
    ):
        items[key]["scope"] = "CURRENT_OFFLINE_CONTRACT"
    assert evaluate(items)["X86_CORE_ACCEPTED"] == "ACCEPTED"
    items["HARDWARE_PROFILE_ACCEPTED"]["scope"] = "HISTORICAL_PINNED_LIVE"
    assert evaluate(items)["X86_CORE_ACCEPTED"] == "BLOCKED"


@pytest.mark.parametrize("change", ["missing", "hash", "scope", "unknown", "blocked"])
def test_no_missing_or_unknown_required_component_can_pass(change):
    items = passed()
    key = "HARNESS_GENERATION_ACCEPTED"
    if change == "missing":
        del items[key]
    elif change == "hash":
        del items[key]["evidence_sha256"]
    elif change == "scope":
        items[key]["scope"] = "SIMULATED"
    else:
        items[key]["status"] = change.upper()
    assert evaluate(items)["X86_CORE_ACCEPTED"] == "BLOCKED"


def test_unsupplied_drone_profile_remains_unknown_even_if_user_attestation_flag_present():
    data = intake_template()
    data["real_device_verified"] = True
    result = validate_intake(data)
    assert result["schema_valid"] and result["status"] == "INPUTS_INCOMPLETE"
    assert "agent.repository" in result["missing"] and "hardware.ram_bytes" in result["missing"]
    assert result["hardware_fit"] == "UNKNOWN" and not result["real_device_verified"]


@pytest.mark.parametrize("field,value", [("cpu_cores", 0), ("ram_bytes", -1), ("cpu_cores", True)])
def test_invalid_device_quantities_fail(field, value):
    data = intake_template()
    data["hardware"][field] = value
    with pytest.raises(ValueError, match="POSITIVE_QUANTITY"):
        validate_intake(data)


def test_hash_model_resolution_and_missing_fields_cannot_be_silently_accepted():
    data = intake_template()
    data["agent"]["model_files"] = [{"path": "model.bin", "sha256": "bad"}]
    with pytest.raises(ValueError, match="MODEL_HASH"):
        validate_intake(data)
    data["agent"]["model_files"] = []
    data["sensors"]["other_sensors"] = []
    result = validate_intake(data)
    assert (
        "agent.model_files" not in result["missing"]
        and "sensors.other_sensors" not in result["missing"]
    )
    data["sensors"]["resolution"] = [384, 0]
    with pytest.raises(ValueError, match="RESOLUTION"):
        validate_intake(data)
    data = intake_template()
    del data["agent"]["repository"]
    with pytest.raises(ValueError, match="FIELDS_REQUIRED"):
        validate_intake(data)
