"""Pure Porting planning helpers and a bounded in-memory mock adapter. No I/O."""

import hashlib
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from adaptive_agent_harness.contracts import AgentProfile, TargetProfile, known
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.connections import (
    ConnectionBinding,
    ConnectionContract,
    ConnectionSpecificationPlan,
    ConnectionType,
    MockConnectionAttempt,
    MockConnectionFixture,
    MockConnectionResult,
    MockConnectionStep,
    MockConnectionValidation,
    MockValidationPolicy,
)
from adaptive_agent_harness.contracts.hardware_planning import (
    HardwareHarnessPlan,
    PortingConnectionPlan,
    TargetReference,
)
from adaptive_agent_harness.contracts.requirements import RequirementType as T
from adaptive_agent_harness.data.local import DataFailure, validate_record
from adaptive_agent_harness.harness._utils import canonical_json

_TYPES = {
    T.DATA_INPUT: ConnectionType.DATA_SOURCE,
    T.DATA_PIPELINE: ConnectionType.DATA_SOURCE,
    T.DATA_OUTPUT: ConnectionType.DATA_SINK,
    T.LOG_OUTPUT: ConnectionType.DATA_SINK,
    T.EXTERNAL_API: ConnectionType.API,
    T.TOOL: ConnectionType.TOOL,
    T.EXTERNAL_SERVICE: ConnectionType.SERVICE,
    T.MODEL_ARTIFACT: ConnectionType.MODEL_ARTIFACT,
    T.FILESYSTEM: ConnectionType.FILESYSTEM,
    T.NETWORK: ConnectionType.NETWORK,
}


def _specification(
    agent: AgentProfile,
    target: TargetProfile,
    harness: HardwareHarnessPlan,
    base: PortingConnectionPlan,
    bindings: tuple[ConnectionBinding, ...],
) -> ConnectionSpecificationPlan:
    if len(bindings) > 256:
        raise ValueError("CONNECTION_BINDING_LIMIT")
    bindings = tuple(ConnectionBinding.model_validate_json(b.model_dump_json()) for b in bindings)
    supplied = {b.requirement.requirement_id: b for b in bindings}
    if len(supplied) != len(bindings):
        raise ValueError("DUPLICATE_CONNECTION_BINDING")
    requirements = {item.requirement.requirement_id: item for item in base.items}
    for requirement_id, binding in supplied.items():
        item = requirements.get(requirement_id)
        if item is None or item.requirement.evidence_id != binding.requirement.evidence_id:
            raise ValueError("CONNECTION_EVIDENCE_MISMATCH")
        if item.requirement_type not in _TYPES:
            raise ValueError("UNMAPPED_CONNECTION_REQUIREMENT")
    connections, unmapped = [], []
    context = content_hash(base.model_dump(mode="json"))
    for item in base.items:
        if item.requirement_type not in _TYPES:
            unmapped.append(item.requirement)
            continue
        binding = supplied.get(item.requirement.requirement_id) or ConnectionBinding(
            requirement=item.requirement
        )
        fields = dict(
            connection_id=uuid5(
                NAMESPACE_URL,
                context
                + ":"
                + str(item.requirement.requirement_id)
                + ":"
                + content_hash(binding.model_dump(mode="json")),
            ),
            requirement_id=item.requirement.requirement_id,
            evidence_id=item.requirement.evidence_id,
            requirement_type=item.requirement_type,
            requirement_status=item.verification_status,
            connection_type=_TYPES[item.requirement_type],
            source_reference=binding.source_reference,
            target_reference=known(
                "target://" + str(target.target_id), "TargetProfile identity only; no access grant"
            ),
            required_capabilities=binding.required_capabilities,
            authentication_requirement=binding.authentication_requirement,
            artifact_sha256=binding.artifact_sha256,
        )
        if binding.data_schema is not None:
            fields["data_schema_reference"] = known(
                content_hash(binding.data_schema.model_dump(mode="json")),
                "Explicit interface schema declaration",
            )
        prototype = ConnectionContract.model_construct(**fields)
        connections.append(
            ConnectionContract(
                **fields, verification_status="PLANNED" if prototype.specified else "UNKNOWN"
            )
        )
    target_evidence = {
        ref.path: ref for check in harness.compatibility.checks for ref in check.target_evidence
    }
    target_data = target.model_dump(mode="json")
    for path in ("hardware.platform.abi", "hardware.resources.storage_available_bytes", "kind"):
        value = target_data
        for part in path.split("."):
            value = value.get(part) if value is not None else None
        target_evidence[path] = TargetReference(
            path=path, snapshot=value, sha256=content_hash(value)
        )
    return ConnectionSpecificationPlan(
        agent_profile_sha256=content_hash(agent.model_dump(mode="json")),
        agent_source_sha256=agent.source.content_sha256,
        base_plan=base,
        bindings=tuple(sorted(bindings, key=lambda b: str(b.requirement.requirement_id))),
        connections=tuple(connections),
        target_evidence=tuple(target_evidence[key] for key in sorted(target_evidence)),
        target_compatibility=harness.compatibility.report.verdict,
        unmapped_requirements=tuple(unmapped),
    )


