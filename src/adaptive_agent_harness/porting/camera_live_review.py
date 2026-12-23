"""Offline exact Camera DEV_TEST command and review validation; no execution grant."""

import json
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.camera_runtime import verify_camera_resources
from adaptive_agent_harness.porting.vision_standalone_review import (
    IMAGE,
    LOCK_SHA256,
    digest,
    verify_tree,
)


def camera_reader_contract() -> dict:
    """Fixed bounded diagnostics; neither QoS nor the30FPS/CFR contract is relaxed."""
    return {
        "executor": "rclpy SingleThreadedExecutor spin_once",
        "requested_qos": {"reliability": "RELIABLE", "durability": "VOLATILE", "depth": 2},
        "consumer_threads": 1,
        "max_pending_frames_including_active": 2,
        "max_pending_bytes_including_active": 16 * 1024**2,
        "overflow": "FAIL",
        "warmup_received_frames": 31,
        "warmup_wall_seconds": 20,
        "clock_changes": False,
        "runtime_cfr_policy_override": False,
        "callback_pixels_copied_or_processed": False,
    }


def verify_camera_file_binding(review: dict, *, require_payload=True) -> dict | None:
    """Join existing Agent/Harness, exact payload, content and mount contracts."""
    from adaptive_agent_harness.contracts.campaign import HarnessCandidate
    from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
    from adaptive_agent_harness.contracts.vision_input import camera_file_agent
    from adaptive_agent_harness.harness._utils import read_regular
    from adaptive_agent_harness.harness.builder import ContainerHarnessBuilder
    from adaptive_agent_harness.orchestration.user_incubation import verify_agent
    from adaptive_agent_harness.porting.vision_packaging import verify_wheel_runtime_payload

    scope = review["scope"]
    profile = camera_file_agent(scope)
    if profile is None:
        return None
    candidate = HarnessCandidate(
        specification=review["file_agent_harness"], binding=profile.binding
    )
    registration = AgentRegistration.model_validate_json(
        Path(scope["original_manifest"]).read_bytes()
    )
    verify_agent(registration)
    if (
        registration.analysis.source.content_sha256 != profile.binding.agent_source_sha256
        or registration.analysis.source.file_hashes != profile.binding.source_files
        or scope["agent_argv"] != list(profile.binding.argv)
        or str(candidate.specification.harness_id) != scope["harness_id"]
        or str(registration.analysis.agent_id) != scope["agent_id"]
        or registration.argv != profile.binding.argv
        or registration.input_transport != "FILE_CLI"
        or registration.output_transport != "FILES"
        or registration.input_schema != profile.input_schema
        or registration.output_schema != profile.document_schema
        or registration.entrypoint != profile.binding.argv[2][len("/opt/agent/") :]
        or str(candidate.specification.agent_id) != scope["agent_id"]
        or candidate.specification.image.reference.split("@")[-1] != scope["image_id"]
        or candidate.specification.resource_limits.cpu_cores != 2.0
        or candidate.specification.resource_limits.ram_bytes != 3221225472
        or candidate.specification.security.user_id != profile.guest_uid
        or candidate.specification.security.group_id != profile.guest_gid
        or candidate.specification.security.pids_limit != 128
        or candidate.specification.security.read_only_rootfs_compatible.value is not True
        or scope["mounts"].get(scope["agent_source_root"]) != "/opt/agent"
        or (
            profile.binding.model_files
            and scope["mounts"].get(profile.binding.model_root) != "/opt/agent/models"
        )
        or scope["mounts"].get(scope["agent_runtime_root"]) != "/opt/agent-runtime"
        or profile.guest_uid != scope["agent_payload_owner"][0]
        or profile.guest_gid != scope["agent_payload_owner"][1]
    ):
        raise ValueError("CAMERA_FILE_AGENT_SOURCE_OR_MOUNT_BINDING")
    package = Path(scope["harness_package"])
    package_manifest = ContainerHarnessBuilder().verify(package)
    if (
        Path(scope["agent_source_root"]) != package / "agent"
        or package_manifest.harness_id != candidate.specification.harness_id
        or json.loads((package / "harness.yaml").read_bytes()) != review["file_agent_harness"]
    ):
        raise ValueError("CAMERA_FILE_AGENT_FILTERED_PACKAGE_BINDING")
    plan = review["agent_payload_plan"]
    expected = {
        r["path"]: {"sha256": r["sha256"], "bytes": r["bytes"], "mode": r["mode"]}
        for r in plan["members"]
        if r["disposition"] == "KEEP"
    }
    if (
        plan["plan_sha256"] != profile.payload_plan_sha256
        or content_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
        != profile.payload_plan_sha256
        or expected != review["agent_runtime_manifest"]
        or content_hash(expected) != profile.runtime_manifest_sha256
        or profile.distribution_versions
        != {name: ref["artifact"]["version"] for name, ref in plan["sources"].items()}
    ):
        raise ValueError("CAMERA_FILE_AGENT_PAYLOAD_BINDING")
    policy = scope["agent_runtime_policy"]
    source = review["agent_source_preflight"]
    native = review["agent_native_rpath_evidence"]
    if (
        policy.get("protocol") != "EXACT_CAMERA_FILE_AGENT_RUNTIME_V1"
        or source["plan_sha256"] != profile.payload_plan_sha256
        or source.get("source_integrity_verified") is not True
        or policy["content_files"] != source["content_blockers"]
        or policy["native_files"] != source["native"]
        or policy["runtime_manifest_sha256"] != profile.runtime_manifest_sha256
        or policy["host_trust_store_changed"] is not False
        or policy.get("native_rpath_evidence_sha256") != content_hash(native)
        or {(r["package"], r["path"], r["sha256"]) for r in native}
        != {(r["package"], r["path"], r["sha256"]) for r in source["native"]}
    ):
        raise ValueError("CAMERA_FILE_AGENT_EXACT_RUNTIME_POLICY_REQUIRED")
    absent = policy.get("absolute_absent_search_paths", [])
    camera_runtime_rpaths(native, expected, absolute_absent_paths=absent)
    # All Source/model bytes and original archives stay read-only. No Source patch.
    model_root = Path(profile.binding.model_root) if profile.binding.model_root else None
    model_manifest = scope["model_mount_files"]
    if model_root is None and model_manifest:
        raise ValueError("CAMERA_FILE_AGENT_MODEL_ROOT_REQUIRED")
    actual_models = set()
    for path in model_root.rglob("*") if model_root else ():
        if path.is_symlink():
            raise ValueError("CAMERA_FILE_AGENT_MODEL_LINK")
        if path.is_file():
            actual_models.add(path.relative_to(model_root).as_posix())
    if actual_models != set(model_manifest) or any(
        model_manifest.get(name, {}).get("sha256") != expected_sha
        for name, expected_sha in profile.binding.model_files.items()
    ):
        raise ValueError("CAMERA_FILE_AGENT_MODEL_MOUNT_SET")
    for name, row in model_manifest.items():
        raw, _ = read_regular(model_root, name, 128 * 1024**2, reject_hardlinks=True)
        if digest(raw) != row["sha256"] or len(raw) != row["bytes"]:
            raise ValueError("CAMERA_FILE_AGENT_MODEL_CHANGED")
    guest = json.loads(Path(scope["support_root"], "camera-live-plan.json").read_bytes())
    if (
        guest.get("file_agent") != profile.model_dump(mode="json")
        or guest["agent_runtime_files"] != expected
        or guest["agent_files"] != profile.binding.source_files
        or guest["agent_model_files"] != model_manifest
        or not guest["native_paths"]
        or not set(guest["native_paths"]) <= {"/opt/agent-runtime/" + r["path"] for r in native}
        or guest.get("native_absent_search_paths", []) != absent
    ):
        raise ValueError("CAMERA_FILE_AGENT_GUEST_PLAN_CHANGED")
    if require_payload:
        import sqlite3

        from adaptive_agent_harness.runtime.vision_standalone import (
            WheelPayloadAuthority,
            WheelPayloadSessionPolicy,
        )
        from adaptive_agent_harness.runtime.wheel_payload import verify_payload_audit

        completion_path = Path(scope["agent_payload_completion"])
        completion = json.loads(completion_path.read_bytes())
        restored = completion.get("independent_restore", {})
        if (
            completion.get("status") != "COMPLETE"
            or completion.get("queue_pending") != 0
            or restored.get("separate_process") is not True
            or restored.get("cleanup", {}).get("returncode") != 0
            or restored.get("cleanup", {}).get("cleanup_verified") is not True
            or restored.get("result", {}).get("verified") is not True
            or restored.get("result", {}).get("read_only") is not True
            or restored.get("result", {}).get("guest_execution") is not False
        ):
            raise ValueError("CAMERA_PAYLOAD_COMPLETION_REQUIRED")
        source_root = completion_path.parent
        receipt_path = Path(completion["tool_result"]["receipt"])
        if receipt_path.parent != source_root:
            raise ValueError("CAMERA_PAYLOAD_RECEIPT_PATH")
        receipt = json.loads(receipt_path.read_bytes())
        if (
            content_hash(receipt) != completion["tool_result"]["receipt_body_sha256"]
            or receipt["result"].get("materialized") is not True
        ):
            raise ValueError("CAMERA_PAYLOAD_RECEIPT_BINDING")
        verify_wheel_runtime_payload(
            Path(scope["agent_runtime_root"]), plan, receipt["result"], observe=lambda *_: None
        )
        verify_payload_audit(
            source_root / "audit.sqlite3",
            receipt["run_id"],
            receipt.get("audit_events", 2),
            resource_aware=True,
        )
        authority = WheelPayloadAuthority.__new__(WheelPayloadAuthority)
        authority.path = source_root / "authority.sqlite"
        authority.policy = WheelPayloadSessionPolicy.model_validate_json(
            (source_root / "session-policy.json").read_bytes()
        )
        authority.db = sqlite3.connect("file:" + str(authority.path) + "?mode=ro", uri=True)
        try:
            ledger = authority.snapshot()
            if not ledger["completed"] or ledger["halted"] or ledger["pending"]:
                raise ValueError("CAMERA_PAYLOAD_COMPLETED_LEDGER_REQUIRED")
        finally:
            authority.close()
    return {
        "source_sha256": profile.binding.agent_source_sha256,
        "harness_id": scope["harness_id"],
        "payload_files": len(expected),
        "runtime_verified": False,
    }


