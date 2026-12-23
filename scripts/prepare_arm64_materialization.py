"""R17 source audit and materialization plan. No actual RootFS or guest execution."""

import argparse
import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path

from scripts.arm64_system_debs import pinned_plan, recheck_metadata
from scripts.prepare_arm64_final_lock import bind_file
from scripts.prepare_arm64_runtime import load_json
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.arm64_materialization import validate_materialization_plan
from adaptive_agent_harness.runtime.arm64_archive_sources import Arm64ArchiveSources
from adaptive_agent_harness.runtime.managed import implementation_hash

PREVIOUS = Path("artifacts/phase17-r16-runtime-trust-20261030/prepared-final-r8")
REVIEW_SHA = "4faeeb05f598e5aa571d77d492425a205d09711edb72fb4eed9c95462515b978"


def prepare(output: Path) -> dict:
    revision = implementation_hash()
    no_symlink_ancestors(output.absolute())
    if output.exists() or not output.absolute().is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_NEW_MATERIALIZATION_OUTPUT")
    previous = load_json(PREVIOUS / "review-final/execution-approval-request.json", REVIEW_SHA)
    if previous["status"] != "BLOCKED_NOT_REQUESTED":
        raise ValueError("ARM64_PREVIOUS_REVIEW_SCOPE")
    inputs = {}
    for path, digest in previous["reviewed_inputs"].items():
        bind_file(Path(path), digest, inputs)
    for path, digest in previous["component_sha256"].items():
        bind_file(PREVIOUS / path, digest, inputs)
    virtual = load_json(PREVIOUS / "joined-rootfs.virtual.json")
    original_sources = load_json(PREVIOUS / "rootfs-assembly-source-map.json")["files"]
    sources, entries, pins, normalized = {}, {}, {}, []
    for name, row in virtual["entries"].items():
        entries[name] = {key: row[key] for key in ("kind", "mode", "uid", "gid")}
        if row["kind"] == "symlink":
            entries[name]["target"] = row["target"]
        elif row["kind"] == "regular":
            entries[name].update({"sha256": row["sha256"], "size": row["size"]})
            source = dict(original_sources[name])
            if row.get("hardlink_source"):
                target = row["hardlink_source"]
                linked = original_sources.get(target)
                if (
                    not linked
                    or linked["sha256"] != source["sha256"]
                    or linked["bytes"] != source["bytes"]
                ):
                    raise ValueError("ARM64_HARDLINK_SOURCE_UNBOUND")
                source.update(
                    {
                        "archive": linked["archive"],
                        "member": linked["member"],
                        "kind": linked["kind"],
                    }
                )
                normalized.append(
                    {
                        "path": name,
                        "source": target,
                        "policy": "Independent hash-verified regular copy; no shared writable inode",
                    }
                )
            sources[name] = source
            archive = source["archive"]
            if archive not in pins:
                # Archives were already bound once above; reuse their digest, not one read per member.
                digest = inputs.get(archive) or inputs.get(str(Path(archive).absolute()))
                if digest is None:
                    raise ValueError("ARM64_ARCHIVE_NOT_IN_PINNED_INPUTS:" + archive)
                pins[archive] = {"sha256": digest, "kind": source["kind"]}
    plan = {
        "protocol": "ARM64_PROJECT_ROOTFS_PLACEMENT_V1",
        "implementation_sha256": revision,
        "entries": entries,
        "sources": sources,
        "archive_pins": pins,
        "destination": str((output / "execution/rootfs").absolute()),
        "maximum_file_bytes": max(row["bytes"] for row in sources.values()),
        "maximum_total_bytes": sum(row["bytes"] for row in sources.values()),
        "staging_disk_limit_bytes": 2 * 1024**3,
        "host_uid": os.getuid(),
        "host_gid": os.getgid(),
        "logical_ownership": "Guest UID/GID retained as metadata; no host chown. Actual guest ownership requires image attestation",
        "normalized_hardlinks": normalized,
        "whiteouts": "Already applied by pinned OCI virtual layer engine; never create whiteout files",
        "maintainer_scripts": False,
        "downloads": False,
        "guest_execution": False,
    }
    validate_materialization_plan(plan)
    # Audit every selected source stream without placing files or granting content exceptions.
    selected = defaultdict(lambda: defaultdict(list))
    for name, row in sources.items():
        selected[row["archive"]][row["member"]].append(name)
    verified = 0
    reader = Arm64ArchiveSources(pins, check=lambda: None)
    for archive, members in selected.items():
        seen = set()
        for member, body in reader(archive, set(members)):
            count, digest = 0, hashlib.sha256()
            while chunk := body.read(1024**2):
                count += len(chunk)
                if count > plan["maximum_file_bytes"]:
                    raise ValueError("ARM64_SOURCE_AUDIT_LIMIT")
                digest.update(chunk)
            for name in members[member]:
                if count != sources[name]["bytes"] or digest.hexdigest() != sources[name]["sha256"]:
                    raise ValueError("ARM64_SOURCE_AUDIT_SHA:" + name)
                verified += 1
            seen.add(member)
        if seen != set(members):
            raise ValueError("ARM64_SOURCE_AUDIT_MEMBERS")
    output.mkdir(mode=0o700, parents=True)
    save(output, "materialization-plan.json", plan)
    save(
        output,
        "source-stream-audit.json",
        {
            "verified_regular_paths": verified,
            "archives": len(pins),
            "bytes": plan["maximum_total_bytes"],
            "normalized_hardlinks": normalized,
            "rootfs_materialized": False,
            "maintainer_scripts_executed": False,
        },
    )
    metadata = recheck_metadata(pinned_plan())
    save(output, "signed-metadata-recheck.json", metadata)
    subject = {
        "protocol": "ARM64_ROOTFS_MATERIALIZATION_TRUST_V1",
        "previous_runtime_environment_sha256": previous["environment_sha256"],
        "logical_rootfs_manifest_sha256": content_hash(entries),
        "materialization_plan_sha256": content_hash(plan),
        "base_loader_qemu": load_json(PREVIOUS / "runtime-trust-subject.json"),
        "host_uid": os.getuid(),
        "host_gid": os.getgid(),
        "guest_uid": 65532,
        "guest_gid": 65532,
        "network": "none",
        "purpose": "Project-owned inert RootFS build context, then separately attested QEMU runtime",
        "implementation_sha256": revision,
    }
    env_sha = content_hash(subject)
    for filename in (
        "pydantic-content-review.pending.json",
        "freshness-acceptance-review.pending.json",
        "runtime-rpath-review.pending.json",
    ):
        item = load_json(PREVIOUS / filename)
        item.update(
            {
                "environment_sha256": env_sha,
                "environment": subject,
                "approval": None,
                "materialization_plan_sha256": content_hash(plan),
                "actual_rootfs_verified": False,
            }
        )
        save(output, filename, item)
    save(output, "runtime-trust-subject.json", subject)
    mount = load_json(PREVIOUS / "mount-contract.pending.json")
    staging = (output / "execution").absolute()
    mount.update(
        {
            "rootfs_source": str(staging / "rootfs"),
            "payload_source": str(staging / "rootfs/opt/vision-runtime"),
            "qemu_source": str(staging / "support/qemu-aarch64-static"),
            "support_source": str(staging / "support"),
            "sources_exist": False,
            "actual_source_inodes": None,
            "actual_mount_verified": False,
            "environment_sha256": env_sha,
            "placement_nosuid_verified": False,
            "guest_owner_attested": False,
        }
    )
    save(output, "mount-contract.pending.json", mount)
    lock = load_json(PREVIOUS / "arm64-final-lock.pending.json")
    lock.update(
        {
            "previous_lock_sha256": sha(PREVIOUS / "arm64-final-lock.pending.json"),
            "subject": subject,
            "environment_sha256": env_sha,
            "materialization_plan_sha256": content_hash(plan),
            "mount_plan_sha256": sha(output / "mount-contract.pending.json"),
            "content_review_sha256": sha(output / "pydantic-content-review.pending.json"),
            "freshness_review_sha256": sha(output / "freshness-acceptance-review.pending.json"),
            "rpath_review_sha256": sha(output / "runtime-rpath-review.pending.json"),
        }
    )
    lock["blockers"] += [
        "BASE_PRIVILEGED_BITS_REQUIRE_NOSUID_ISOLATED_IMAGE_ASSEMBLY",
        "PLACEMENT_CONTENT_CONTROLLER_DISPATCH_NOT_BOUND",
    ]
    save(output, "arm64-final-lock.pending.json", lock)
    loader = load_json(PREVIOUS / "probe-acceptance-plan.json")
    loader["previous_environment_sha256"] = loader["environment_sha256"]
    loader["environment_sha256"] = env_sha
    for edge in loader["required_native_search_edges_not_directly_resolved"]:
        consumer = virtual["entries"][edge["consumer"]]
        edge["consumer_sha256"] = consumer["sha256"]
        edge["consumer_elf"] = consumer["elf"]
        edge["providers"] = [
            {
                "path": path,
                "sha256": virtual["entries"][path]["sha256"],
                "elf": virtual["entries"][path]["elf"],
                "uid": virtual["entries"][path]["uid"],
                "gid": virtual["entries"][path]["gid"],
                "mode": virtual["entries"][path]["mode"],
            }
            for path in edge["catalog_candidates"]
        ]
        edge["glibc_glibcxx_runtime_symbol_resolution"] = "UNKNOWN_NOT_EXECUTED"
    save(output, "loader-42-review.json", loader)
    privileged = {name: row for name, row in entries.items() if row["mode"] & 0o6000}
    save(
        output,
        "privileged-mode-review.json",
        {
            "entries": privileged,
            "count": len(privileged),
            "host_placement": "BLOCKED_BEFORE_CREATION",
            "required": "Exact approved isolated nosuid image assembly and guest owner attestation",
            "approval": None,
            "environment_sha256": env_sha,
        },
    )
    review = {
        "status": "BLOCKED_NOT_REQUESTED",
        "session_id": None,
        "expires_at": None,
        "commands": [],
        "implementation_sha256": revision,
        "preparer_sha256": sha(Path(__file__)),
        "environment_sha256": env_sha,
        "logical_rootfs_manifest_sha256": content_hash(entries),
        "materialization_plan_file_sha256": sha(output / "materialization-plan.json"),
        "materialization_tool_subject_sha256": content_hash(plan),
        "component_sha256": {
            name: sha(output / name)
            for name in (
                "runtime-trust-subject.json",
                "pydantic-content-review.pending.json",
                "freshness-acceptance-review.pending.json",
                "runtime-rpath-review.pending.json",
                "loader-42-review.json",
                "source-stream-audit.json",
                "privileged-mode-review.json",
                "signed-metadata-recheck.json",
                "mount-contract.pending.json",
                "arm64-final-lock.pending.json",
            )
        },
        "proposed_budget": {
            "rootfs": 3,
            "probe": 10,
            "agent": 5,
            "seconds": 28800,
            "cpu": 2,
            "ram_bytes": 3 * 1024**3,
            "pids": 128,
            "network": "none",
            "concurrency": 1,
        },
        "blockers": [
            "EXACT_CONTENT_FRESHNESS_RUNTIME_RPATH_APPROVALS_ABSENT",
            "ACTUAL_ROOTFS_SUPPORT_MOUNT_IMAGE_NOT_ATTESTED",
            "PLACEMENT_CONTROLLER_AUDIT_AND_RUNTIME_DISPATCH_BINDING_REQUIRED",
            "BASE_PRIVILEGED_BITS_REQUIRE_NOSUID_ISOLATED_IMAGE_ASSEMBLY",
        ],
        "execution_authorized": False,
    }
    save(output, "execution-approval-request.json", review)
    for path, digest in inputs.items():
        if sha(Path(path)) != digest:
            raise ValueError("ARM64_SOURCE_CHANGED_AFTER_AUDIT")
    if implementation_hash() != revision:
        raise ValueError("ARM64_IMPLEMENTATION_CHANGED_DURING_PREPARATION")
    save(
        output,
        "preservation.json",
        {"inputs": inputs, "preserved": True, "actual_rootfs_QEMU_Docker_Agent_sessions": 0},
    )
    return {
        "verified_files": verified,
        "archives": len(pins),
        "hardlink_normalizations": len(normalized),
        "review_sha256": sha(output / "execution-approval-request.json"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(json.dumps(prepare(parser.parse_args().output)))