class MockConnectionAdapter:
    """Fixed response semantics. Never imports Agents, resolves references or calls tools."""

    @staticmethod
    def _response(
        connection: ConnectionContract, binding: ConnectionBinding, step: MockConnectionStep
    ):
        if step.outcome != "SUCCESS":
            return (
                ("TIMEOUT", "MOCK_TIMEOUT")
                if step.outcome == "TIMEOUT"
                else ("FAIL", "MOCK_FAILURE")
            )
        kind = connection.connection_type
        if kind == ConnectionType.API:
            if step.api_status is None:
                return "UNKNOWN", "MOCK_API_STATUS_UNKNOWN"
            if not 200 <= step.api_status < 300:
                return "FAIL", "MOCK_API_FAILURE"
        if kind == ConnectionType.TOOL:
            if step.tool_exit_code is None:
                return "UNKNOWN", "MOCK_TOOL_STATUS_UNKNOWN"
            if step.tool_exit_code != 0:
                return "FAIL", "MOCK_TOOL_FAILURE"
        if kind in (
            ConnectionType.SERVICE,
            ConnectionType.FILESYSTEM,
            ConnectionType.NETWORK,
            ConnectionType.DATA_SINK,
        ):
            if step.available is None:
                return "UNKNOWN", "MOCK_AVAILABILITY_UNKNOWN"
            if not step.available:
                return "FAIL", "MOCK_UNAVAILABLE"
        if kind == ConnectionType.MODEL_ARTIFACT:
            if step.artifact_sha256 is None:
                return "UNKNOWN", "MOCK_ARTIFACT_METADATA_UNKNOWN"
            if step.artifact_sha256 != connection.artifact_sha256.value:
                return "FAIL", "MOCK_ARTIFACT_HASH_MISMATCH"
        if not step.records:
            return "FAIL", "MOCK_RESPONSE_EMPTY"
        try:
            for record in step.records:
                validate_record(record, binding.data_schema, csv_input=False)
        except DataFailure as exc:
            return "FAIL", "SCHEMA_" + exc.code
        return "MOCK_PASS", None