def camera_runtime_rpaths(
    native: list[dict], manifest: dict, *, absolute_absent_paths=()
) -> list[dict]:
    """Exact ELF paths in one read-only mount; no global $ORIGIN exception."""
    import posixpath

    directories = {posixpath.dirname("/opt/agent-runtime/" + name) for name in manifest}
    resolved = []
    used_absent = set()
    for row in native:
        if row["path"] not in manifest or row["sha256"] != manifest[row["path"]]["sha256"]:
            raise ValueError("CAMERA_NATIVE_RPATH_MEMBER_BINDING")
        for kind in ("rpath", "runpath"):
            for value in row[kind]:
                for part in value.split(":"):
                    part = part.replace("${ORIGIN}", "$ORIGIN")
                    if part.startswith("/") and part in absolute_absent_paths:
                        if posixpath.normpath(part) != part or any(
                            part == root or part.startswith(root + "/")
                            for root in (
                                "/work",
                                "/tmp",
                                "/proc",
                                "/sys",
                                "/dev",
                                "/run",
                                "/var/run",
                            )
                        ):
                            raise ValueError("CAMERA_NATIVE_ABSENT_PATH_UNSAFE")
                        used_absent.add(part)
                        resolved.append(
                            {
                                "path": row["path"],
                                "sha256": row["sha256"],
                                "kind": kind,
                                "literal": part,
                                "target": part,
                                "required_guest_fact": "ABSENT_AND_ON_READONLY_MOUNT_BEFORE_IMPORT",
                            }
                        )
                        continue
                    if (
                        not part.startswith("$ORIGIN")
                        or "$" in part[len("$ORIGIN") :]
                        or (part[len("$ORIGIN") :] and not part[len("$ORIGIN") :].startswith("/"))
                    ):
                        raise ValueError("CAMERA_NATIVE_RPATH_UNREVIEWED_SEARCH")
                    target = posixpath.normpath(
                        posixpath.dirname("/opt/agent-runtime/" + row["path"])
                        + part[len("$ORIGIN") :]
                    )
                    if target != "/opt/agent-runtime" and not target.startswith(
                        "/opt/agent-runtime/"
                    ):
                        raise ValueError("CAMERA_NATIVE_RPATH_OUTSIDE_BOUND_PAYLOAD")
                    resolved.append(
                        {
                            "path": row["path"],
                            "sha256": row["sha256"],
                            "kind": kind,
                            "literal": part,
                            "target": target,
                            "provider_directory_present_in_plan": target in directories,
                        }
                    )
    if used_absent != set(absolute_absent_paths):
        raise ValueError("CAMERA_NATIVE_ABSENT_PATH_SET_CHANGED")
    return resolved


