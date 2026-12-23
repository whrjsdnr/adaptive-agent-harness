"""Compare new observations only; never inherit previous SOC validation claims."""

import math

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.equivalence import (
    EquivalenceCheck,
    EquivalenceComparison,
    EquivalenceObservation,
    EquivalencePlan,
)


def compare_equivalence(
    plan: EquivalencePlan,
    native: EquivalenceObservation,
    container: EquivalenceObservation,
) -> EquivalenceComparison:
    # Revalidate nested mutable mappings, even when supplied as model instances.
    plan = EquivalencePlan.model_validate_json(plan.model_dump_json())
    native = EquivalenceObservation.model_validate_json(native.model_dump_json())
    container = EquivalenceObservation.model_validate_json(container.model_dump_json())
    digest = content_hash(plan.model_dump(mode="json"))
    if (
        native.mode != "NATIVE"
        or container.mode != "CONTAINER"
        or native.run_id == container.run_id
        or native.plan_sha256 != digest
        or container.plan_sha256 != digest
    ):
        raise ValueError("EQUIVALENCE_PROVENANCE_MISMATCH")
    checks = {}
    for key in EquivalenceCheck:
        left, right = native.checks[key], container.checks[key]
        if "FAILED" in (left.status, right.status):
            checks[key] = "MISMATCH"
        elif "NOT_TESTED" in (left.status, right.status):
            checks[key] = "NOT_TESTED"
        elif "UNSUPPORTED" in (left.status, right.status):
            checks[key] = "UNSUPPORTED"
        else:
            match = left.exact_facts_sha256 == right.exact_facts_sha256
            match &= set(left.numeric) == set(right.numeric)
            for name, values in left.numeric.items():
                other = right.numeric.get(name, ())
                match &= len(values) == len(other)
                # Native is the declared reference, not whichever value is larger.
                match &= all(
                    abs(a - b)
                    <= plan.numeric_absolute_tolerance + plan.numeric_relative_tolerance * abs(a)
                    and math.isfinite(a - b)
                    for a, b in zip(values, other, strict=False)
                )
            checks[key] = "MATCH" if match else "MISMATCH"
    status = (
        "FAILED"
        if "MISMATCH" in checks.values()
        else "VERIFIED"
        if all(value == "MATCH" for value in checks.values())
        else "PARTIALLY_VERIFIED"
        if "MATCH" in checks.values()
        else "INCONCLUSIVE"
    )
    return EquivalenceComparison(
        plan_sha256=digest,
        run_ids=(native.run_id, container.run_id),
        status=status,
        checks=checks,
        optimization_eligible=status == "VERIFIED",
    )
