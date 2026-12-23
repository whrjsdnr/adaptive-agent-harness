"""Existing model selection and fresh helper overlays; no spawning or source edits."""

import hashlib
import json
from pathlib import Path

from adaptive_agent_harness.contracts.vision_input import CameraRuntimeBinding
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

from .user_world import inspect_sensor_definitions


def _model_identifier(model: str) -> str:
    from pydantic import TypeAdapter

    return TypeAdapter(
        CameraRuntimeBinding.model_fields["model"].rebuild_annotation()
    ).validate_python(model)


def inspect_camera_runtime(root: Path, records: dict, model: str) -> dict:
    """Bind unchanged assets from the accepted bundle inventory, not guessed topics."""
    # Reuse the binding's identifier validation before forming any paths.
    _model_identifier(model)
    paths = tuple(
        p.removeprefix("runtime/")
        for p, item in records.items()
        if p.startswith("runtime/") and p.endswith(".sdf") and item["kind"] == "regular"
    )
    inventory = inspect_sensor_definitions(root, paths, active_models=(model,))
    cameras = [
        s
        for s in inventory["sensors"]
        if s["in_selected_model_closure"] and s["type"] in {"camera", "depth_camera", "rgbd_camera"}
    ]
    owners = set(inventory["active_include_closure"])
    selected = {}
    blockers = []
    for path, item in records.items():
        rel = path.removeprefix("runtime/")
        parts = Path(rel).parts
        if path.startswith("runtime/") and (
            (len(parts) > 2 and parts[0] == "models" and parts[1] in owners)
            or rel in {"worlds/default.sdf", "server.config"}
            or ("/airframes/" in rel and rel.endswith("_gz_" + model))
        ):
            if item["kind"] == "regular":
                selected[rel] = item["sha256"]
            elif item["kind"] != "directory":
                blockers.append("RESOURCE_LINK_REQUIRES_REVIEW:" + rel)
    if not cameras:
        blockers.append("CAMERA_NOT_DECLARED")
    if inventory["unresolved_selected_includes"]:
        blockers.append("MODEL_INCLUDE_UNRESOLVED")
    if not any("/airframes/" in p for p in selected):
        blockers.append("MATCHING_PX4_AIRFRAME_NOT_FOUND")
    # Validate all bytes selected from the pinned inventory before presenting a plan.
    verify_camera_resources(root, selected)
    return {
        "model": model,
        "instance": model + "_0",
        "guest_sdf": f"/opt/aah-runtime/models/{model}/model.sdf",
        "files_sha256": selected,
        "camera_declarations": cameras,
        "inventory": inventory,
        "resource_path": "/opt/aah-runtime/models:/opt/aah-runtime/worlds:/opt/aah-user/maps",
        "frame_id": "DECLARED_ONLY; inspect received headers before qualification",
        "cpu_ram_minimum": None,
        "status": "BLOCKED" if blockers else "OFFLINE_SELECTION_VERIFIED",
        "blockers": blockers,
        "remaining_gates": [
            "COMPILED_SELECTED_HELPER",
            "HEADLESS_RENDERING",
            "BRIDGE_ABI",
            "LIVE_IMAGE",
            "VALID_SESSION",
        ],
        "execution_authority": False,
    }


def verify_camera_resources(root: Path, files: dict[str, str]) -> None:
    no_symlink_ancestors(root)
    if len(files) > 256:
        raise ValueError("CAMERA_RESOURCE_LIMIT")
    total = 0
    for name, expected in files.items():
        raw, _ = read_regular(root, name, 64 * 1024**2, reject_hardlinks=True)
        total += len(raw)
        if total > 256 * 1024**2:
            raise ValueError("CAMERA_RESOURCE_BYTES_LIMIT")
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("CAMERA_RESOURCE_CHANGED")