def finalize_camera_file_review(path: Path, expected: str) -> tuple[Path, str]:
    """Rebind completed immutable payload evidence; never approve or execute it."""
    from adaptive_agent_harness.porting.vision_standalone_review import save_once

    review = validate_camera_review(path, expected, require_agent_payload=False)
    if review.get("status") != "BLOCKED_NOT_REQUESTED" or "file_agent" not in review["scope"]:
        raise ValueError("CAMERA_DRAFT_FINALIZATION_REQUIRED")
    verify_camera_file_binding(review, require_payload=True)
    completion = Path(review["scope"]["agent_payload_completion"])
    review["bound_files"][str(completion)] = digest(completion.read_bytes())
    review["status"] = "REQUESTED_NOT_AUTHORIZED"
    review["blocking_gates"] = []
    target = path.parent / "execution-approval-request-runtime-ready.json"
    save_once(target, review)
    checksum = digest(target.read_bytes())
    validate_camera_review(target, checksum)
    return target, checksum


def camera_command(scope: dict) -> list[str]:
    from adaptive_agent_harness.contracts.vision_input import camera_guest_ids

    uid, gid = camera_guest_ids(scope)
    argv = [
        "create",
        "--name",
        "aah-camera-" + scope["session_id"],
        "--label",
        "aah.session=" + scope["session_id"],
        "--read-only",
        "--network",
        "none",
        "--user",
        f"{uid}:{gid}",
        "--cpus",
        "2",
        "--cpuset-cpus",
        "0,1",
        "--memory",
        "3221225472",
        "--memory-swap",
        "3221225472",
        "--pids-limit",
        "128",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--ipc",
        "private",
        "--shm-size",
        "67108864",
        "--tmpfs",
        f"/work:rw,noexec,nosuid,nodev,size=67108864,uid={uid},gid={gid},mode=0700",
        "--workdir",
        "/work",
    ]
    tmpfs_bytes = scope.get("px4_tmpfs_bytes", 0)
    if tmpfs_bytes not in (0, 1048576) or type(tmpfs_bytes) is not int:
        raise ValueError("CAMERA_PX4_TMPFS_SCOPE")
    if tmpfs_bytes:
        argv += [
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,nodev,size=1048576,mode=0700,uid={uid},gid={gid}",
        ]
    for name, value in sorted(scope["environment"].items()):
        argv += ["--env", name + "=" + value]
    for source, dest in scope["mounts"].items():
        if "," in source or "," in dest or not Path(source).is_absolute():
            raise ValueError("CAMERA_MOUNT_PATH")
        argv += ["--mount", f"type=bind,src={source},dst={dest},readonly,bind-propagation=rprivate"]
    return argv + [
        "--entrypoint",
        "/usr/bin/python3",
        IMAGE,
        "-B",
        "-u",
        "/opt/harness/camera-live-entry.py",
        "supervisor",
    ]


