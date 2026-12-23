"""Prepare one read-only inventory review from saved image evidence; never call Docker."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as N
from uuid import uuid4

from scripts.prepare_camera_closure_probe import IMAGE, save, sha, validate_review

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.support_access import (
    inspect_support_access,
    prepare_support_copy,
    verify_scope_support_access,
)
from adaptive_agent_harness.runtime.managed import implementation_hash


def prepare(root: Path, template: Path, saved_preflight: Path, ancestor: Path) -> Path:
    project = Path(__file__).resolve().parents[1]
    root = root.absolute()
    if not root.is_relative_to(project / "artifacts") or ".." in root.parts:
        raise ValueError("BRIDGE_INVENTORY_ARTIFACT_ROOT_REQUIRED")
    no_symlink_ancestors(root)
    original = json.loads(template.read_bytes())["scope"]
    image = json.loads(saved_preflight.read_bytes())["image"]
    if image["Id"] != IMAGE or image["Architecture"] != "amd64" or original["image_id"] != IMAGE:
        raise ValueError("BRIDGE_SAVED_IMAGE_MISMATCH")
    root.mkdir(mode=0o700)
    run, session = str(uuid4()), str(uuid4())
    name = "aah-bridge-inventory-" + run
    support = root / "support"
    raw = (project / "src/adaptive_agent_harness/runtime/camera_inventory.py").read_bytes()
    prepare_support_copy(support, {"camera_inventory.py": raw})
    hashes = {"camera_inventory.py": sha(support / "camera_inventory.py")}
    access = inspect_support_access(
        support,
        hashes,
        uid=65532,
        gid=65532,
        mount_target="/opt/harness",
        readonly=True,
        read_only_rootfs=True,
        guest_ancestors={"/": True, "/opt": True},
    )
    access["ancestor_receipt_sha256"] = sha(ancestor)
    verify_scope_support_access(
        N(
            support_root=str(support),
            support_sha256=hashes,
            support_access_sha256=content_hash(access),
            support_ancestor_receipt_path=str(ancestor),
            support_ancestor_receipt_sha256=sha(ancestor),
            profile=N(local_runtime=N(image_id=IMAGE)),
            specification=N(
                security=N(user_id=65532, group_id=65532, read_only_rootfs_compatible=N(value=True))
            ),
        )
    )
    save(root / "support-access.json", access)
    create = []
    old = original["commands"]["create"]
    i = 0
    while i < len(old):
        arg = old[i]
        if arg == "--mount":
            mount = old[i + 1]
            if "dst=/artifacts" not in mount:
                if "dst=/opt/harness" not in mount:
                    raise ValueError("BRIDGE_TEMPLATE_MOUNT_NOT_ALLOWED")
                create.extend([arg, f"type=bind,src={support},dst=/opt/harness,readonly"])
            i += 2
        elif arg == "--name":
            create.extend([arg, name])
            i += 2
        elif arg == "--label":
            create.extend([arg, "org.adaptive-harness.camera-closure=" + run])
            i += 2
        elif arg in {"--compile-helper", "--persist-artifact"}:
            i += 1
        else:
            create.append(arg)
            i += 1
    create.append("--installed-status")
    if create[-2:] != ["/opt/harness/camera_inventory.py", "--installed-status"]:
        raise ValueError("BRIDGE_INVENTORY_COMMAND_MISMATCH")
    commands = {"create": create}
    for key, args in {
        "start": ["start", name],
        "inspect": ["inspect", name],
        "logs": ["logs", name],
        "stop": ["stop", "--time", "5", name],
        "kill_if_still_owned_and_running": ["kill", name],
        "remove_after_confirmed_stop": ["rm", name],
    }.items():
        commands[key] = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args]
    scope = {
        "operation": "BRIDGE_INSTALLED_STATUS_AND_ABI_READ_ONLY",
        "mode": "DEV_TEST",
        "run_id": run,
        "session_id": session,
        "project_root": str(project),
        "execution_root": str(root / "execution"),
        "expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
        "implementation_sha256": implementation_hash(),
        "image_id": IMAGE,
        "image_config_and_rootfs_sha256": content_hash(
            {"config": image["Config"], "rootfs": image["RootFS"]}
        ),
        "commands": commands,
        "commands_sha256": content_hash(commands),
        "resource_policy": original["resource_policy"],
        "max_containers": 1,
        "max_probe": 1,
        "max_helper_compiles": 0,
        "automatic_retries": 0,
        "container_seconds": 150,
        "overall_seconds": 215,
        "audit_deadline_seconds": 5,
        "audit_completion_contract": "STRICT_COMMIT_V1",
        "artifact_export_protocol": "READ_ONLY_INVENTORY_V1",
        "artifact_output_contract": None,
        "maximum_guest_status_bytes": 16 * 1024**2,
        "maximum_guest_log_bytes": 32 * 1024**2,
        "scope_exclusions": [
            "helper compile",
            "image build/export",
            "network or metadata/DEB downloads",
            "APT/install/upgrade/remove",
            "Gazebo/PX4/DDS/ROS nodes/Agents",
            "host RW bind mounts",
        ],
        "image_evidence": "Saved immutable image identity only; verify actual daemon image before and after probe",
        "completion": "Reuse ownership cleanup, Balanced Watchdog, Critical COMMIT barrier, Queue Drain/checkpoint and independent Receipt/Ledger restore; any failure HALTS",
    }
    subject = content_hash(scope)
    save(
        root / "prepared-ledger.json",
        {
            "status": "PREPARED",
            "scope_sha256": subject,
            "run_id": run,
            "session_id": session,
            "probe_used": 0,
            "helper_compiles_used": 0,
            "prior_ledger_reused": False,
        },
    )
    bound = {str(support / "camera_inventory.py"): hashes["camera_inventory.py"]}
    for path in (
        Path(__file__),
        project / "scripts/run_camera_closure_probe.py",
        project / "scripts/prepare_camera_closure_probe.py",
        project / "AGENTS.md",
        template,
        saved_preflight,
        ancestor,
        root / "support-access.json",
        root / "prepared-ledger.json",
    ):
        bound[str(path.absolute())] = sha(path)
    review = root / "execution-approval-request.json"
    save(
        review,
        {
            "status": "REQUESTED_NOT_AUTHORIZED",
            "scope": scope,
            "scope_sha256": subject,
            "bound_files": bound,
            "approvals": [
                IntegrationApproval(
                    action=action,
                    subject_sha256=subject,
                    approved_by="USER_APPROVAL_REQUIRED",
                    expires_at=datetime.fromisoformat(scope["expires_at"]),
                ).model_dump(mode="json")
                for action in ("SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT")
            ],
        },
    )
    validate_review(review, sha(review))
    return review


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--saved-preflight", type=Path, required=True)
    parser.add_argument("--ancestor-receipt", type=Path, required=True)
    args = parser.parse_args()
    review = prepare(args.output, args.template, args.saved_preflight, args.ancestor_receipt)
    print(json.dumps({"review": str(review), "sha256": sha(review), "Docker_calls": 0}))