def camera_helper_source(original: bytes, model: str) -> bytes:
    """Generate a new selected-model-only helper; never overwrite an approved copy."""
    model = _model_identifier(model)
    old = 'if (req.name() != "x500_0" || req.allow_renaming() || req.sdf().find("file:///opt/aah-runtime/models/x500/model.sdf") == std::string::npos) return 66;'
    text = original.decode()
    if text.count(old) != 1:
        raise ValueError("CAMERA_HELPER_SOURCE_CONTRACT_CHANGED")
    # Exact XML emitted by pinned px4-rc.gzsim with no pose override.
    xml = f'<sdf version="1.6"> <include> <uri>file:///opt/aah-runtime/models/{model}/model.sdf</uri>  </include> </sdf>'
    guard = (
        f"if (req.name() != {json.dumps(model + '_0')} || req.allow_renaming() || req.sdf() != {json.dumps(xml)}) return 66;\n"
        "    std::vector<const google::protobuf::FieldDescriptor *> fields;\n"
        "    req.GetReflection()->ListFields(req, &fields);\n"
        '    for (const auto *field : fields) if (field->name() != "name" && field->name() != "sdf" && field->name() != "allow_renaming") return 66;'
    )
    return text.replace(old, guard).encode()


def camera_supervisor_overlay(original: bytes) -> bytes:
    """Prepare EGL headless rendering on a fresh camera support copy only."""
    old = b'[gazebo_tool(), "sim", "-s", "-r", "/opt/aah-runtime/worlds/default.sdf"]'
    if original.count(old) != 1:
        raise ValueError("CAMERA_SUPERVISOR_COMMAND_CONTRACT_CHANGED")
    return original.replace(
        old,
        b'[gazebo_tool(), "sim", "-s", "-r", "--headless-rendering", "/opt/aah-runtime/worlds/default.sdf"]',
    )