def validate_camera_review(
    path: Path, expected: str, *, fresh=True, now=None, require_agent_payload=True
) -> dict:
    no_symlink_ancestors(path)
    raw = path.read_bytes()
    if digest(raw) != expected:
        raise ValueError("CAMERA_REVIEW_SHA_CHANGED")
    value = json.loads(raw)
    scope = value["scope"]
    if value.get("status") == "BLOCKED_NOT_REQUESTED" and require_agent_payload:
        raise ValueError("CAMERA_REVIEW_PREREQUISITES_BLOCKED")
    if scope["protocol"] != "CAMERA_VISION_E2E_DEV_TEST_V1":
        raise ValueError("CAMERA_PROTOCOL")
    # Legacy fixture reviews can omit budgets; real long sessions must bind both.
    if "session_seconds" in scope or "camera_attempts" in scope:
        from adaptive_agent_harness.runtime.camera_live_session import camera_session_policy_type

        camera_session_policy_type(scope)
    if scope.get("camera_memory_policy") is not None:
        from adaptive_agent_harness.contracts.buildkit_watchdog import CameraMemoryPolicy

        CameraMemoryPolicy.model_validate(scope["camera_memory_policy"])
    if (now or datetime.now(UTC)) >= datetime.fromisoformat(scope["expires_at"]):
        raise ValueError("CAMERA_REVIEW_EXPIRED")
    if fresh and Path(scope["execution_root"]).exists():
        raise ValueError("CAMERA_SESSION_ALREADY_CLAIMED")
    if scope["image_id"] != IMAGE or scope["static_lock_sha256"] != LOCK_SHA256:
        raise ValueError("CAMERA_REUSE_IDENTITY")
    for name, expected in value["bound_files"].items():
        p = Path(name)
        no_symlink_ancestors(p)
        if (
            p.is_symlink()
            or not p.is_file()
            or p.stat().st_nlink != 1
            or digest(p.read_bytes()) != expected
        ):
            raise ValueError("INTEGRITY_CAMERA_BOUND_FILE:" + name)
    from adaptive_agent_harness.runtime.managed import implementation_hash

    if fresh and scope.get("implementation_sha256") != implementation_hash():
        raise ValueError("CAMERA_IMPLEMENTATION_CHANGED")
    verify_tree(Path(scope["runtime_root"]), value["runtime_manifest"])
    verify_tree(Path(scope["support_root"]), value["support_manifest"])
    verify_camera_file_binding(value, require_payload=require_agent_payload)
    verify_camera_resources(Path(scope["resource_root"]), scope["resource_files"])
    for name, row in value["executables"].items():
        p = Path(name)
        no_symlink_ancestors(p)
        st = p.lstat()
        if (st.st_ino, st.st_dev, st.st_uid, st.st_gid, st.st_mode & 0o777, st.st_nlink) != tuple(
            row["identity"]
        ):
            raise ValueError("INTEGRITY_CAMERA_EXECUTABLE_IDENTITY")
        if digest(p.read_bytes()) != row["sha256"]:
            raise ValueError("INTEGRITY_CAMERA_EXECUTABLE_SHA")
    if value["commands"] != {"camera": camera_command(scope)} or value[
        "environment_sha256"
    ] != content_hash(scope):
        raise ValueError("CAMERA_COMMAND_OR_ENV_CHANGED")
    return value


