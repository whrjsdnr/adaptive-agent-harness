"""Connection declarations and in-memory fixtures, with no Agent/tool/network execution."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts import Fact, known
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.connections import (
    AuthenticationRequirement,
    ConnectionBinding,
    ConnectionContract,
    ConnectionSpecificationPlan,
    MockConnectionFixture,
    MockConnectionStep,
    MockConnectionValidation,
    MockValidationPolicy,
)
from adaptive_agent_harness.contracts.connections import (
    ConnectionType as C,
)
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.hardware_planning import RequirementReference
from adaptive_agent_harness.harness import HarnessSpecificationGenerator
from adaptive_agent_harness.porting.connections import MockConnectionAdapter
from adaptive_agent_harness.porting.manager import PortingManager


def alter(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


def sha(model):
    return content_hash(model.model_dump(mode="json"))


CAPS = {
    C.DATA_SOURCE: "READ",
    C.DATA_SINK: "WRITE",
    C.API: "REQUEST",
    C.TOOL: "INVOKE",
    C.SERVICE: "HEALTH",
    C.MODEL_ARTIFACT: "METADATA",
    C.FILESYSTEM: "READ",
    C.NETWORK: "CONNECT",
}


@dataclass
class Case:
    agent: object
    target: object
    harness: object
    plan: ConnectionSpecificationPlan

    def connection(self, kind):
        return next(
            c
            for c in self.plan.connections
            if c.connection_type == kind and c.verification_status == "PLANNED"
        )

    def fixture(self, kind, *, steps=None, authenticated=None, capabilities=None):
        connection = self.connection(kind)
        return MockConnectionFixture(
            connection_id=connection.connection_id,
            connection_sha256=sha(connection),
            supported_capabilities=capabilities if capabilities is not None else (CAPS[kind],),
            authentication_satisfied=Fact()
            if authenticated is None
            else known(authenticated, "mock declaration", EvidenceKind.SIMULATED),
            steps=steps
            or (
                MockConnectionStep(
                    records=({"value": 7},),
                    api_status=200,
                    tool_exit_code=0,
                    available=True,
                    artifact_sha256="a" * 64,
                ),
            ),
        )

    def validate(self, fixtures=(), policy=None):
        return PortingManager().validate_mock_connections(
            self.agent, self.target, self.harness, self.plan, fixtures=fixtures, policy=policy
        )


@pytest.fixture
def case(tmp_path, agent, target):
    (tmp_path / "app.py").write_text(
        'raise RuntimeError("fixture must never execute")\n'
        "import requests\nimport subprocess\nimport grpc\nimport joblib\n"
        'with open("input.csv") as f: pass\n'
        'with open("output.json", "w") as f: pass\n'
        'requests.get("https://never-connect.invalid")\n'
        'subprocess.run(["never-run"])\n'
        'grpc.insecure_channel("never-connect.invalid")\n'
        'joblib.load("never-load.joblib")\n'
    )
    profile = AgentAnalyzer().analyze(
        tmp_path, operational_requirements=agent.requirements, include_requirement_analysis=True
    )
    harness = HarnessSpecificationGenerator().plan_hardware(profile, target)
    manager = PortingManager()
    initial = manager.plan_connection_contracts(profile, target, harness)
    bindings = []
    for kind in C:
        connection = next(
            c
            for c in initial.connections
            if c.connection_type == kind and c.requirement_status != "UNKNOWN"
        )
        bindings.append(
            ConnectionBinding(
                requirement=RequirementReference(
                    requirement_id=connection.requirement_id, evidence_id=connection.evidence_id
                ),
                source_reference=known(
                    "mock://" + kind.value.lower(), "explicit fixture reference"
                ),
                required_capabilities=known((CAPS[kind],), "explicit interface capability"),
                authentication_requirement=AuthenticationRequirement(
                    required=known(False, "fixture"), method=known("NONE", "fixture")
                ),
                data_schema=DataSchema(fields={"value": DataField(type="integer")}),
                artifact_sha256=known("a" * 64, "fixture metadata only")
                if kind == C.MODEL_ARTIFACT
                else Fact(),
            )
        )
    plan = manager.plan_connection_contracts(profile, target, harness, bindings=tuple(bindings))
    return Case(profile, target, harness, plan)


@pytest.mark.parametrize("kind", list(C))
def test_all_connection_types_and_simulated_success(case, kind):
    connection = case.connection(kind)
    assert (
        connection.requirement_id
        and connection.evidence_id
        and connection.target_reference.value.startswith("target://")
    )
    assert connection.approval_requirement == "EXPLICIT_REAL_CONNECTION_APPROVAL_REQUIRED"
    assert not connection.access_granted and not connection.execution_authorized
    result = case.validate((case.fixture(kind),))
    item = next(r for r in result.results if r.connection_id == connection.connection_id)
    assert item.status == "MOCK_PASS" and len(item.attempts) == 1 and item.response_sha256
    assert item.evidence == "SIMULATED" and not item.real_connection_verified
    assert result.status == "UNKNOWN"  # Unbound/UNKNOWN requirements were not promoted.
    assert not result.real_connections_verified and not result.execution_authorized


def test_mock_batch_result_and_json_restore(case):
    result = case.validate(tuple(case.fixture(kind) for kind in C))
    assert sum(r.status == "MOCK_PASS" for r in result.results) == 8
    assert result.unknowns and result.status == "UNKNOWN"
    assert MockConnectionValidation.model_validate_json(result.model_dump_json()) == result
    assert ConnectionSpecificationPlan.model_validate_json(case.plan.model_dump_json()) == case.plan
    assert result.agent_source_sha256 == case.agent.source.content_sha256
    assert result.target_sha256 == case.plan.base_plan.target_sha256


def test_unknown_requirement_cannot_be_filled_by_mock(case):
    connection = next(c for c in case.plan.connections if c.requirement_status == "UNKNOWN")
    binding = ConnectionBinding(
        requirement=RequirementReference(
            requirement_id=connection.requirement_id, evidence_id=connection.evidence_id
        ),
        source_reference=known("mock://extra", "fixture"),
        required_capabilities=known((CAPS[connection.connection_type],), "fixture"),
        authentication_requirement=AuthenticationRequirement(
            required=known(False, "fixture"), method=known("NONE", "fixture")
        ),
        data_schema=DataSchema(fields={"value": DataField(type="integer")}),
    )
    plan = PortingManager().plan_connection_contracts(
        case.agent, case.target, case.harness, bindings=(*case.plan.bindings, binding)
    )
    updated = next(c for c in plan.connections if c.requirement_id == connection.requirement_id)
    assert updated.verification_status == "UNKNOWN"
    fixture = MockConnectionFixture(
        connection_id=updated.connection_id,
        connection_sha256=sha(updated),
        supported_capabilities=(CAPS[updated.connection_type],),
        steps=(MockConnectionStep(records=({"value": 7},)),),
    )
    result = PortingManager().validate_mock_connections(
        case.agent, case.target, case.harness, plan, fixtures=(fixture,)
    )
    item = next(r for r in result.results if r.connection_id == updated.connection_id)
    assert item.status == "UNKNOWN" and not item.attempts


@pytest.mark.parametrize(
    "steps,expected",
    [
        ((MockConnectionStep(outcome="FAILURE"),), "FAIL"),
        ((MockConnectionStep(outcome="TIMEOUT"),), "TIMEOUT"),
        ((MockConnectionStep(simulated_seconds=2),), "TIMEOUT"),
    ],
)
def test_failure_timeout_no_automatic_retry(case, steps, expected):
    result = case.validate((case.fixture(C.DATA_SOURCE, steps=steps),))
    item = next(
        r for r in result.results if r.connection_id == case.connection(C.DATA_SOURCE).connection_id
    )
    assert item.status == expected and len(item.attempts) == 1


def test_explicit_retry_is_bounded_and_simulated(case):
    steps = (MockConnectionStep(outcome="TIMEOUT"), MockConnectionStep(records=({"value": 1},)))
    result = case.validate(
        (case.fixture(C.DATA_SOURCE, steps=steps),), MockValidationPolicy(max_attempts=2)
    )
    item = next(
        r for r in result.results if r.connection_id == case.connection(C.DATA_SOURCE).connection_id
    )
    assert [a.status for a in item.attempts] == ["TIMEOUT", "MOCK_PASS"]
    assert sum(a.simulated_seconds for a in item.attempts) == 1


def test_retry_exhaustion_and_fixture_exhaustion(case):
    fixture = case.fixture(C.DATA_SOURCE, steps=(MockConnectionStep(outcome="FAILURE"),) * 3)
    result = case.validate((fixture,), MockValidationPolicy(max_attempts=3))
    item = next(r for r in result.results if r.connection_id == fixture.connection_id)
    assert item.status == "FAIL" and len(item.attempts) == 3
    result = case.validate(
        (alter(fixture, steps=(fixture.steps[0],)),), MockValidationPolicy(max_attempts=2)
    )
    item = next(r for r in result.results if r.connection_id == fixture.connection_id)
    assert item.status == "UNKNOWN" and item.error_code == "MOCK_FIXTURE_EXHAUSTED"


@pytest.mark.parametrize(
    "record,code",
    [
        ({"other": 1}, "SCHEMA_EXTRA_FIELDS"),
        ({}, "SCHEMA_MISSING_FIELD"),
        ({"value": "wrong"}, "SCHEMA_FIELD_TYPE"),
        ({"value": True}, "SCHEMA_FIELD_TYPE"),
    ],
)
def test_schema_errors_not_retried_or_echoed(case, record, code):
    fixture = case.fixture(C.DATA_SOURCE, steps=(MockConnectionStep(records=(record,)),) * 3)
    result = case.validate((fixture,), MockValidationPolicy(max_attempts=3))
    item = next(r for r in result.results if r.connection_id == fixture.connection_id)
    assert item.error_code == code and len(item.attempts) == 1
    assert '"records"' not in result.model_dump_json()


def test_authentication_unknown_denied_and_simulated_pass(case):
    api = case.connection(C.API)
    bindings = tuple(
        alter(
            b,
            authentication_requirement=AuthenticationRequirement(
                required=known(True, "fixture"),
                method=known("REFERENCE", "fixture"),
                credential_reference="secret://mock-auth-reference",
            ),
        )
        if b.requirement.requirement_id == api.requirement_id
        else b
        for b in case.plan.bindings
    )
    case.plan = PortingManager().plan_connection_contracts(
        case.agent, case.target, case.harness, bindings=bindings
    )
    for state, expected in [(None, "UNKNOWN"), (False, "BLOCKED"), (True, "MOCK_PASS")]:
        fixture = case.fixture(C.API, authenticated=state)
        result = case.validate((fixture,))
        item = next(r for r in result.results if r.connection_id == fixture.connection_id)
        assert item.status == expected
        if state is not True:
            assert not item.attempts
    assert "mock-auth-reference" not in result.model_dump_json()


def test_denied_capability_has_no_adapter_attempt(case):
    fixture = case.fixture(C.TOOL, capabilities=())
    result = case.validate((fixture,))
    item = next(r for r in result.results if r.connection_id == fixture.connection_id)
    assert (
        item.status == "BLOCKED"
        and item.error_code == "MOCK_CAPABILITY_DENIED"
        and not item.attempts
    )


@pytest.mark.parametrize(
    "kind,step,code",
    [
        (C.API, MockConnectionStep(api_status=500), "MOCK_API_FAILURE"),
        (C.TOOL, MockConnectionStep(tool_exit_code=1), "MOCK_TOOL_FAILURE"),
        (C.SERVICE, MockConnectionStep(available=False), "MOCK_UNAVAILABLE"),
        (
            C.MODEL_ARTIFACT,
            MockConnectionStep(artifact_sha256="b" * 64),
            "MOCK_ARTIFACT_HASH_MISMATCH",
        ),
        (C.NETWORK, MockConnectionStep(), "MOCK_AVAILABILITY_UNKNOWN"),
    ],
)
def test_type_specific_response_checks(case, kind, step, code):
    fixture = case.fixture(kind, steps=(step,))
    result = case.validate((fixture,))
    assert (
        next(r for r in result.results if r.connection_id == fixture.connection_id).error_code
        == code
    )


def test_global_attempt_and_simulated_time_budget(case):
    fixtures = tuple(case.fixture(kind) for kind in C)
    result = case.validate(fixtures, MockValidationPolicy(max_total_attempts=1))
    assert sum(len(r.attempts) for r in result.results) == 1 and result.status == "BLOCKED"
    fixture = case.fixture(
        C.DATA_SOURCE, steps=(MockConnectionStep(simulated_seconds=0.2, records=({"value": 7},)),)
    )
    result = case.validate((fixture,), MockValidationPolicy(total_simulated_seconds=0.1))
    assert not any(r.attempts for r in result.results) and result.status == "BLOCKED"


def test_invalid_budgets_and_oversized_fixtures(case):
    with pytest.raises(ValidationError):
        MockValidationPolicy(max_attempts=4)
    with pytest.raises(ValueError, match="MOCK_CONNECTION_LIMIT"):
        case.validate(policy=MockValidationPolicy(max_connections=1))
    fixture = case.fixture(C.DATA_SOURCE)
    with pytest.raises(ValidationError, match="MOCK_FIXTURE_SIZE_LIMIT"):
        alter(fixture, steps=(MockConnectionStep(records=({"value": "x" * 65536},)),))


def test_context_fingerprint_mismatch_before_adapter(case, monkeypatch):
    def forbidden(*args):
        pytest.fail("Mock adapter called after context mismatch")

    monkeypatch.setattr(MockConnectionAdapter, "_response", forbidden)
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        PortingManager().validate_mock_connections(
            case.agent, alter(case.target, name="other"), case.harness, case.plan
        )
    changed = case.plan.model_copy(update={"agent_source_sha256": "f" * 64})
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        PortingManager().validate_mock_connections(case.agent, case.target, case.harness, changed)
    binding = case.plan.bindings[0]
    changed_binding = alter(binding, requirement=alter(binding.requirement, evidence_id="b" * 64))
    with pytest.raises(ValueError, match="CONNECTION_EVIDENCE_MISMATCH"):
        PortingManager().plan_connection_contracts(
            case.agent, case.target, case.harness, bindings=(changed_binding,)
        )


def test_duplicate_or_stale_fixtures_rejected(case):
    fixture = case.fixture(C.API)
    with pytest.raises(ValueError, match="DUPLICATE_MOCK_FIXTURE"):
        case.validate((fixture, fixture))
    with pytest.raises(ValueError, match="MOCK_FIXTURE_CONTEXT_MISMATCH"):
        case.validate((alter(fixture, connection_sha256="e" * 64),))
    with pytest.raises(ValueError, match="DUPLICATE_CONNECTION_BINDING"):
        PortingManager().plan_connection_contracts(
            case.agent, case.target, case.harness, bindings=(case.plan.bindings[0],) * 2
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("access_granted", True),
        ("execution_authorized", True),
        ("approval_requirement", "APPROVED"),
        ("shell_command", "never-execute"),
    ],
)
def test_connection_cannot_grant_authority(case, field, value):
    connection = case.connection(C.TOOL)
    with pytest.raises(ValidationError):
        ConnectionContract.model_validate({**connection.model_dump(), field: value})


def test_reference_and_credential_boundaries(case):
    binding = case.plan.bindings[0]
    for value in (
        "https://example.invalid",
        "/tmp/file",
        "resource://../escape",
        "secret://actual-secret",
        "mock://a/b",
    ):
        with pytest.raises(ValidationError):
            alter(binding, source_reference=known(value, "fixture"))
    synthetic = "sk-" + "x" * 32
    with pytest.raises(ValidationError) as error:
        alter(case.fixture(C.API), steps=(MockConnectionStep(records=({"value": synthetic},)),))
    assert synthetic not in str(error.value)
    with pytest.raises(ValidationError):
        AuthenticationRequirement(
            required=known(False, "fixture"),
            method=known("REFERENCE", "fixture"),
            credential_reference="secret://ref",
        )


def test_environment_difference_requires_revalidation(case):
    target = alter(
        case.target,
        hardware=alter(
            case.target.hardware,
            platform=alter(case.target.hardware.platform, abi=known("different-abi", "fixture")),
        ),
    )
    harness = HarnessSpecificationGenerator().plan_hardware(case.agent, target)
    plan = PortingManager().plan_connection_contracts(
        case.agent, target, harness, bindings=case.plan.bindings
    )
    result = PortingManager().compare_connection_environments(
        case.agent,
        baseline_target=case.target,
        baseline_harness=case.harness,
        baseline_connections=case.plan,
        target=target,
        harness_plan=harness,
        connection_plan=plan,
    )
    assert result.revalidation_required and not result.real_connections_verified
    assert "hardware.platform.abi" in result.changed_target_paths
    assert result.baseline_plan_sha256 != result.target_plan_sha256


def test_legacy_plan_and_original_files_unchanged(case):
    root = Path(case.agent.source.root)
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}
    legacy = PortingManager().plan_connections(case.agent, case.target, case.harness)
    assert sha(legacy) == sha(case.plan.base_plan)
    case.validate(tuple(case.fixture(kind) for kind in C))
    assert before == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}
    assert case.harness.network == "none" and not case.harness.execution_authorized


def test_missing_schema_and_authentication_are_unknown(case):
    api = case.connection(C.API)
    for updates in (
        {"data_schema": None},
        {"authentication_requirement": AuthenticationRequirement()},
        {"required_capabilities": Fact()},
    ):
        bindings = tuple(
            alter(b, **updates) if b.requirement.requirement_id == api.requirement_id else b
            for b in case.plan.bindings
        )
        plan = PortingManager().plan_connection_contracts(
            case.agent, case.target, case.harness, bindings=bindings
        )
        connection = next(c for c in plan.connections if c.requirement_id == api.requirement_id)
        assert connection.verification_status == "UNKNOWN"
        with pytest.raises(ValidationError, match="CONNECTION_VERIFICATION_STATUS_MISMATCH"):
            alter(connection, verification_status="PLANNED")


def test_schema_and_contract_tampering_stop_before_mock(case, monkeypatch):
    def forbidden(*args):
        pytest.fail("Adapter invoked with changed contract")

    monkeypatch.setattr(MockConnectionAdapter, "_response", forbidden)
    data = case.plan.model_dump(mode="json")
    data["bindings"][0]["data_schema"]["fields"]["value"]["type"] = "string"
    tampered = ConnectionSpecificationPlan.model_validate(data)
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        PortingManager().validate_mock_connections(case.agent, case.target, case.harness, tampered)
    data = case.plan.model_dump(mode="json")
    data["connections"][0]["evidence_id"] = "c" * 64
    with pytest.raises(ValidationError, match="CONNECTION_REQUIREMENT_BINDING_MISMATCH"):
        ConnectionSpecificationPlan.model_validate(data)


def test_source_and_configuration_fingerprint_gate(case):
    root = Path(case.agent.source.root)
    (root / "config.json").write_text('{"input_path":"unobserved-input"}')
    profile = AgentAnalyzer().analyze(
        root,
        agent_id=case.agent.agent_id,
        operational_requirements=case.agent.requirements,
        include_requirement_analysis=True,
    )
    assert profile.source.content_sha256 == case.agent.source.content_sha256
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        PortingManager().validate_mock_connections(profile, case.target, case.harness, case.plan)
    (root / "app.py").write_text("raise RuntimeError('do not execute')\n")
    changed = AgentAnalyzer().analyze(
        root,
        agent_id=case.agent.agent_id,
        operational_requirements=case.agent.requirements,
        include_requirement_analysis=True,
    )
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        PortingManager().validate_mock_connections(changed, case.target, case.harness, case.plan)


def test_incompatible_target_blocks_mock_without_invoking_adapter(case, monkeypatch):
    target = alter(
        case.target,
        hardware=alter(
            case.target.hardware,
            platform=alter(case.target.hardware.platform, architecture=known("aarch64", "fixture")),
        ),
    )
    harness = HarnessSpecificationGenerator().plan_hardware(case.agent, target)
    plan = PortingManager().plan_connection_contracts(
        case.agent, target, harness, bindings=case.plan.bindings
    )

    def forbidden(*args):
        pytest.fail("Adapter invoked for unsupported target")

    monkeypatch.setattr(MockConnectionAdapter, "_response", forbidden)
    result = PortingManager().validate_mock_connections(case.agent, target, harness, plan)
    assert result.status == "BLOCKED" and all(not r.attempts for r in result.results)
    assert all(r.error_code == "TARGET_UNSUPPORTED" for r in result.results)


def test_mock_time_budget_uses_decimal_seconds(case):
    planned = [c for c in case.plan.connections if c.verification_status == "PLANNED"][:2]
    fixtures = []
    for connection, seconds in zip(planned, (0.1, 0.2), strict=True):
        step = MockConnectionStep(
            simulated_seconds=seconds,
            records=({"value": 1},),
            available=True,
            api_status=200,
            tool_exit_code=0,
            artifact_sha256="a" * 64,
        )
        fixtures.append(
            MockConnectionFixture(
                connection_id=connection.connection_id,
                connection_sha256=sha(connection),
                supported_capabilities=connection.required_capabilities.value,
                steps=(step,),
            )
        )
    result = case.validate(tuple(fixtures), MockValidationPolicy(total_simulated_seconds=0.3))
    assert sum(r.status == "MOCK_PASS" for r in result.results) == 2


def test_result_cannot_claim_real_verification_or_hide_unknown(case):
    result = case.validate((case.fixture(C.API),))
    for update in (
        {"real_connections_verified": True},
        {"execution_authorized": True},
        {"evidence": "MEASURED"},
        {"status": "MOCK_PASS"},
    ):
        with pytest.raises(ValidationError):
            alter(result, **update)
    with pytest.raises(ValidationError, match="DUPLICATE_MOCK_RESULT"):
        alter(result, results=(result.results[0],) * 2)


def test_capability_and_authentication_reference_scopes(case):
    connection = case.connection(C.API)
    with pytest.raises(ValidationError, match="CONNECTION_CAPABILITY_SCOPE_MISMATCH"):
        alter(connection, required_capabilities=known(("WRITE",), "unapproved scope"))
    with pytest.raises(ValidationError):
        alter(connection, required_capabilities=known(("PRIVILEGED",), "unapproved scope"))
    for ref in ("secret://../escape", "env://path/value", "https://private.invalid"):
        with pytest.raises(ValidationError):
            AuthenticationRequirement(
                required=known(True, "fixture"),
                method=known("REFERENCE", "fixture"),
                credential_reference=ref,
            )


def test_fixture_payload_nonfinite_and_no_executable_backend(case):
    fixture = case.fixture(C.API)
    with pytest.raises(ValidationError):
        alter(fixture, backend="NETWORK")
    with pytest.raises(ValidationError):
        alter(fixture, steps=(MockConnectionStep(records=({"value": float("nan")},)),))


def test_response_hash_preserves_business_timestamp_fields(case):
    connection = case.connection(C.DATA_SOURCE)
    bindings = tuple(
        alter(b, data_schema=alter(b.data_schema, allow_extra=True))
        if b.requirement.requirement_id == connection.requirement_id
        else b
        for b in case.plan.bindings
    )
    case.plan = PortingManager().plan_connection_contracts(
        case.agent, case.target, case.harness, bindings=bindings
    )
    hashes = []
    for timestamp in ("first-business-time", "second-business-time"):
        fixture = case.fixture(
            C.DATA_SOURCE,
            steps=(
                MockConnectionStep(
                    records=(
                        {"value": 1, "schema_version": "business-data", "created_at": timestamp},
                    )
                ),
            ),
        )
        result = case.validate((fixture,))
        item = next(r for r in result.results if r.connection_id == fixture.connection_id)
        assert item.status == "MOCK_PASS"
        hashes.append(item.response_sha256)
    assert hashes[0] != hashes[1]


def test_unknown_target_reference_cannot_be_planned(case):
    with pytest.raises(ValidationError, match="CONNECTION_VERIFICATION_STATUS_MISMATCH"):
        alter(case.connection(C.API), target_reference=Fact())
