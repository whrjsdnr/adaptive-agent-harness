"""Prepare one Load-free existing-image ABI probe, never grants or Docker execution."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from scripts.prepare_bridge_config_review import prepare_config
from scripts.prepare_bridge_runtime_review import save, sha, validate_review

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval


def prepare(root, summary, static_assessment):
    summary = summary.absolute()
    checked = json.loads(summary.read_bytes())
    static_assessment = static_assessment.absolute()
    static_checked = json.loads(static_assessment.read_bytes())
    if not (
        static_checked.get("all_payloads_verified")
        and static_checked.get("installed_status_matches_successful_install")
        and static_checked.get("refined_static_closure", {}).get("static_paths_resolved")
    ):
        raise ValueError("DIRECT_ABI_REQUIRES_STATIC_PACKAGE_AND_PATH_PROOF")
    if not checked["verdicts"]["OCI_ROOTFS_CONTENT_VERIFIED"] or not all(
        p["version_arch_match"] for p in checked["package_checks"]
    ):
        raise ValueError("DIRECT_ABI_REQUIRES_VERIFIED_ROOTFS_CONTENT_AND_PACKAGES")
    review = prepare_config(root)
    data = json.loads(review.read_bytes())
    scope = data["scope"]
    scope.update(
        operation="BRIDGE_EXISTING_INSTALL_DIRECT_ABI_PROBE",
        virtual_rootfs_summary=str(summary),
        static_package_assessment=str(static_assessment),
        resource_policy=BridgeDirectABIWatchdogPolicy().model_dump(mode="json"),
        audit_durability_policy=DevTestAuditDurabilityPolicy().model_dump(mode="json"),
        maximum_session_seconds=900,
        maximum_OCI_exports=0,
        maximum_config_repairs=0,
        maximum_image_loads=0,
        maximum_ABI_containers=1,
        ABI_container_seconds=90,
    )
    argv = scope["commands"]["create_abi"]
    argv = [scope["source_image_id"] if v == "{VERIFIED_DERIVED_IMAGE_ID}" else v for v in argv]
    scope["commands"] = {"create_abi": argv, "stages": scope["commands"]["stages"]}
    scope["commands_sha256"] = content_hash(scope["commands"])
    scope["stages"] = [
        "Revalidate exact SHA/grants/source+Base images/ownership/host resources and preserved HALTED evidence",
        "Read virtual RootFS DiffIDs and exact13-package proof; compare actual immutable source image RootFS and Base-prefix",
        "No Export/Load/install/config rewrite; source Entrypoint and Cmd explicitly overridden for readonly UID65532 ABI Probe only",
        "One existing-image ABI Probe, CPU2/RAM3GiB/swap0/PID128/network none,90seconds; original source Config remains unaccepted",
        "Durable termination, owned-only cleanup, WAL/FULL5/15/30, Queue Drain/checkpoint/hash chain/Receipt+Ledger independent restore",
    ]
    scope["scope_exclusions"] += [
        "Namespace/chroot/RootFS payload execution outside Docker",
        "All image creation/load/export/tag changes",
    ]
    scope["config_contract"]["load_acceptance"] = (
        "NOT_APPLICABLE_NO_LOAD; original failed source Config verdict unchanged"
    )
    review.rename(review.with_name("config-recovery-template-NOT-AUTHORIZED.json"))
    ledger = review.parent / "prepared-ledger.json"
    ledger.rename(ledger.with_name("config-recovery-ledger-NOT-AUTHORIZED.json"))
    data["bound_files"].pop(str(ledger), None)
    data["scope_sha256"] = content_hash(scope)
    save(
        ledger,
        {
            "status": "PREPARED",
            "run_id": scope["run_id"],
            "session_id": scope["session_id"],
            "scope_sha256": data["scope_sha256"],
            "scope": "ONE_DIRECT_EXISTING_IMAGE_ABI_NO_LOAD",
        },
    )
    data["bound_files"][str(ledger)] = sha(ledger)
    for f in [
        summary,
        summary.parent / "rootfs-index.json",
        static_assessment,
        Path(__file__).absolute(),
    ]:
        data["bound_files"][str(f)] = sha(f)
    data["approvals"] = [
        IntegrationApproval(
            action=a,
            subject_sha256=data["scope_sha256"],
            approved_by="USER_APPROVAL_REQUIRED",
            expires_at=datetime.fromisoformat(scope["expires_at"]),
        ).model_dump(mode="json")
        for a in ["SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT"]
    ]
    save(review, data)
    validate_review(review, sha(review))
    print(
        json.dumps(
            {
                "review": str(review),
                "sha256": sha(review),
                "status": "REQUESTED_NO_EXECUTION",
                "prepared_at": datetime.now(UTC).isoformat(),
            }
        )
    )
    return review


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("summary", type=Path)
    parser.add_argument("static_assessment", type=Path)
    args = parser.parse_args()
    prepare(args.root, args.summary, args.static_assessment)