def px4_tmpfs_contract(
    record: dict, *, uid: int, gid: int, mode: int, size_bytes: int, expected_ids=(65532, 65532)
) -> dict:
    """Validate kernel facts, not a Docker option string or a mocked Live verdict."""
    flags = set(record["flags"])
    if (
        record.get("mount_point") != "/tmp"
        or record.get("target") != "/tmp"
        or record.get("filesystem") != "tmpfs"
        or not {"rw", "noexec", "nosuid", "nodev"} <= flags
        or "ro" in flags
        or len(expected_ids) != 2
        or any(type(i) is not int or i <= 0 for i in expected_ids)
        or (uid, gid, mode, size_bytes) != (*expected_ids, 0o700, 1048576)
    ):
        raise ValueError("CAMERA_PX4_TMPFS_CONTRACT_MISMATCH")
    return {
        "mount": record,
        "uid": uid,
        "gid": gid,
        "mode": mode,
        "size_bytes": size_bytes,
        "purpose": "PX4 fixed lock/socket only; /work noexec and readonly RootFS unchanged",
    }


def verify_tmpfs_options(observed: dict[str, str], scope: dict) -> None:
    """Match Docker's actual tmpfs inventory against the exact reviewed command."""
    argv = camera_command(scope)
    expected = dict(argv[i + 1].split(":", 1) for i, arg in enumerate(argv) if arg == "--tmpfs")
    if observed != expected:
        raise ValueError("INTEGRITY_CAMERA_TMPFS_INVENTORY_CHANGED")
