"""Offline sealed Vision execution inputs. Never dispatch Docker or grant authority."""

import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

LOCK_SHA256 = "cd874310bfd5d8b34c3afd872238332dc95a7d756739ee393f8ae7205734c538"
IMAGE = "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"


# Exact successful Phase16K loader context; only existing read-only image/payload paths.
SEALED_LIBRARY_PATH = "/opt/ros/jazzy/opt/gz_cmake_vendor/lib:/opt/ros/jazzy/opt/gz_math_vendor/lib:/opt/ros/jazzy/opt/gz_msgs_vendor/lib:/opt/ros/jazzy/opt/gz_tools_vendor/lib:/opt/ros/jazzy/opt/gz_transport_vendor/lib:/opt/ros/jazzy/opt/gz_utils_vendor/lib:/opt/aah-runtime/lib:/opt/ros/jazzy/lib:/opt/px4_ros2/install/px4_msgs/lib:/opt/vision-runtime/opencv_contrib_python.libs:/usr/local/lib/python3.12/dist-packages/pillow.libs"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def write_once(path: Path, raw: bytes, mode: int = 0o444) -> None:
    no_symlink_ancestors(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(mode)


def save_once(path: Path, data: dict) -> None:
    write_once(path, (json.dumps(data, indent=2, allow_nan=False) + "\n").encode())


def stage_member(root: Path, name: str, raw: bytes, expected: str) -> dict:
    part = PurePosixPath(name)
    if (
        not name
        or part.is_absolute()
        or ".." in part.parts
        or str(part) != name
        or "\\" in name
        or part.suffix in {".pth", ".pyc"}
        or len(raw) > 96 * 1024**2
        or digest(raw) != expected
    ):
        raise ValueError("VISION_STAGE_MEMBER_INVALID:" + name)
    target = root / name
    write_once(target, raw)
    info = target.lstat()
    return {
        "sha256": expected,
        "bytes": len(raw),
        "mode": stat.S_IMODE(info.st_mode),
        "uid": info.st_uid,
        "gid": info.st_gid,
        "inode": info.st_ino,
        "device": info.st_dev,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
    }


def seal_tree(root: Path) -> None:
    for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            path.chmod(0o555)
    root.chmod(0o555)
    for path in [root, *[p for p in root.rglob("*") if p.is_dir()]]:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def verify_tree(root: Path, manifest: dict) -> dict:
    no_symlink_ancestors(root)
    actual = set()
    for path in root.rglob("*"):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            if stat.S_IMODE(info.st_mode) != 0o555:
                raise ValueError("VISION_DIRECTORY_PERMISSION")
            continue
        name = path.relative_to(root).as_posix()
        actual.add(name)
        row = manifest.get(name)
        if row is None:
            raise ValueError("VISION_UNREVIEWED_MEMBER")
        raw, mode = read_regular(root, name, 96 * 1024**2, reject_hardlinks=True)
        after = path.lstat()
        if (
            digest(raw) != row["sha256"]
            or len(raw) != row["bytes"]
            or (after.st_ino, after.st_dev, after.st_ctime_ns, after.st_mtime_ns)
            != (info.st_ino, info.st_dev, info.st_ctime_ns, info.st_mtime_ns)
            or info.st_ino != row["inode"]
            or info.st_dev != row["device"]
            or info.st_mtime_ns != row["mtime_ns"]
            or info.st_ctime_ns != row["ctime_ns"]
            or info.st_uid != row["uid"]
            or info.st_gid != row["gid"]
            or mode != 0o444
        ):
            raise ValueError("VISION_STAGED_IDENTITY_CHANGED:" + name)
    if actual != set(manifest) or stat.S_IMODE(root.stat().st_mode) != 0o555:
        raise ValueError("VISION_STAGED_INVENTORY_CHANGED")
    return {"files": len(actual), "bytes": sum(r["bytes"] for r in manifest.values())}


def verify_created_runtime(
    observed: dict, scope: dict, *, ram_bytes=3221225472, entrypoint="/usr/bin/python3"
) -> dict:
    """Validate a real Docker inspect observation, not configured command strings.

    Returning this host-side observation does not prove guest kernel mount flags.
    The existing guest mountinfo probe is an independent required gate.
    """
    h = observed["HostConfig"]
    expected_user = "65532:65532"
    if scope.get("protocol") == "CAMERA_VISION_E2E_DEV_TEST_V1":
        from adaptive_agent_harness.contracts.vision_input import camera_guest_ids

        expected_user = ":".join(str(i) for i in camera_guest_ids(scope))
    if (
        h["NanoCpus"] != 2000000000
        or h["Memory"] != h["MemorySwap"]
        or h["Memory"] != ram_bytes
        or h["PidsLimit"] != 128
    ):
        raise ValueError("RESOURCE_CREATE")
    if (
        h["NetworkMode"] != "none"
        or h["ReadonlyRootfs"] is not True
        or observed["Config"]["User"] != expected_user
    ):
        raise ValueError("RESOURCE_ISOLATION")
    if observed["Image"] != scope["image_id"] or observed["Config"]["Entrypoint"] != [entrypoint]:
        raise ValueError("INTEGRITY_EXECUTION_IMAGE")
    binds = [m for m in observed["Mounts"] if m["Type"] == "bind"]
    if (
        len(binds) != len(scope["mounts"])
        or {m["Source"]: m["Destination"] for m in binds} != scope["mounts"]
        or any(m["RW"] is not False for m in binds)
    ):
        raise ValueError("INTEGRITY_MOUNT")
    if scope.get("qemu_runtime") is not None:
        expected = execution_command(scope, "probe")
        tmpfs = dict(
            expected[i + 1].split(":", 1) for i, a in enumerate(expected) if a == "--tmpfs"
        )
        if h.get("Tmpfs") != tmpfs or h.get("CapDrop") != ["ALL"] or h.get("CapAdd"):
            raise ValueError("ARM64_TMPFS_OR_CAPABILITIES_CHANGED")
        if not {"no-new-privileges:true", "no-new-privileges"}.intersection(
            h.get("SecurityOpt") or []
        ):
            raise ValueError("ARM64_NO_NEW_PRIVILEGES_REQUIRED")
    return {
        "host_inspect_verified": True,
        "guest_mount_verified": False,
        "image_id": observed["Image"],
        "scope_sha256": content_hash(scope),
    }


def execution_command(scope: dict, phase: str) -> list[str]:
    if phase not in {"probe", "agent"}:
        raise ValueError("VISION_PHASE_INVALID")
    argv = [
        "create",
        "--name",
        f"aah-vision-{scope['session_id']}-{phase}",
        "--label",
        f"aah.session={scope['session_id']}",
        "--read-only",
        "--network",
        "none",
        "--user",
        "65532:65532",
        "--cpus",
        "2",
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
        "--tmpfs",
        "/work:rw,noexec,nosuid,nodev,size=16777216,uid=65532,gid=65532,mode=0700",
        "--env",
        "PYTHONSAFEPATH=1",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "PYTHONPATH=/opt/vision-runtime:/opt/vision-support/aah-runtime.zip",
        "--env",
        "HOME=/work",
        "--env",
        "TMPDIR=/work",
        "--env",
        "MPLBACKEND=Agg",
        "--env",
        "MPLCONFIGDIR=/work/mpl",
        "--env",
        "OPENBLAS_NUM_THREADS=1",
        "--env",
        "OMP_NUM_THREADS=1",
        "--workdir",
        "/work",
    ]
    for source, dest in scope["mounts"].items():
        if "," in source or "," in dest:
            raise ValueError("VISION_MOUNT_DELIMITER")
        argv += ["--mount", f"type=bind,src={source},dst={dest},readonly,bind-propagation=rprivate"]
    image, entrypoint, prefix = IMAGE, "/usr/bin/python3", []
    if scope.get("sealed_standalone_execution"):
        expected = SEALED_LIBRARY_PATH
        if "qemu_runtime" in scope or scope.get("native_library_path") != expected:
            raise ValueError("VISION_SEALED_LIBRARY_PATH_CHANGED")
        argv += ["--env", "LD_LIBRARY_PATH=" + expected]
    if "qemu_runtime" in scope:
        from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
        from adaptive_agent_harness.contracts.base import content_hash

        binding = QemuPythonBinding.model_validate(scope["qemu_runtime"])
        if (
            content_hash(scope["qemu_runtime"]) != scope.get("qemu_runtime_sha256")
            or scope.get("image_id") != binding.image_id
            or binding.emulator not in scope["mounts"].values()
        ):
            raise ValueError("VISION_QEMU_SCOPE_CHANGED")
        argv += [
            "--platform",
            "linux/arm64",
            "--env",
            "LD_LIBRARY_PATH=" + binding.system_library_path,
        ]
        image, entrypoint = binding.image_id, binding.emulator
        prefix = ["-L", binding.rootfs, binding.python]
    return argv + [
        "--entrypoint",
        entrypoint,
        image,
        *prefix,
        "-B",
        "/opt/vision-support/vision_standalone_guest.py",
        phase,
        "/opt/vision-support/guest-plan.json",
    ]


def arm64_environment_sha256(scope: dict, review: dict) -> str:
    """Content approval must bind the new ABI/layout, not an inherited x86 flag."""
    from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
    from adaptive_agent_harness.contracts.base import content_hash

    b = QemuPythonBinding.model_validate(scope["qemu_runtime"])
    return content_hash(
        {
            "architecture": "aarch64",
            "python": "3.12.15",
            "base_manifest_digest": b.base_manifest_digest,
            "image_id": b.image_id,
            "qemu_runtime_sha256": content_hash(scope["qemu_runtime"]),
            "mounts": scope["mounts"],
            "uid": b.uid,
            "gid": b.gid,
            "network": b.network,
            "runtime_manifest_sha256": content_hash(review["runtime_manifest"]),
            "support_manifest_sha256": content_hash(review["support_manifest"]),
        }
    )


def validate_review(path: Path, expected_sha: str, *, now: datetime | None = None) -> dict:
    raw, _ = read_regular(path.parent, path.name, 16 * 1024**2, reject_hardlinks=True)
    if digest(raw) != expected_sha:
        raise ValueError("VISION_REVIEW_SHA_CHANGED")
    review = json.loads(raw)
    if str(review.get("status", "")).startswith("BLOCKED"):
        raise ValueError("VISION_REVIEW_BLOCKED_NOT_EXECUTABLE")
    scope = review["scope"]
    if (now or datetime.now(UTC)) >= datetime.fromisoformat(scope["expires_at"]):
        raise ValueError("VISION_REVIEW_EXPIRED")
    if Path(scope["execution_root"]).exists():
        raise ValueError("VISION_SESSION_ALREADY_CLAIMED")
    for name, sha in review["bound_files"].items():
        p = Path(name)
        body, _ = read_regular(p.parent, p.name, 64 * 1024**2, reject_hardlinks=True)
        if digest(body) != sha:
            raise ValueError("VISION_REVIEW_INPUT_CHANGED:" + name)
    if "implementation_sha256" in scope:
        from adaptive_agent_harness.runtime.managed import implementation_hash

        if scope["implementation_sha256"] != implementation_hash():
            raise ValueError("VISION_IMPLEMENTATION_CHANGED")
    verify_tree(Path(scope["runtime_root"]), review["runtime_manifest"])
    verify_tree(Path(scope["support_root"]), review["support_manifest"])
    if "qemu_runtime" in scope:
        from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
        from adaptive_agent_harness.contracts.base import content_hash
        from adaptive_agent_harness.contracts.wheel_policy import CredentialContentReview

        binding = QemuPythonBinding.model_validate(scope["qemu_runtime"])
        dependencies = review.get("system_dependencies", {})
        content = review.get("content_approval", {})
        cr = CredentialContentReview.model_validate(content.get("review", {}))
        environment_sha = arm64_environment_sha256(scope, review)
        if (
            scope["static_lock_sha256"] != binding.dependency_lock_sha256
            or content_hash(dependencies) != binding.system_dependency_manifest_sha256
            or dependencies.get("locked") is not True
            or review.get("environment_sha256") != environment_sha
            or content.get("environment_sha256") != environment_sha
            or content.get("review_sha256") != content_hash(cr.model_dump(mode="json"))
            or cr.distribution != "pydantic"
            or cr.version != "2.13.5"
            or cr.classification != "FALSE_POSITIVE"
            or cr.member != "pydantic/networks.py"
            or len(cr.matches) != 11
            or review["runtime_manifest"].get(cr.member, {}).get("sha256") != cr.member_sha256
        ):
            raise ValueError("VISION_ARM64_DEPENDENCIES_OR_CONTENT_UNBOUND")
    elif scope["static_lock_sha256"] != LOCK_SHA256 or scope["image_id"] != IMAGE:
        raise ValueError("VISION_SCOPE_IDENTITY")
    if review["commands"] != {
        phase: execution_command(scope, phase) for phase in ("probe", "agent")
    }:
        raise ValueError("VISION_COMMAND_CHANGED")
    return review


def acceptance_gate(evidence: dict, *, file_agent=None) -> bool:
    """Join actual execution, Collector and durable completion; never infer from a mock."""
    required = (
        "runtime_dependencies_verified",
        "original_agent_verified",
        "input_accepted",
        "output_schema_valid",
        "real_process_exit_zero",
        "resource_limits_verified",
        "audit_committed",
        "queue_drained",
        "checkpoint_verified",
        "receipt_ledger_match",
        "separate_process_restore",
        "cleanup_verified",
        "output_hashes_verified",
    )
    frames_verified = evidence.get("processed_frames") == 120
    if file_agent is not None:
        from adaptive_agent_harness.contracts.vision_input import CameraFileAgent

        profile = CameraFileAgent.model_validate(file_agent)
        frames_verified = (
            evidence.get("processed_frames") == len(profile.sample_indices)
            and evidence.get("processed_frame_indices") == list(profile.sample_indices)
            and evidence.get("file_agent_sha256") == content_hash(profile.model_dump(mode="json"))
        )
    return (
        all(evidence.get(k) is True for k in required)
        and frames_verified
        and evidence.get("mock_detection") is False
    )


def restore_outputs(root: Path, records: list[dict]) -> dict:
    """Restore bounded guest bytes, not its success claims; host Collector must revalidate."""
    import base64

    if len(records) > 512:
        raise ValueError("VISION_OUTPUT_COUNT")
    decoded, total = {}, 0
    for record in records:
        name = record["path"]
        part = PurePosixPath(name)
        if (
            not name
            or part.is_absolute()
            or ".." in part.parts
            or str(part) != name
            or "\\" in name
            or name in decoded
        ):
            raise ValueError("VISION_OUTPUT_PATH")
        if len(record["base64"]) > 12 * 1024**2:
            raise ValueError("VISION_OUTPUT_ENCODED_LIMIT")
        body = base64.b64decode(record["base64"], validate=True)
        total += len(body)
        if total > 8 * 1024**2 or len(body) != record["bytes"] or digest(body) != record["sha256"]:
            raise ValueError("VISION_OUTPUT_SIZE_OR_HASH")
        decoded[name] = body
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700)
    for name, body in decoded.items():
        write_once(root / name, body)
    return {
        "files": {name: digest(body) for name, body in decoded.items()},
        "bytes": total,
        "schema_validated": False,
        "execution_verified": False,
    }
