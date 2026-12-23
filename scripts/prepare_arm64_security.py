"""R18 offline source-header/security projection and blocked runtime review only."""

import argparse
import json
import os
from pathlib import Path

from scripts.arm64_system_debs import pinned_plan, recheck_metadata
from scripts.prepare_arm64_final_lock import bind_file
from scripts.prepare_arm64_runtime import load_json
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_materialization import (
    derive_unprivileged_plan,
    guest_layer_subject,
)
from adaptive_agent_harness.porting.arm64_runtime_trust import exact_docstring_matches
from adaptive_agent_harness.runtime.arm64_archive_sources import Arm64ArchiveSources
from adaptive_agent_harness.runtime.managed import implementation_hash

PREVIOUS = Path("artifacts/phase17-r17-rootfs-20261030/prepared-final-r3")
REVIEW_SHA = "6e73c944c0b4f156923b43c4a2db2ac6d38620c220d79d9629ce51b215141767"


def prepare(output: Path) -> dict:
    output = output.absolute()
    no_symlink_ancestors(output)
    if output.exists() or not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_NEW_SECURITY_OUTPUT_REQUIRED")
    revision = implementation_hash()
    previous = load_json(PREVIOUS / "execution-approval-request.json", REVIEW_SHA)
    if previous["status"] != "BLOCKED_NOT_REQUESTED":
        raise ValueError("ARM64_PRIOR_REVIEW_NOT_ACTIVATION")
    inputs = {}
    for path, digest in load_json(PREVIOUS / "preservation.json")["inputs"].items():
        bind_file(Path(path), digest, inputs)
    for name, digest in load_json(PREVIOUS / "final-evidence-index.json")["sha256"].items():
        bind_file(PREVIOUS / name, digest, inputs)
    # Anchor inherited policy/lock components to the user's exact R17 review,
    # independently of the later convenience evidence index.
    for name, digest in previous["component_sha256"].items():
        bind_file(PREVIOUS / name, digest, inputs)
    original = load_json(
        PREVIOUS / "materialization-plan.json", previous["materialization_plan_file_sha256"]
    )
    plan = derive_unprivileged_plan(
        original,
        destination=output / "execution/rootfs",
        host_uid=os.getuid(),
        host_gid=os.getgid(),
        implementation_sha256=revision,
    )
    changes = plan["security_projection"]["changes"]
    if len(changes) != 12:
        raise ValueError("ARM64_EXACT_TWELVE_PERMISSION_SCOPE")
    archive = original["sources"]["usr/bin/chage"]["archive"]
    reader = Arm64ArchiveSources(original["archive_pins"], check=lambda: None)
    headers = reader.inspect_oci_security_headers(archive, {c["path"] for c in changes})
    native = load_json(
        Path(
            "artifacts/phase17-r16-runtime-trust-20261030/prepared-final-r8/native-supplier-join.json"
        )
    )
    required = set(native["required_reachable_native_paths"])
    audit = []
    for change in changes:
        name, before = change["path"], change["before"]
        row = headers["entries"][name]
        if (
            any(row[k] != before[k] for k in ("mode", "uid", "gid", "kind"))
            or row["device"]
            or row["target"] is not None
            or row["capability_metadata"]
            or (
                before["kind"] == "regular"
                and (row["sha256"] != before["sha256"] or row["bytes"] != before["size"])
            )
        ):
            raise ValueError("ARM64_PERMISSION_SOURCE_HEADER_MISMATCH:" + name)
        audit.append(
            {
                **change,
                "mode_octal": oct(before["mode"]),
                "after_mode_octal": oct(change["after_mode"]),
                "source_header": row,
                "setuid": bool(before["mode"] & 0o4000),
                "setgid": bool(before["mode"] & 0o2000),
                "in_required_native_reachability": name in required,
                "execution_need": "NOT_IN_APPROVED_ARGV_OR_NATIVE_ROOTS; indirect use UNKNOWN",
                "runtime_effect": "UNKNOWN_NOT_EXECUTED",
            }
        )
    if any(row["in_required_native_reachability"] for row in audit):
        raise ValueError("ARM64_PRIVILEGED_REQUIRED_RUNTIME_PATH")
    mount = load_json(PREVIOUS / "mount-contract.pending.json")
    mount.update(
        {
            "rootfs_source": str(output / "execution/rootfs"),
            "payload_source": str(output / "execution/rootfs/opt/vision-runtime"),
            "qemu_source": str(output / "execution/support/qemu-aarch64-static"),
            "support_source": str(output / "execution/support"),
            "placement_nosuid_verified": False,
            "actual_mount_verified": False,
            "guest_owner_attested": False,
            "source_guest_manifest_sha256": content_hash(plan["guest_entries"]),
            "source_staging_manifest_sha256": content_hash(plan["entries"]),
            "special_permission_policy": "Exact 12 mode changes only; source immutable; no host chown",
            "assembly_policy": "Use exact guest-layer metadata, preserve numeric IDs; no blanket chown",
        }
    )
    mount.pop("environment_sha256", None)
    subject = {
        "protocol": "ARM64_ROOTFS_SECURITY_CLOSURE_V1",
        "previous_environment_sha256": previous["environment_sha256"],
        "materialization_plan_sha256": content_hash(plan),
        "source_manifest_sha256": plan["security_projection"]["source_manifest_sha256"],
        "guest_manifest_sha256": content_hash(plan["guest_entries"]),
        "staging_manifest_sha256": content_hash(plan["entries"]),
        "security_projection_sha256": content_hash(plan["security_projection"]),
        "mount_contract_sha256": content_hash(mount),
        "base_loader_qemu": load_json(PREVIOUS / "runtime-trust-subject.json")["base_loader_qemu"],
        "host_uid": os.getuid(),
        "host_gid": os.getgid(),
        "guest_uid": 65532,
        "guest_gid": 65532,
        "network": "none",
        "implementation_sha256": revision,
        "runtime_image_id": None,
        "guest_ownership_attested": False,
        "purpose": "CPU-only original MOG2 via explicit QEMU; no Tk or real device claim",
    }
    environment = content_hash(subject)
    pending = load_json(PREVIOUS / "pydantic-content-review.pending.json")
    row = plan["sources"]["opt/vision-runtime/" + pending["review"]["member"]]
    docstrings = []
    for member, body in reader(row["archive"], {row["member"]}):
        raw = body.read(2 * 1024**2 + 1)
        import hashlib

        if (
            member != row["member"]
            or len(raw) != row["bytes"]
            or hashlib.sha256(raw).hexdigest() != row["sha256"]
        ):
            raise ValueError("ARM64_PYDANTIC_SOURCE_BYTES")
        docstrings = exact_docstring_matches(raw, pending["review"]["matches"])
    if len(docstrings) != 11:
        raise ValueError("ARM64_PYDANTIC_EXACT_ELEVEN")
    output.mkdir(mode=0o700, parents=True)
    save(output, "materialization-plan.json", plan)
    save(output, "runtime-trust-subject.json", subject)
    save(
        output,
        "privileged-permission-analysis.json",
        {
            "entries": audit,
            "count": len(audit),
            "source_archive": archive,
            "source_archive_sha256": headers["archive_sha256"],
            "device_nodes_in_scanned_base_layer": headers["device_nodes_in_scanned_layer"],
            "scope": "Selected 12 headers; no claim about unscanned layer xattrs",
            "file_capabilities_copied": False,
            "rootfs_created": False,
        },
    )
    mount["environment_sha256"] = environment
    save(output, "mount-contract.pending.json", mount)
    for name in (
        "pydantic-content-review.pending.json",
        "runtime-rpath-review.pending.json",
        "freshness-acceptance-review.pending.json",
    ):
        item = load_json(PREVIOUS / name)
        item.update(
            {
                "environment_sha256": environment,
                "environment": subject,
                "approval": None,
                "materialization_plan_sha256": content_hash(plan),
                "rootfs_fingerprint": content_hash(plan["guest_entries"]),
                "mount_contract": mount,
                "actual_rootfs_verified": False,
            }
        )
        if name.startswith("pydantic"):
            item["exact_docstring_token_evidence"] = docstrings
        save(output, name, item)
    save(output, "signed-metadata-recheck.json", recheck_metadata(pinned_plan()))
    loader = load_json(PREVIOUS / "loader-42-review.json")
    loader.update(
        {
            "environment_sha256": environment,
            "guest_manifest_sha256": content_hash(plan["guest_entries"]),
        }
    )
    save(output, "loader-42-review.json", loader)
    lock = load_json(PREVIOUS / "arm64-final-lock.pending.json")
    lock.update(
        {
            "previous_lock_sha256": sha(PREVIOUS / "arm64-final-lock.pending.json"),
            "subject": subject,
            "environment_sha256": environment,
            "materialization_plan_sha256": content_hash(plan),
            "mount_plan_sha256": sha(output / "mount-contract.pending.json"),
            "content_review_sha256": sha(output / "pydantic-content-review.pending.json"),
            "freshness_review_sha256": sha(output / "freshness-acceptance-review.pending.json"),
            "rpath_review_sha256": sha(output / "runtime-rpath-review.pending.json"),
        }
    )
    lock["blockers"] = [
        "EXACT_ARM64_CONTENT_AND_RUNTIME_RPATH_APPROVALS_REQUIRED",
        "SIGNED_SNAPSHOT_DEV_TEST_ACCEPTANCE_REQUIRED",
        "ROOTFS_LAYER_IMAGE_SUPPORT_NOT_STAGED",
        "IMAGE_ID_AND_ACTUAL_KERNEL_MOUNTS_NOT_ATTESTED",
        "EXACT_SESSION_CONTROLLER_DISPATCH_SCOPE_NOT_BOUND",
    ]
    save(output, "arm64-final-lock.pending.json", lock)
    qemu = {
        "scope": "PREPARATION_NOT_EXECUTION_COMMAND",
        "qemu_sha256": subject["base_loader_qemu"]["qemu_sha256"],
        "python_sha256": plan["guest_entries"]["usr/local/bin/python3.12"]["sha256"],
        "runtime_image_id": None,
        "rootfs": "/",
        "guest_uid": 65532,
        "guest_gid": 65532,
        "entrypoint": [
            "/opt/aah/emulator/qemu-aarch64-static",
            "-L",
            "/",
            "/usr/local/bin/python3.12",
        ],
        "agent_arguments": subject["base_loader_qemu"]["agent_child_argv"][4:],
        "controller": "scripts.run_vision_integrated_review",
        "child": "MeasuredChild.from_agent_plan",
        "stop": "Existing Scheduler SIGTERM + wait4 + cleanup",
        "mount_probes": [
            "Docker inspect via verify_created_runtime",
            "Guest kernel mountinfo via mounts",
        ],
        "global_binfmt_changes": False,
        "runtime_verified": False,
    }
    qemu["candidate_guest_argv_sha256"] = content_hash(qemu["entrypoint"] + qemu["agent_arguments"])
    qemu["execution_script_sha256"] = {
        str(path): sha(path)
        for path in (
            Path("scripts/run_vision_integrated_review.py"),
            Path("scripts/vision_standalone_guest.py"),
            Path("scripts/vision_dependency_guest.py"),
        )
    }
    save(output, "qemu-execution-contract.pending.json", qemu)
    review = {
        "status": "BLOCKED_NOT_REQUESTED",
        "session_id": None,
        "expires_at": None,
        "commands": [],
        "implementation_sha256": revision,
        "preparer_sha256": sha(Path(__file__)),
        "environment_sha256": environment,
        "parent_review_sha256": REVIEW_SHA,
        "materialization_plan_file_sha256": sha(output / "materialization-plan.json"),
        "materialization_tool_subject_sha256": content_hash(plan),
        "guest_layer_tool_subject_sha256": guest_layer_subject(
            plan, output / "execution/rootfs-layer.tar"
        ),
        "rootfs_guest_manifest_sha256": content_hash(plan["guest_entries"]),
        "rootfs_staging_manifest_sha256": content_hash(plan["entries"]),
        "component_sha256": {
            path.name: sha(path) for path in sorted(output.iterdir()) if path.is_file()
        },
        "proposed_budget": previous["proposed_budget"],
        "blockers": lock["blockers"],
        "execution_authorized": False,
        "exact_policy_approvals_present": False,
    }
    save(output, "execution-approval-request.json", review)
    for path, digest in inputs.items():
        if sha(Path(path)) != digest:
            raise ValueError("ARM64_SECURITY_SOURCE_CHANGED")
    if implementation_hash() != revision:
        raise ValueError("ARM64_SECURITY_IMPLEMENTATION_CHANGED")
    save(
        output,
        "preservation.json",
        {"inputs": inputs, "preserved": True, "actual_RootFS_layer_image_QEMU_Agent_sessions": 0},
    )
    return {
        "review_sha256": sha(output / "execution-approval-request.json"),
        "privilege_changes": 12,
        "pydantic_matches": 11,
        "actual_rootfs_created": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare(parser.parse_args().output)))
