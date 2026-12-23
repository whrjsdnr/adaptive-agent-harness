"""Prepare exact REQUESTED execution scopes, never issue or execute approval."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    IntegrationAction,
    IntegrationApproval,
    OnboardedAgent,
    PlatformConfiguration,
    require_trial_namespace_policy,
)
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionApproval
from adaptive_agent_harness.contracts.runtime import BaselinePlan, ExecutionApproval
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.runtime.managed import implementation_hash


def execution_policy_binding(
    configuration: PlatformConfiguration,
    record: OnboardedAgent,
    ticket: IntegratedExecutionRequest,
) -> dict:
    """Static cross-policy gate, not execution authority or live Docker attestation."""
    require_trial_namespace_policy(configuration, ticket.runtime_approval)
    target_hash = content_hash(record.target.model_dump(mode="json"))
    if (
        ticket.context.target_profile_sha256 != target_hash
        or record.context.target_profile_sha256 != target_hash
        or ticket.context.target_id != record.target.target_id
        or record.specification.input_fingerprints.get("target") != target_hash
    ):
        raise ValueError("POLICY_TARGET_FINGERPRINT_MISMATCH")
    permit = ticket.runtime_approval
    if permit.implementation_sha256 != implementation_hash():
        raise ValueError("EXECUTION_IMPLEMENTATION_CHANGED")
    if any(datetime.now(UTC) >= grant.expires_at for grant in ticket.approvals):
        raise ValueError("EXECUTION_APPROVAL_EXPIRED")
    if permit.execution.mode != "TRUSTED_LOCAL_TRIAL":
        raise ValueError("LOCAL_TRIAL_SCOPE_REQUIRED")
    if permit.resource_budget != record.specification.resource_limits:
        raise ValueError("POLICY_RESOURCE_BUDGET_MISMATCH")
    if permit.pids_budget != record.specification.security.pids_limit:
        raise ValueError("POLICY_PID_BUDGET_MISMATCH")
    if any(
        value is None
        for limits in (record.specification.resource_limits, configuration.capacity)
        for value in (limits.cpu_cores, limits.ram_bytes)
    ):
        raise ValueError("POLICY_RESOURCE_BUDGET_UNKNOWN")
    if (
        record.specification.resource_limits.cpu_cores > configuration.capacity.cpu_cores
        or record.specification.resource_limits.ram_bytes > configuration.capacity.ram_bytes
    ):
        raise ValueError("POLICY_CAPACITY_EXCEEDED")
    isolation = {
        "security": record.specification.security.model_dump(mode="json"),
        "network": configuration.runtime_network,
        "allow_shared_user_namespace": permit.allow_shared_user_namespace,
        "separate_namespace_attested_by_adapter": False,
    }
    return {
        "platform_policy_sha256": content_hash(configuration.model_dump(mode="json")),
        "runtime_isolation_sha256": content_hash(isolation),
        "runtime_isolation": isolation,
        "trial_scope": permit.scope,
        "user_namespace_requirement": "EXPLICIT_SHARED_LOCAL_TRIAL",
        "docker_user_namespace_capability": "SEPARATE_NAMESPACE_UNVERIFIED",
        "target_security_requirement": "NO_DEDICATED_FIELD_PLATFORM_POLICY_ENFORCED",
        "target_profile_sha256": target_hash,
        "approval_sha256": content_hash(permit.model_dump(mode="json")),
        "execution_request_sha256": ticket.subject_sha256,
        "execution_implementation_sha256": permit.implementation_sha256,
        "run_id": str(permit.run_id),
        "expires_at": permit.expires_at.isoformat(),
        "verification": "STATIC_ONLY_LIVE_PREFLIGHT_REQUIRED",
    }


def prepare_execution_review(
    record: OnboardedAgent,
    plan: BaselinePlan,
    *,
    output_directory: Path,
    docker_sha256: str,
    base_image_id: str,
    allow_shared_user_namespace: bool = False,
    expires_at: datetime | None = None,
    candidate_id: UUID | None = None,
    execution_approval: ExecutionApproval | None = None,
) -> IntegratedExecutionRequest:
    if record.blockers:
        raise ValueError("ENVIRONMENT_NOT_READY")
    package = ContainerHarnessBuilder().verify(Path(record.package_directory))
    execution = execution_approval or ExecutionApproval(
        approval_id=uuid4(),
        approved_by="PENDING explicit operator review",
        mode="TRUSTED_LOCAL_TRIAL",
        agent_source_sha256=record.context.source_sha256,
        source_bundle_sha256=package.source_bundle_sha256,
        specification_sha256=record.context.harness_specification_sha256,
        manifest_sha256=record.context.package_sha256,
        reviewed_unknowns=record.specification.unknowns,
    )
    permit = ManagedExecutionApproval(
        execution=execution,
        run_id=uuid4(),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        implementation_sha256=implementation_hash(),
        docker_sha256=docker_sha256,
        base_image_id=base_image_id,
        expires_at=expires_at or datetime.now(UTC) + timedelta(days=7),
        allow_shared_user_namespace=allow_shared_user_namespace,
        scope="SINGLE_APPROVED_CONTAINER_TRIAL",
        resource_budget=record.specification.resource_limits,
        pids_budget=record.specification.security.pids_limit,
        max_run_seconds=plan.timeout_seconds,
        max_build_seconds=plan.build_timeout_seconds,
        allow_prepared_data=record.specification.data_requirement is not None,
        allow_preinstalled=record.specification.installation.mode == "PREINSTALLED",
        allow_support_files=bool(record.specification.support_files),
    )
    context = record.context.model_copy(
        update={
            "run_id": permit.run_id,
            "execution_approval_id": execution.approval_id,
            "candidate_id": candidate_id,
        }
    )
    grants = tuple(
        IntegrationApproval(
            action=action,
            subject_sha256="0" * 64,
            approved_by="PENDING explicit operator review",
            expires_at=permit.expires_at,
        )
        for action in (
            IntegrationAction.BUILD,
            IntegrationAction.EXECUTE,
            IntegrationAction.TERMINATE,
        )
    )
    draft = IntegratedExecutionRequest(
        context=context,
        baseline_plan=plan,
        runtime_approval=permit,
        approvals=grants,
        output_directory=str(output_directory.absolute()),
    )
    return IntegratedExecutionRequest.model_validate(
        {
            **draft.model_dump(),
            "approvals": tuple(
                g.model_copy(update={"subject_sha256": draft.subject_sha256}) for g in grants
            ),
        }
    )


def accept_reviewed_request(
    request: IntegratedExecutionRequest, *, review_sha256: str, actor_reference: str
) -> IntegratedExecutionRequest:
    """Trusted CLI boundary only, AFTER the operator supplies the exact file SHA.

    This records the external approval; it does not verify a digital signature or
    authenticate a remote operator. The general platform never calls this helper.
    """
    grants = tuple(
        IntegrationApproval.model_validate(
            {
                **g.model_dump(),
                "status": "APPROVED",
                "review_sha256": review_sha256,
                "approved_by": actor_reference,
            }
        )
        for g in request.approvals
    )
    result = IntegratedExecutionRequest.model_validate(
        {**request.model_dump(), "approvals": grants}
    )
    result.require_execution()
    return result
