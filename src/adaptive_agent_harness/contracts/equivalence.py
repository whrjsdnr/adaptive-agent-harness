"""Predeclared SOC native/container evidence, independent of Agent implementation."""

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from .base import SHA256, Contract

SOC_REVISION = "e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b"


class EquivalenceCheck(StrEnum):
    LIFECYCLE = "initialization_shutdown"
    ARTIFACTS = "artifact_loading"
    INFERENCE = "quality_edge_dns_inference"
    RUNTIME = "runtime_transitions"
    ASSESSMENT = "assessment"
    POLICY = "policy"
    TOOLS = "read_only_tools"
    AUDIT = "audit"
    RESTORE = "restore_restart"
    UNKNOWN = "errors_unknown"


class EquivalencePlan(Contract):
    """Must be persisted/reviewed before execution; tolerances cannot be relaxed."""

    agent_revision: Literal[SOC_REVISION] = SOC_REVISION
    agent_source_sha256: SHA256
    input_sha256: SHA256
    artifact_inventory_sha256: SHA256
    configuration_sha256: SHA256
    evaluator_sha256: SHA256
    # Backend versions must match; host OS/kernel provenance is recorded separately.
    dependency_versions_sha256: SHA256
    numeric_absolute_tolerance: Literal[0.000001] = 0.000001
    numeric_relative_tolerance: Literal[0.00001] = 0.00001
    required_checks: tuple[EquivalenceCheck, ...] = tuple(EquivalenceCheck)

    @model_validator(mode="after")
    def full_scope(self) -> Self:
        if self.required_checks != tuple(EquivalenceCheck):
            raise ValueError("SOC equivalence scope cannot be reduced")
        return self


FiniteNumber = Annotated[float, Field(strict=True, allow_inf_nan=False)]
NumericValues = Annotated[tuple[FiniteNumber, ...], Field(min_length=1, max_length=64)]


class CheckObservation(Contract):
    status: Literal["OBSERVED", "FAILED", "NOT_TESTED", "UNSUPPORTED"]
    # Hash normalized semantic fields only: no internal prompts/tool arguments.
    exact_facts_sha256: SHA256 | None = None
    numeric: dict[Annotated[str, Field(pattern=r"^[a-z0-9_.-]{1,80}$")], NumericValues] = Field(
        default_factory=dict, max_length=16
    )
    reason_code: Annotated[str, Field(pattern=r"^[A-Z0-9_]{1,80}$")]

    @model_validator(mode="after")
    def evidence_not_claim(self) -> Self:
        if self.status == "OBSERVED":
            if self.exact_facts_sha256 is None:
                raise ValueError("Observed checks require semantic evidence")
        elif self.exact_facts_sha256 is not None or self.numeric:
            raise ValueError("Unverified checks cannot carry successful observations")
        return self


class EquivalenceObservation(Contract):
    run_id: UUID
    mode: Literal["NATIVE", "CONTAINER"]
    plan_sha256: SHA256
    checks: dict[EquivalenceCheck, CheckObservation]

    @model_validator(mode="after")
    def all_checks_explicit(self) -> Self:
        if set(self.checks) != set(EquivalenceCheck):
            raise ValueError("Every check must be observed or explicitly unverified")
        for check, result in self.checks.items():
            if result.numeric and check != EquivalenceCheck.INFERENCE:
                raise ValueError("Security, state and assessment checks require exact equality")
            if check == EquivalenceCheck.INFERENCE and result.status == "OBSERVED":
                if not {"quality", "edge", "dns"} <= set(result.numeric):
                    raise ValueError("All three real inference outputs are required")
        return self


class EquivalenceComparison(Contract):
    plan_sha256: SHA256
    run_ids: tuple[UUID, UUID]
    status: Literal["VERIFIED", "PARTIALLY_VERIFIED", "INCONCLUSIVE", "FAILED"]
    checks: dict[EquivalenceCheck, Literal["MATCH", "MISMATCH", "NOT_TESTED", "UNSUPPORTED"]]
    optimization_eligible: StrictBool = False

    @model_validator(mode="after")
    def gate(self) -> Self:
        all_match = set(self.checks) == set(EquivalenceCheck) and all(
            result == "MATCH" for result in self.checks.values()
        )
        if self.optimization_eligible != (self.status == "VERIFIED" and all_match):
            raise ValueError("Optimization requires complete equivalence")
        if (self.status == "VERIFIED") != all_match:
            raise ValueError("VERIFIED requires all checks to match")
        return self
