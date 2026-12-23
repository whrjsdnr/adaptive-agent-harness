"""Value-free diagnostics preserve the exact R9 acceptance set; all inputs synthetic."""

import json

import pytest
from tests.unit.test_capability_trial import Sequence, function, proposals
from tests.unit.test_capability_trial import scope as trial_scope
from tests.unit.test_openai_responses import response

from adaptive_agent_harness.contracts.preparation import NaturalPreparationResponse
from adaptive_agent_harness.llm import capability_trial as trial
from adaptive_agent_harness.llm.providers import validate_structured

scope = trial_scope
SECRET = "synthetic-sensitive-value-not-to-persist"


@pytest.mark.parametrize(
    "cpu,ram,stage,rule",
    [
        ("2 cores", "2GiB", "CPU_VALUE_UNIT", "RESOURCE_UNIT_FORMAT"),
        ("2", "2GB", "RAM_VALUE_UNIT", "RESOURCE_UNIT_FORMAT"),
        ("2", "2048MiB", "RAM_VALUE_UNIT", "RESOURCE_UNIT_FORMAT"),
        ("3", "2GiB", "CPU_VALUE_UNIT", "RESOURCE_EXACT_VALUE"),
        ("2.0", "2GiB", "CPU_VALUE_UNIT", "RESOURCE_EXACT_VALUE"),
        ("2", "3GiB", "RAM_VALUE_UNIT", "RESOURCE_EXACT_VALUE"),
        (SECRET, "2GiB", "CPU_VALUE_UNIT", "RESOURCE_UNIT_FORMAT"),
    ],
)
def test_schema_valid_semantics_fail(cpu, ram, stage, rule):
    raw = proposals(cpu=cpu, ram=ram)
    validate_structured(raw, trial.SCHEMA)
    with pytest.raises(trial.StructuredValidationError) as failure:
        trial.validate_proposals(json.dumps(raw))
    d = failure.value.diagnostic
    assert d["stages"]["JSON_SCHEMA"] == "PASSED"
    assert d["failure_stage"] == stage and d["rule_id"] == rule
    assert d["expected_type"] == d["actual_type"] == "string"
    assert d["value_matches"] is False
    assert SECRET not in json.dumps(d) + str(failure.value)
    assert set(d) == {
        "failure_stage",
        "rule_id",
        "field_id",
        "error_category",
        "expected_type",
        "actual_type",
        "value_matches",
        "stages",
    }


@pytest.mark.parametrize(
    "raw,stage,rule",
    [
        ({"proposals": [], SECRET: SECRET}, "EXTRA_PERMISSIONS_FIELDS", "ROOT_EXTRA_FIELD"),
        (
            proposals(cpu="2", ram="2GiB", network=SECRET),
            "EXTRA_PERMISSIONS_FIELDS",
            "UNREQUESTED_FIELD",
        ),
        (proposals(cpu="2"), "RAM_VALUE_UNIT", "RESOURCE_REQUIRED"),
        (proposals(cpu=2, ram="2GiB"), "JSON_SCHEMA", "PROPOSAL_FIELD_TYPE"),
        ({"proposals": SECRET}, "JSON_SCHEMA", "PROPOSALS_TYPE"),
        ({}, "JSON_SCHEMA", "PROPOSALS_REQUIRED"),
        (
            {"proposals": [{"field_id": SECRET, "value": SECRET, "source": "LLM_PROPOSED"}]},
            "FIELD_ALLOWLIST",
            "UNKNOWN_FIELD",
        ),
        (
            {
                "proposals": [
                    {"field_id": "cpu", "value": "2", "source": "LLM_PROPOSED"},
                    {"field_id": "cpu", "value": "2", "source": "LLM_PROPOSED"},
                ]
            },
            "PREPARATION_CONTRACT",
            "PREPARATION_CONTRACT_REJECTED",
        ),
    ],
)
def test_structure_and_permissions(raw, stage, rule):
    with pytest.raises(trial.StructuredValidationError) as failure:
        trial.validate_proposals(json.dumps(raw))
    d = failure.value.diagnostic
    assert d["failure_stage"] == stage and d["rule_id"] == rule
    assert SECRET not in json.dumps(d) + str(failure.value)


def test_valid_no_candidate_values_in_diagnostics():
    stages = trial.validate_proposals(json.dumps(proposals(cpu="2", ram="2GiB")))
    assert set(stages.values()) == {"PASSED"}


def test_receipt_persists_diagnosis_not_value(scope):
    w = Sequence([response(json.dumps(proposals(cpu="2", ram=SECRET))), function()])
    r = trial.execute(*scope, transport=w)
    assert r["status"] == "FAILED" and len(w.calls) == 1
    receipt = r["receipts"][0]
    assert receipt["validation_diagnostic"]["field_id"] == "ram"
    assert receipt["validation_stages"]["JSON_SCHEMA"] == "PASSED"
    assert receipt["validation_stages"]["RAM_VALUE_UNIT"] == "FAILED"
    assert receipt["validation_stages"]["DRAFT_UNCHANGED"] == "PASSED"
    assert (
        receipt["validation_stages"]["HTTP_RESPONSE"] == "UNKNOWN"
    )  # mock has no HTTP observation
    from pathlib import Path

    assert SECRET not in (Path(scope[0].output_root) / "receipt.json").read_text()


def test_provider_schema_failure_stays_bounded(scope):
    w = Sequence([response(json.dumps(proposals(cpu=2, ram="2GiB")))])
    r = trial.execute(*scope, transport=w)
    d = r["receipts"][0]["validation_diagnostic"]
    assert d["failure_stage"] == "JSON_SCHEMA" and d["actual_type"] == "UNKNOWN"
    assert d["field_id"] is None


@pytest.mark.parametrize(
    "raw",
    [
        proposals(cpu="2", ram="2GiB"),
        proposals(cpu="2.0", ram="2GiB"),
        proposals(cpu="2", ram="2GB"),
        proposals(cpu="2", ram="2GiB", gpu="none"),
        proposals(cpu="2"),
        proposals(cpu=2, ram="2GiB"),
        {"proposals": []},
    ],
)
def test_same_acceptance_as_previous_validator(raw):
    try:
        validate_structured(raw, trial.SCHEMA)
        p = NaturalPreparationResponse.model_validate(raw)
        old_ok = {x.field_id: x.value for x in p.proposals} == {"cpu": "2", "ram": "2GiB"}
    except ValueError:
        old_ok = False
    except RuntimeError:
        old_ok = False
    try:
        trial.validate_proposals(json.dumps(raw))
        new_ok = True
    except trial.StructuredValidationError:
        new_ok = False
    assert old_ok == new_ok