def _validate_mock(
    plan: ConnectionSpecificationPlan,
    fixtures: tuple[MockConnectionFixture, ...],
    policy: MockValidationPolicy,
) -> MockConnectionValidation:
    # Manager revalidates full source/target/evidence context before entering this helper.
    policy = MockValidationPolicy.model_validate_json(policy.model_dump_json())
    if len(plan.connections) > policy.max_connections or len(fixtures) > policy.max_connections:
        raise ValueError("MOCK_CONNECTION_LIMIT")
    fixtures = tuple(
        MockConnectionFixture.model_validate_json(f.model_dump_json()) for f in fixtures
    )
    supplied = {f.connection_id: f for f in fixtures}
    if len(supplied) != len(fixtures):
        raise ValueError("DUPLICATE_MOCK_FIXTURE")
    connections = {c.connection_id: c for c in plan.connections}
    for key, fixture in supplied.items():
        if key not in connections or fixture.connection_sha256 != content_hash(
            connections[key].model_dump(mode="json")
        ):
            raise ValueError("MOCK_FIXTURE_CONTEXT_MISMATCH")
    bindings = {b.requirement.requirement_id: b for b in plan.bindings}
    remaining_attempts, remaining_seconds = (
        policy.max_total_attempts,
        Decimal(str(policy.total_simulated_seconds)),
    )
    results = []
    for connection in plan.connections:
        fixture = supplied.get(connection.connection_id)
        status, code, attempts, response_hash = (
            "UNKNOWN",
            "CONNECTION_REQUIREMENTS_UNKNOWN",
            [],
            None,
        )
        if plan.target_compatibility == "UNSUPPORTED":
            status, code = "BLOCKED", "TARGET_UNSUPPORTED"
        elif connection.verification_status == "PLANNED" and fixture is not None:
            auth = connection.authentication_requirement.required.value
            if not set(connection.required_capabilities.value) <= set(
                fixture.supported_capabilities
            ):
                status, code = "BLOCKED", "MOCK_CAPABILITY_DENIED"
            elif auth and fixture.authentication_satisfied.value is not True:
                status, code = (
                    ("UNKNOWN", "MOCK_AUTHENTICATION_UNKNOWN")
                    if fixture.authentication_satisfied.value is None
                    else ("BLOCKED", "MOCK_AUTHENTICATION_DENIED")
                )
            else:
                for index in range(policy.max_attempts):
                    if index >= len(fixture.steps):
                        status, code = "UNKNOWN", "MOCK_FIXTURE_EXHAUSTED"
                        break
                    step = fixture.steps[index]
                    duration = (
                        policy.timeout_seconds
                        if step.outcome == "TIMEOUT"
                        else min(step.simulated_seconds, policy.timeout_seconds)
                    )
                    if remaining_attempts == 0 or Decimal(str(duration)) > remaining_seconds:
                        status, code = "BLOCKED", "MOCK_BUDGET_EXHAUSTED"
                        break
                    remaining_attempts -= 1
                    remaining_seconds -= Decimal(str(duration))
                    if step.simulated_seconds > policy.timeout_seconds or step.outcome == "TIMEOUT":
                        status, code = "TIMEOUT", "MOCK_TIMEOUT"
                    else:
                        status, code = MockConnectionAdapter._response(
                            connection, bindings[connection.requirement_id], step
                        )
                    attempts.append(
                        MockConnectionAttempt(
                            attempt=index + 1,
                            status=status,
                            error_code=code,
                            simulated_seconds=duration,
                        )
                    )
                    if status == "MOCK_PASS":
                        # Preserve business fields named created_at/schema_version in mock data.
                        response_hash = hashlib.sha256(
                            canonical_json(step.model_dump(mode="json", exclude={"created_at"}))
                        ).hexdigest()
                    # Retry only simulated transport errors, never schema/auth/policy failures.
                    if code not in (
                        "MOCK_TIMEOUT",
                        "MOCK_FAILURE",
                        "MOCK_API_FAILURE",
                        "MOCK_UNAVAILABLE",
                    ):
                        break
        elif connection.verification_status == "PLANNED":
            code = "MOCK_FIXTURE_MISSING"
        results.append(
            MockConnectionResult(
                connection_id=connection.connection_id,
                connection_sha256=content_hash(connection.model_dump(mode="json")),
                status=status,
                error_code=code,
                attempts=tuple(attempts),
                response_sha256=response_hash,
            )
        )
    unknowns = (
        ("UNMAPPED_ENVIRONMENT_REQUIREMENTS_REMAIN_UNKNOWN",) if plan.unmapped_requirements else ()
    )
    status = next(
        (
            s
            for s in ("BLOCKED", "FAIL", "TIMEOUT", "UNKNOWN")
            if any(r.status == s for r in results)
        ),
        "UNKNOWN" if not results or unknowns else "MOCK_PASS",
    )
    return MockConnectionValidation(
        connection_plan_sha256=content_hash(plan.model_dump(mode="json")),
        harness_plan_sha256=plan.base_plan.harness_plan_sha256,
        agent_source_sha256=plan.agent_source_sha256,
        analysis_sha256=plan.base_plan.analysis_sha256,
        target_sha256=plan.base_plan.target_sha256,
        policy=policy,
        status=status,
        results=tuple(results),
        unknowns=unknowns,
    )
