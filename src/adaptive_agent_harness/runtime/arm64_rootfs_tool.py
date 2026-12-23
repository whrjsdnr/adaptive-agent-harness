"""RootFS tool adapter over existing authority, Audit writer and immutable receipts."""

import errno
import hashlib
import re
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.porting.arm64_materialization import (
    guest_layer_subject,
    materialize_rootfs,
    verify_guest_layer,
    write_guest_layer,
)
from adaptive_agent_harness.porting.vision_standalone_review import digest, save_once
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.vision_standalone import Arm64RootfsAuthority


class PydanticRootfsContentGate:
    """Exact pre-placement gate using the existing content scanner/approval model.

    Other members must retain their prior bound Artifact policy evidence. This
    gate cannot grant a content exception to another file or environment.
    """

    def __init__(
        self,
        plan: dict,
        environment_sha256: str,
        pending: dict,
        *,
        approval,
        read_archive,
        check=lambda: None,
    ):
        from adaptive_agent_harness.contracts.wheel_policy import CredentialContentReview

        self.plan, self.environment = plan, environment_sha256
        self.review = CredentialContentReview.model_validate(pending["review"])
        self.target = "opt/vision-runtime/" + self.review.member
        check()
        plan_sha256 = content_hash(plan)
        check()
        if (
            pending["environment_sha256"] != environment_sha256
            or content_hash(pending["environment"]) != environment_sha256
            or pending["environment"]["materialization_plan_sha256"] != plan_sha256
            or pending["environment"]["mount_contract_sha256"]
            != content_hash(
                {k: v for k, v in pending["mount_contract"].items() if k != "environment_sha256"}
            )
            or pending["materialization_plan_sha256"] != plan_sha256
            or pending["review_sha256"] != content_hash(self.review.model_dump(mode="json"))
            or plan["entries"][self.target]["sha256"] != self.review.member_sha256
        ):
            raise ValueError("ARM64_ROOTFS_CONTENT_ENVIRONMENT_CHANGED")
        self.approval, self.read_archive = approval, read_archive

    def __call__(self, name: str, row: dict) -> None:
        if row != self.plan["sources"][name]:
            raise ValueError("ARM64_ROOTFS_CONTENT_SOURCE_CHANGED")
        if name != self.target:
            return
        from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content

        found = 0
        for member, body in self.read_archive(row["archive"], {row["member"]}):
            if member != row["member"] or found:
                raise ValueError("ARM64_ROOTFS_CONTENT_MEMBER_SET")
            raw = body.read(2 * 1024**2 + 1)
            if len(raw) != row["bytes"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("ARM64_ROOTFS_CONTENT_BYTES_CHANGED")
            authorize_packaging_content(
                self.review.member,
                raw,
                name=self.review.distribution,
                version=self.review.version,
                wheel_sha256=self.review.wheel_sha256,
                runtime_sha256=self.environment,
                reviews=(self.review,),
                approvals=() if self.approval is None else (self.approval,),
            )
            found += 1
        if found != 1:
            raise ValueError("ARM64_ROOTFS_CONTENT_MEMBER_MISSING")


def invoke_rootfs_tool(
    authority: Arm64RootfsAuthority,
    plan: dict,
    approval: IntegrationApproval,
    *,
    read_archive,
    check,
    inspect_content,
    audit,
    pending_content_review=None,
    environment_sha256=None,
    credential_approval=None,
    guest_layer_approval=None,
    diagnostics=None,
) -> dict:
    """Caller has validated SESSION_OPEN grants; never dispatch QEMU or Docker here."""
    check()
    if (
        not isinstance(authority, Arm64RootfsAuthority)
        or content_hash(plan) != authority.policy.materialization_plan_sha256
        or content_hash(plan["entries"]) != authority.policy.rootfs_manifest_sha256
        or approval.review_sha256 != authority.policy.review_sha256
        or plan.get("implementation_sha256") != implementation_hash()
    ):
        raise ValueError("ARM64_ROOTFS_TOOL_SCOPE")
    check()
    approval.require(IntegrationAction.TOOL, content_hash(plan))
    check()
    if "security_projection" in plan:
        if (
            not pending_content_review
            or not environment_sha256
            or authority.policy.environment_sha256 != environment_sha256
        ):
            raise ValueError("ARM64_PROJECTED_ROOTFS_CONTENT_BINDING_REQUIRED")
        layer_path = Path(plan["destination"]).parent / "rootfs-layer.tar"
        if (
            guest_layer_approval is None
            or guest_layer_approval.review_sha256 != authority.policy.review_sha256
        ):
            raise ValueError("ARM64_ROOTFS_GUEST_LAYER_APPROVAL_REQUIRED")
        guest_layer_approval.require(IntegrationAction.TOOL, guest_layer_subject(plan, layer_path))
        inspect_content = PydanticRootfsContentGate(
            plan,
            environment_sha256,
            pending_content_review,
            approval=credential_approval,
            read_archive=read_archive,
            check=check,
        )
    check()
    run_id = authority.reserve_phase(
        "rootfs",
        rationale="Exact approved RootFS placement",
        revision_sha256=plan["implementation_sha256"],
    )
    receipt = Path(plan["destination"]).parent / (run_id + ".receipt.json")
    try:
        if (
            audit([{"kind": "ROOTFS_START", "run_id": run_id, "plan_sha256": content_hash(plan)}])[
                "committed"
            ]
            != 1
        ):
            raise ValueError("ARM64_ROOTFS_AUDIT_COMMIT")
        result = materialize_rootfs(
            plan,
            approval,
            read_archive=read_archive,
            check=check,
            inspect_content=inspect_content,
            diagnostics=diagnostics,
        )
        if "security_projection" in plan:
            result["guest_layer"] = write_guest_layer(
                plan,
                layer_path,
                guest_layer_approval,
                check=check,
                diagnostics=diagnostics,
            )
            result["guest_layer"]["verification"] = verify_guest_layer(
                layer_path, plan, check=check
            )
        if (
            audit(
                [{"kind": "ROOTFS_RESULT", "run_id": run_id, "result_sha256": content_hash(result)}]
            )["committed"]
            != 1
        ):
            raise ValueError("ARM64_ROOTFS_AUDIT_COMMIT")
        checkpoint = audit.finish_storage()
        if not checkpoint["verified"]:
            raise ValueError("ARM64_ROOTFS_AUDIT_CHECKPOINT")
        accepted = result["verified_content_modes_links"] and result["ownership_verified"]
        body = {
            "scope": "ROOTFS_TOOL_OUTPUT_NOT_SESSION_OR_RUNTIME_COMPLETION",
            "run_id": run_id,
            "plan_sha256": content_hash(plan),
            "result": result,
            "checkpoint": checkpoint,
            "accepted": accepted,
            "guest_execution": False,
        }
        save_once(receipt, body)
        authority.settle_phase(run_id, digest(receipt.read_bytes()), accepted=accepted)
        return {"receipt": str(receipt), "accepted": accepted, "result": result}
    except BaseException as error:
        code = str(error).partition(":")[0]
        if not re.fullmatch(r"[A-Z0-9_]{1,128}", code):
            code = type(error).__name__
        failure = {
            "scope": "ROOTFS_FAILURE_PRESERVE_OUTPUT",
            "run_id": run_id,
            "type": type(error).__name__,
            "code": code,
            "runtime_verified": False,
            "errno": getattr(error, "errno", None),
            "failure_category": "PROCESS_CREATION_EAGAIN"
            if isinstance(error, BlockingIOError) and error.errno == errno.EAGAIN
            else "ROOTFS_TOOL_FAILURE",
        }
        try:
            failure["audit_failure_committed"] = (
                audit(
                    [
                        {
                            "kind": "ROOTFS_FAILURE",
                            "run_id": run_id,
                            "code": code,
                            "errno": failure["errno"],
                            "failure_category": failure["failure_category"],
                        }
                    ]
                )["committed"]
                == 1
            )
            if not failure["audit_failure_committed"]:
                raise ValueError("ARM64_ROOTFS_FAILURE_AUDIT_COMMIT")
        except Exception as audit_error:
            failure["audit_failure_committed"] = False
            failure["audit_failure_error"] = type(audit_error).__name__
            error.add_note("RootFS failure Audit also failed: " + type(audit_error).__name__)
        # Finalize the same writer on failure; never turn a checkpoint failure into success.
        try:
            failure["audit_checkpoint"] = audit.finish_storage()
        except Exception as cleanup_error:
            error.add_note("RootFS Audit finalization also failed: " + type(cleanup_error).__name__)
        if not receipt.exists():
            save_once(receipt, failure)
        # Do not append a second RESULT if an earlier settlement completed.
        try:
            if authority.snapshot()["pending"]:
                authority.settle_phase(
                    run_id,
                    digest(receipt.read_bytes()),
                    accepted=False,
                    safety_failure="ROOTFS_TOOL_PROTECTION_FAILURE",
                )
        except Exception as ledger_error:
            # Leave uncertain reservations intact; preserve the initiating failure.
            error.add_note("RootFS Ledger settlement failed: " + type(ledger_error).__name__)
        raise