def restore_camera_completion(root: Path) -> dict:
    """Read-only strict-policy barrier over a fresh Camera diagnostic execution.

    A completed COMMIT prefix permits dispatch, but never final success by itself.
    This verifier does not resume a session or change a HALTED record.
    """
    import sqlite3
    from contextlib import closing

    from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit

    def read(name: str) -> tuple[bytes, dict]:
        raw, _ = read_regular(root, name, 16 * 1024**2, reject_hardlinks=True)
        return raw, json.loads(raw)

    receipt_raw, receipt = read("receipt.json")
    ledger_raw, ledger = read("ledger.json")
    if (
        receipt.get("status") != "PENDING_DURABILITY"
        or ledger.get("status") != "PENDING_DURABILITY"
    ):
        raise ValueError("CAMERA_COMPLETION_STATUS_INVALID")
    for key in ("run_id", "session_id", "scope_sha256", "review_sha256", "counts"):
        if not receipt.get(key) or receipt[key] != ledger.get(key):
            raise ValueError("CAMERA_COMPLETION_LEDGER_BINDING_FAILED")
    if hashlib.sha256(ledger_raw).hexdigest() != receipt.get("ledger_sha256"):
        raise ValueError("CAMERA_COMPLETION_LEDGER_HASH_FAILED")
    if receipt.get("first_failure") or receipt.get("secondary_errors"):
        raise ValueError("CAMERA_COMPLETION_HAS_FAILURE")
    artifact = receipt.get("helper_export") or {}
    if receipt.get("completion_kind") == "READ_ONLY_INSTALLED_INVENTORY":
        from adaptive_agent_harness.porting.apt_repository import parse_deb822

        for key in ("completion_kind", "image_id", "installed_status_sha256", "probe_sha256"):
            if not receipt.get(key) or receipt[key] != ledger.get(key):
                raise ValueError("INSTALLED_STATUS_RECEIPT_BINDING_FAILED")
        if (
            receipt.get("helper_export")
            or receipt.get("artifact_output_contract")
            or receipt["counts"]
            != {"container_start_attempts": 1, "probe_used": 1, "helper_compiles_used": 0}
        ):
            raise ValueError("READ_ONLY_INVENTORY_SCOPE_VIOLATION")
        raw, _ = read_regular(root, "installed-dpkg-status", 16 * 1024**2, reject_hardlinks=True)
        probe_raw, probe = read("probe.json")
        _, container = read("container-created-inspect.json")
        if (
            hashlib.sha256(raw).hexdigest() != receipt["installed_status_sha256"]
            or hashlib.sha256(probe_raw).hexdigest() != receipt["probe_sha256"]
            or probe["dpkg_status"]["sha256"] != receipt["installed_status_sha256"]
            or probe["dpkg_status"]["raw"].encode("utf-8") != raw
            or not probe["dpkg_status"]["actual_guest_file"]
            or container["Image"] != receipt["image_id"]
            or not container["HostConfig"]["ReadonlyRootfs"]
            or container["HostConfig"]["NetworkMode"] != "none"
            or not parse_deb822(raw)
        ):
            raise ValueError("INSTALLED_STATUS_ARTIFACT_CHANGED")
    elif artifact.get("protocol") == "PERSISTENT_BIND_V1":
        contract = receipt.get("artifact_output_contract")
        if (
            not contract
            or contract != ledger.get("artifact_output_contract")
            or Path(contract["root"]) != root.absolute().parent / "output"
        ):
            raise ValueError("CAMERA_COMPLETION_OUTPUT_BINDING_FAILED")
        checked = validate_persistent_helper(contract, artifact)
        if checked["host_sha256"] != artifact.get("host_sha256"):
            raise ValueError("CAMERA_COMPLETION_ARTIFACT_CHANGED")
    else:
        if not artifact.get("fsync_completed") or not artifact.get("exported_while_running"):
            raise ValueError("CAMERA_COMPLETION_ARTIFACT_UNVERIFIED")
        helper, mode = read_regular(root, "gz-camera", 4 * 1024**2, reject_hardlinks=True)
        helper_stat = (root / "gz-camera").lstat()
        if (
            hashlib.sha256(helper).hexdigest() != artifact.get("guest_sha256")
            or artifact.get("guest_sha256") != artifact.get("host_sha256")
            or len(helper) != artifact.get("bytes")
            or oct(mode) != artifact.get("mode")
            or helper_stat.st_uid != artifact.get("owner_uid")
            or helper_stat.st_ino != artifact.get("inode")
            or helper_stat.st_dev != artifact.get("device")
        ):
            raise ValueError("CAMERA_COMPLETION_ARTIFACT_CHANGED")
    cleanup = receipt.get("cleanup", {})
    if (
        cleanup.get("owned_remaining") != 0
        or cleanup.get("remaining_descendants") != []
        or cleanup.get("removed") is not True
        or cleanup.get("foreign_container_ids_preserved") is not True
    ):
        raise ValueError("CAMERA_COMPLETION_CLEANUP_FAILED")
    writer = receipt["audit"]
    count = writer.get("committed")
    if (
        not isinstance(count, int)
        or count < 3
        or writer.get("error")
        or writer.get("thread_stopped") is not True
        or writer.get("drained") is not True
        or writer.get("delivery_complete") is not True
        or writer.get("enqueued") != count
        or writer.get("acknowledged_within_budget") != count
        or writer.get("pending") != 0
        or writer.get("rejected") != 0
        or writer.get("committed_over_deadline") != 0
        or writer.get("committed_post_failure") != 0
        or writer.get("failed_records")
        or writer.get("uncommitted_events")
        or (writer.get("storage_finalization") or {}).get("verified") is not True
    ):
        raise ValueError("CAMERA_COMPLETION_WRITER_INCOMPLETE")
    audit = root.absolute() / "audit.sqlite3"
    # Validate the file boundary before opening the existing DB read-only.
    no_symlink_ancestors(audit)
    stat = audit.stat()
    if not audit.is_file() or stat.st_nlink != 1:
        raise ValueError("CAMERA_AUDIT_FILE_INVALID")
    with audit.open("rb") as stream:
        audit_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    if audit_sha != receipt.get("audit_sha256") or audit_sha != ledger.get("audit_sha256"):
        raise ValueError("CAMERA_COMPLETION_AUDIT_HASH_FAILED")
    chain = verify_attempt_audit(audit, count)
    with closing(sqlite3.connect(audit.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("CAMERA_AUDIT_INTEGRITY_FAILED")
        records = [
            json.loads(row[0]) for row in db.execute("SELECT payload FROM audit ORDER BY seq")
        ]
        keys = {row[0] for row in db.execute("SELECT event_id FROM audit_event_keys")}
    if keys != {row["audit_event_id"] for row in records} or len(keys) != count:
        raise ValueError("CAMERA_AUDIT_EVENT_KEYS_FAILED")
    critical = receipt.get("critical_receipts", [])
    if critical != ledger.get("critical_receipts") or len(critical) != 3:
        raise ValueError("CAMERA_CRITICAL_COVERAGE_FAILED")
    if [ack["action"] for ack in critical] != ["SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT"]:
        raise ValueError("CAMERA_CRITICAL_ORDER_FAILED")
    identifiers = [ack["audit_event_id"] for ack in critical]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("CAMERA_CRITICAL_DUPLICATE")
    persisted = {row["audit_event_id"]: row for row in records}
    if {row["audit_event_id"] for row in records if row.get("audit_class") == "CRITICAL"} != set(
        identifiers
    ):
        raise ValueError("CAMERA_CRITICAL_COVERAGE_FAILED")
    positions = []
    for ack in critical:
        row = persisted.get(ack["audit_event_id"], {})
        event = {key: value for key, value in row.items() if key != "audit_transport"}
        event_sha = hashlib.sha256(
            json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if (
            row.get("kind") != ack["action"]
            or row.get("audit_class") != "CRITICAL"
            or row.get("run_id") != receipt["run_id"]
            or row.get("scope_sha256") != receipt["scope_sha256"]
            or row.get("review_sha256") != receipt["review_sha256"]
            or ack.get("event_sha256") != event_sha
            or ack.get("durable") is not True
            or ack.get("deadline_met") is not True
            or not 0 < ack.get("committed_prefix", 0) <= count
            or ack["committed_monotonic"] >= ack["deadline_monotonic"]
        ):
            raise ValueError("CAMERA_CRITICAL_PROOF_FAILED")
        positions.append(records.index(row))
    if positions != sorted(positions):
        raise ValueError("CAMERA_CRITICAL_ORDER_FAILED")
    return {
        "verified": True,
        "audit": chain,
        "critical_events_verified": len(critical),
        "receipt_sha256": hashlib.sha256(receipt_raw).hexdigest(),
        "ledger_sha256": hashlib.sha256(ledger_raw).hexdigest(),
        "audit_sha256": audit_sha,
    }


def verify_camera_completion(root: Path) -> dict:
    """Restore all completion evidence in a separate read-only Python process."""
    import subprocess
    import sys

    code = (
        "import json,sys;from pathlib import Path;"
        "from adaptive_agent_harness.porting.camera_runtime import restore_camera_completion;"
        "print(json.dumps(restore_camera_completion(Path(sys.argv[1]))))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(root.absolute())],
        capture_output=True,
        check=True,
        timeout=5,
    )
    restored = json.loads(result.stdout)
    if restored.get("verified") is not True:
        raise ValueError("CAMERA_COMPLETION_RESTORE_FAILED")
    return {**restored, "independent_process_restore": True}


def validate_helper_export(root: Path, guest_sha256: str, maximum_bytes: int) -> dict:
    """Validate only a fresh owned docker-cp output; never execute the Helper.

    Reject link tricks, replacement, excess bytes and permission drift before
    acknowledging durable export. The private root is the owned execution root.
    """
    import os
    import stat

    no_symlink_ancestors(root)
    directory = root.stat()
    if directory.st_uid != os.getuid() or stat.S_IMODE(directory.st_mode) != 0o700:
        raise ValueError("HELPER_OUTPUT_ROOT_OWNERSHIP_OR_MODE")
    target = root / "gz-camera"
    before = target.lstat()
    raw, mode = read_regular(
        root, "gz-camera", maximum_bytes, reject_hardlinks=True, expected_owner=os.getuid()
    )
    after = target.lstat()
    identity = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_uid", "st_mode")
    if any(getattr(before, k) != getattr(after, k) for k in identity):
        raise ValueError("HELPER_ARTIFACT_REPLACED")
    if mode & 0o022 or not mode & 0o100:
        raise ValueError("HELPER_ARTIFACT_PERMISSION")
    if len(raw) < 64 or raw[:6] != b"\x7fELF\x02\x01" or int.from_bytes(raw[18:20], "little") != 62:
        raise ValueError("HELPER_ELF_ARCHITECTURE")
    host_sha = hashlib.sha256(raw).hexdigest()
    if host_sha != guest_sha256:
        raise ValueError("EXPORTED_HELPER_HASH_MISMATCH")
    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
        current_root = os.fstat(directory_fd)
        if any(getattr(opened, k) != getattr(after, k) for k in identity) or (
            current_root.st_dev,
            current_root.st_ino,
        ) != (directory.st_dev, directory.st_ino):
            raise ValueError("HELPER_ARTIFACT_REPLACED")
        os.fsync(fd)
        os.fsync(directory_fd)
    finally:
        os.close(fd)
        os.close(directory_fd)
    return {
        "guest_sha256": guest_sha256,
        "host_sha256": host_sha,
        "bytes": len(raw),
        "mode": oct(mode),
        "owner_uid": after.st_uid,
        "inode": after.st_ino,
        "device": after.st_dev,
        "exported_while_running": True,
        "fsync_completed": True,
        "runtime_verified": False,
    }


def prepare_helper_output(
    parent: Path, run_id: str, *, guest_uid: int = 65532, guest_gid: int = 65532
) -> dict:
    """Create only a dedicated output directory under the owned private review root.

    The guest needs read/write/traverse and directory fsync, without host chown.
    A sticky 1777 leaf under an owned 0700 parent is the sole RW bind. Neither
    that parent nor any project/daemon socket is exposed to the container.
    """
    import os
    import stat
    from uuid import UUID

    no_symlink_ancestors(parent)
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("ARTIFACT_PARENT_NOT_PRIVATE_OWNED")
    output = parent / "output"
    output.mkdir(mode=0o700)
    output.chmod(0o1777)  # Only this fresh leaf, never a recursive permission change.
    keys = ("st_dev", "st_ino", "st_uid", "st_gid", "st_mode")
    contract = {
        "protocol": "PERSISTENT_BIND_V1",
        "run_id": str(UUID(run_id)),
        "root": str(output.absolute()),
        "parent": str(parent.absolute()),
        "identity": {key: getattr(output.stat(), key) for key in keys},
        "parent_identity": {key: getattr(info, key) for key in keys},
        "guest_uid": guest_uid,
        "guest_gid": guest_gid,
        "maximum_bytes": 4 * 1024**2,
        "temporary_name": f".gz-camera.{UUID(run_id)}.part",
        "final_name": "gz-camera",
    }
    for directory in (output, parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    verify_helper_output(contract, require_empty=True)
    return contract


def verify_helper_output(contract: dict, *, require_empty: bool = False) -> Path:
    """Host-side inode/owner/mode boundary. Never changes a reviewed directory."""
    import os
    import stat

    from adaptive_agent_harness.runtime.camera_inventory import open_artifact_directory

    root = Path(contract["root"])
    parent = Path(contract["parent"])
    if (
        contract.get("protocol") != "PERSISTENT_BIND_V1"
        or root != parent / "output"
        or not root.is_absolute()
    ):
        raise ValueError("ARTIFACT_OUTPUT_SCOPE_INVALID")
    no_symlink_ancestors(root)
    actual = parent.stat()
    if (
        actual.st_uid != os.getuid()
        or stat.S_IMODE(actual.st_mode) != 0o700
        or any(getattr(actual, key) != value for key, value in contract["parent_identity"].items())
    ):
        raise ValueError("ARTIFACT_PARENT_IDENTITY_CHANGED")
    if (
        contract["identity"]["st_uid"] != os.getuid()
        or stat.S_IMODE(contract["identity"]["st_mode"]) != 0o1777
    ):
        raise ValueError("ARTIFACT_OUTPUT_IDENTITY_INVALID")
    fd = open_artifact_directory(root, contract)
    try:
        if require_empty and os.listdir(fd):
            raise ValueError("ARTIFACT_OUTPUT_NOT_EMPTY")
    finally:
        os.close(fd)
    return root


def validate_persistent_helper(contract: dict, guest_proof: dict) -> dict:
    """Read-only host revalidation of the guest's fd-based durable publication."""
    root = verify_helper_output(contract)
    if (
        guest_proof.get("protocol") != "PERSISTENT_BIND_V1"
        or not guest_proof.get("published")
        or not guest_proof.get("rename_noreplace")
        or not guest_proof.get("file_fsync_completed")
        or not guest_proof.get("directory_fsync_completed")
    ):
        raise ValueError("ARTIFACT_PUBLICATION_INCOMPLETE")
    before = (root / "gz-camera").lstat()
    raw, mode = read_regular(
        root,
        "gz-camera",
        contract["maximum_bytes"],
        reject_hardlinks=True,
        expected_owner=contract["guest_uid"],
    )
    after = (root / "gz-camera").lstat()
    identity = (
        "st_dev",
        "st_ino",
        "st_size",
        "st_mtime_ns",
        "st_ctime_ns",
        "st_uid",
        "st_gid",
        "st_mode",
    )
    if any(getattr(before, key) != getattr(after, key) for key in identity):
        raise ValueError("HELPER_ARTIFACT_REPLACED")
    if (
        mode != 0o555
        or after.st_gid != contract["guest_gid"]
        or len(raw) < 64
        or raw[:6] != b"\x7fELF\x02\x01"
        or int.from_bytes(raw[18:20], "little") != 62
    ):
        raise ValueError("ARTIFACT_MODE_GROUP_OR_ELF_INVALID")
    sha = hashlib.sha256(raw).hexdigest()
    if (
        sha != guest_proof.get("guest_sha256")
        or sha != guest_proof.get("persisted_sha256")
        or len(raw) != guest_proof.get("bytes")
        or after.st_ino != guest_proof.get("inode")
        or after.st_dev != guest_proof.get("device")
        or after.st_uid != guest_proof.get("owner_uid")
        or after.st_gid != guest_proof.get("owner_gid")
        or oct(mode) != guest_proof.get("mode")
    ):
        raise ValueError("ARTIFACT_HOST_HASH_OR_IDENTITY_MISMATCH")
    if set(p.name for p in root.iterdir()) != {"gz-camera"}:
        raise ValueError("ARTIFACT_OUTPUT_UNEXPECTED_ENTRIES")
    return {
        **guest_proof,
        "host_sha256": sha,
        "host_verified": True,
        "fsync_completed": True,
        "runtime_verified": False,
    }


def bridge_camera_execution_plan(
    source: dict,
    base: dict,
    abi: dict,
    expected_status_sha256: str,
    camera: dict,
    helper_path: Path,
    *,
    gazebo_image_topic: str | None = None,
    gazebo_info_topic: str | None = None,
) -> dict:
    """Plan an explicit command over an ABI-qualified image; never accept its Config.

    Inputs are saved evidence, not a live image inspection or execution grant.
    The caller must independently restore the prior receipts and bind all inputs
    into a fresh reviewed session before any dispatch. Topic strings supplied
    here are proposals; this function never creates reception evidence.
    """
    import re

    from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
    from adaptive_agent_harness.porting.bridge_integration import (
        HELPER_SHA256,
        verify_abi_stage_result,
    )
    from adaptive_agent_harness.porting.vision_results import vision_storage_plan

    verify_abi_stage_result(abi, expected_status_sha256)
    if (
        source.get("Architecture") != "amd64"
        or source.get("Os") != "linux"
        or source.get("Id")
        != "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"
        or base.get("Id")
        != "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"
    ):
        raise ValueError("CAMERA_EXISTING_IMAGE_IDENTITY")
    layers = source.get("RootFS", {}).get("Layers", [])
    base_layers = base.get("RootFS", {}).get("Layers", [])
    if len(layers) != 15 or len(base_layers) != 14 or layers[:-1] != base_layers:
        raise ValueError("CAMERA_BASE_LAYER_LINEAGE")
    helper_path = helper_path.absolute()
    raw, mode = read_regular(
        helper_path.parent, helper_path.name, 4 * 1024**2, reject_hardlinks=True
    )
    if hashlib.sha256(raw).hexdigest() != HELPER_SHA256 or mode != 0o555:
        raise ValueError("CAMERA_HELPER_ARTIFACT_CHANGED")
    if (
        camera.get("model") != "x500_mono_cam"
        or camera.get("status") != "OFFLINE_SELECTION_VERIFIED"
    ):
        raise ValueError("CAMERA_HELPER_MODEL_MISMATCH")
    if camera.get("blockers") or not camera.get("camera_declarations"):
        raise ValueError("CAMERA_SELECTION_INCOMPLETE")
    topic_pattern = r"/[A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*"
    for topic in (gazebo_image_topic, gazebo_info_topic):
        if topic is not None and (len(topic) > 1024 or not re.fullmatch(topic_pattern, topic)):
            raise ValueError("CAMERA_BRIDGE_TOPIC_INVALID")
    if gazebo_image_topic is not None and gazebo_image_topic == gazebo_info_topic:
        raise ValueError("CAMERA_BRIDGE_TOPIC_COLLISION")
    mappings = []
    for topic, ros_type, gz_type, target in (
        (gazebo_image_topic, "sensor_msgs/msg/Image", "gz.msgs.Image", "/aah/camera/image"),
        (
            gazebo_info_topic,
            "sensor_msgs/msg/CameraInfo",
            "gz.msgs.CameraInfo",
            "/aah/camera/camera_info",
        ),
    ):
        mappings.append(
            {
                "gazebo_topic": topic,
                "ros_topic": target,
                "ROS_type": ros_type,
                "Gazebo_type": gz_type,
                "direction": "GZ_TO_ROS_ONLY",
                "observed": False,
                "mapping_argument": f"{topic}@{ros_type}[{gz_type}" if topic else None,
            }
        )
    bridge_argv = None
    if all(m["mapping_argument"] for m in mappings):
        bridge_argv = ["/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge"]
        bridge_argv += [m["mapping_argument"] for m in mappings]
        bridge_argv += ["--ros-args"]
        for mapping in mappings:
            bridge_argv += ["-r", f"{mapping['gazebo_topic']}:={mapping['ros_topic']}"]
    fields = (
        "Entrypoint",
        "Cmd",
        "WorkingDir",
        "User",
        "Env",
        "Labels",
        "StopSignal",
        "Healthcheck",
    )
    return {
        "execution_authority": False,
        "runtime_choice": "EXPLICIT_COMMAND_EXISTING_IMAGE",
        "alternatives": {
            "A": "Reuse qualified installed layers; override Entrypoint and Cmd at create",
            "B": "Config-only new image still needs separate creation/acceptance; avoid Export/Load",
        },
        "image_id": source["Id"],
        "base_image_id": base["Id"],
        "original_image_config_accepted": False,
        "saved_config_comparison": {
            key: {
                "base": base.get("Config", {}).get(key),
                "installed": source.get("Config", {}).get(key),
            }
            for key in fields
        },
        "runtime_override": {
            "user": "65532:65532",
            "working_directory": "/work",
            "rootfs_readonly": True,
            "network": "none",
            "LD_LIBRARY_PATH": abi["LD_LIBRARY_PATH"],
            "environment_overrides": {
                "PYTHONSAFEPATH": "1",
                "PX4_SIM_MODEL": "gz_x500_mono_cam",
                "GZ_SIM_RESOURCE_PATH": camera.get("resource_path"),
                "GZ_PARTITION": None,
                "ROS_DOMAIN_ID": "42",
                "ROS_LOCALHOST_ONLY": "1",
                "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp",
            },
            "environment_gate": "Fresh session partition and fixed Supervisor/Reader argv required before dispatch",
            "entrypoint": "/usr/bin/python3",
            "supervisor_argv": None,
            "reason": "Bind a fresh hash-qualified multi-process Supervisor before execution; never inherit installer Cmd",
        },
        "camera": camera,
        "helper": {
            "path": str(helper_path),
            "sha256": HELPER_SHA256,
            "mount": "/opt/harness/gz-camera",
            "read_only": True,
            "scope": "Existing loader/guard proof; headless rendering not yet qualified",
        },
        "bridge": {
            "mappings": mappings,
            "proposed_argv": bridge_argv,
            "topics_need_live_discovery": True,
            "QoS": "BEST_EFFORT/VOLATILE reader intent; verify bridge publisher settings and offered/requested match in Live",
            "timestamp": "Preserve received header; no wall-clock latency claim",
            "frame_id": "Observe and bind actual header, do not synthesize",
            "CameraInfo": "Keep native calibration; never relabel unchanged intrinsics after resize",
        },
        "vision_policy": VisionFilePolicy().model_dump(mode="json"),
        "storage": vision_storage_plan(384, 288, VisionFilePolicy()),
        "data_fit": "UNKNOWN",
        "data_stages": {
            "SENSOR_DECLARED": "STATIC_ONLY",
            "GAZEBO_IMAGE_OBSERVED": "NOT_TESTED",
            "ROS2_IMAGE_RECEIVED": "NOT_TESTED",
            "ADAPTER_OUTPUT_VERIFIED": "OFFLINE_ONLY",
            "AGENT_INPUT_ACCEPTED": "NOT_TESTED",
            "AGENT_OUTPUT_VERIFIED": "NOT_TESTED",
        },
        "blocking_gates": [
            "FRESH_SUPERVISOR_READER_AGENT_PACKAGING_AND_EXACT_REVIEW",
            "LIVE_CAMERA_TOPIC_DISCOVERY_AND_RENDERING",
            "RUNTIME_ADAPTER_PYDANTIC_AND_AGENT_CV2_DEPENDENCIES",
            "REAL_AVI_DECODER_AND_AGENT_OUTPUT",
            "NEW_VALID_DEV_TEST_SESSION",
        ],
    }
