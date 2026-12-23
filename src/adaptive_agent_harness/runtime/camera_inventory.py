"""Standalone guest inventory/import probe and one selected-helper compile.

No action on import. Run only inside an exactly approved network-none container.
Never starts Gazebo, PX4, DDS, a ROS node or the user's Agent.
"""

import ctypes
import hashlib
import importlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

PACKAGES = (
    "ros-jazzy-ros-gz-bridge",
    "ros-jazzy-sensor-msgs",
    "ros-jazzy-rclpy",
    "ros-jazzy-rmw-implementation",
    "ros-jazzy-rmw-fastrtps-cpp",
    "ros-jazzy-gz-transport-vendor",
    "ros-jazzy-gz-msgs-vendor",
    "libgz-transport13",
    "libgz-msgs10",
    "libgz-sim8",
    "python3-opencv",
    "python3-numpy",
    "python3-pydantic",
    "g++",
    "libgz-transport13-dev",
    "libgz-msgs10-dev",
    "libprotobuf-dev",
)


def query(argv: list[str], timeout: int = 5) -> dict:
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
        if len(result.stdout) + len(result.stderr) > 65536:
            raise ValueError("CAMERA_INVENTORY_QUERY_OUTPUT_LIMIT")
        return {
            "argv": argv,
            "exit_code": result.returncode,
            "stdout": result.stdout.decode(errors="replace"),
            "stderr": result.stderr.decode(errors="replace"),
        }
    except FileNotFoundError:
        return {"argv": argv, "status": "TOOL_NOT_INSTALLED"}


def inspect_elf(path: Path) -> dict:
    if not path.exists():
        return {"path": str(path), "status": "NOT_FOUND"}
    with path.open("rb") as stream:
        magic = stream.read(4)
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "path": str(path),
        "sha256": digest,
        "elf": magic == b"\x7fELF",
        "headers": query(["/usr/bin/readelf", "-h", "-d", str(path)]),
        "shared_resolution": query(["/usr/bin/ldd", str(path)]),
    }


def open_artifact_directory(root: Path, contract: dict) -> int:
    """Open the reviewed directory without following links; caller closes fd."""
    import stat

    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        actual = os.fstat(fd)
        expected = contract["identity"]
        if any(getattr(actual, key) != value for key, value in expected.items()):
            raise ValueError("ARTIFACT_DIRECTORY_IDENTITY_CHANGED")
        if not stat.S_ISDIR(actual.st_mode):
            raise ValueError("ARTIFACT_DIRECTORY_NOT_DIRECTORY")
        return fd
    except BaseException:
        os.close(fd)
        raise


def rename_artifact_noreplace(directory_fd: int, temporary: str, final: str) -> None:
    """Atomic Linux renameat2(RENAME_NOREPLACE); never fall back to overwrite."""
    operation = ctypes.CDLL(None, use_errno=True).renameat2
    operation.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    operation.restype = ctypes.c_int
    if operation(directory_fd, temporary.encode(), directory_fd, final.encode(), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def publish_helper_artifact(source: Path, root: Path, contract: dict, source_sha256: str) -> dict:
    """Bounded fd-based tmpfs-to-bind copy, verification and durable no-replace publication.

    Failed partial/final files are retained in quarantine. No removal, source edit,
    subprocess, Docker invocation, download or implicit retry occurs here.
    """
    import stat
    from uuid import UUID

    if contract.get("protocol") != "PERSISTENT_BIND_V1":
        raise ValueError("ARTIFACT_PROTOCOL_INVALID")
    run = str(UUID(contract["run_id"]))
    temporary = f".gz-camera.{run}.part"
    final = "gz-camera"
    if (contract["temporary_name"], contract["final_name"]) != (temporary, final):
        raise ValueError("ARTIFACT_NAMES_INVALID")
    if (os.geteuid(), os.getegid()) != (contract["guest_uid"], contract["guest_gid"]):
        raise ValueError("ARTIFACT_GUEST_IDENTITY_INVALID")
    maximum = contract["maximum_bytes"]
    if not 64 <= maximum <= 4 * 1024**2:
        raise ValueError("ARTIFACT_LIMIT_INVALID")
    directory_fd = open_artifact_directory(root, contract)
    source_fd = output_fd = None
    published = False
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

    def same(a, b):
        return all(getattr(a, key) == getattr(b, key) for key in identity)

    def eligible(item):
        return (
            stat.S_ISREG(item.st_mode)
            and item.st_nlink == 1
            and item.st_uid == contract["guest_uid"]
            and item.st_gid == contract["guest_gid"]
            and 64 <= item.st_size <= maximum
        )

    try:
        if os.listdir(directory_fd):
            raise ValueError("ARTIFACT_OUTPUT_NOT_EMPTY")
        space = os.fstatvfs(directory_fd)
        if space.f_bavail * space.f_frsize < maximum + 8 * 1024**2:
            raise ValueError("ARTIFACT_DISK_SPACE_LOW")
        source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        before = os.fstat(source_fd)
        if not eligible(before):
            raise ValueError("ARTIFACT_SOURCE_INVALID")
        output_fd = os.open(
            temporary,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        copied = 0
        digest = hashlib.sha256()
        header = b""
        while block := os.read(source_fd, 65536):
            copied += len(block)
            if copied > maximum:
                raise ValueError("ARTIFACT_SIZE_LIMIT")
            header = (header + block)[:64]
            digest.update(block)
            view = memoryview(block)
            while view:
                count = os.write(output_fd, view)
                if count <= 0:
                    raise OSError("ARTIFACT_SHORT_WRITE")
                view = view[count:]
        if (
            not same(before, os.fstat(source_fd))
            or before.st_nlink != os.fstat(source_fd).st_nlink
            or not same(before, os.stat(source, follow_symlinks=False))
        ):
            raise ValueError("ARTIFACT_SOURCE_CHANGED")
        if copied != before.st_size or digest.hexdigest() != source_sha256:
            raise ValueError("ARTIFACT_COPY_HASH_MISMATCH")
        if (
            len(header) < 64
            or header[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(header[18:20], "little") != 62
        ):
            raise ValueError("ARTIFACT_ELF_ARCHITECTURE")
        os.fchmod(output_fd, 0o555)
        os.fsync(output_fd)
        os.lseek(output_fd, 0, os.SEEK_SET)
        check = hashlib.sha256()
        readback = 0
        while block := os.read(output_fd, 65536):
            readback += len(block)
            if readback > maximum:
                raise ValueError("ARTIFACT_SIZE_LIMIT")
            check.update(block)
        written = os.fstat(output_fd)
        if not eligible(written) or readback != copied or check.hexdigest() != source_sha256:
            raise ValueError("ARTIFACT_DESTINATION_HASH_MISMATCH")
        if not same(written, os.stat(temporary, dir_fd=directory_fd, follow_symlinks=False)):
            raise ValueError("ARTIFACT_TEMPORARY_REPLACED")
        rename_artifact_noreplace(directory_fd, temporary, final)
        published = True
        final_stat = os.stat(final, dir_fd=directory_fd, follow_symlinks=False)
        # rename changes ctime; identity and all content/permission fields must
        # still match the held fd. A swapped pathname never produces success.
        if not same(final_stat, os.fstat(output_fd)) or not eligible(final_stat):
            raise ValueError("ARTIFACT_FINAL_REPLACED")
        os.fsync(directory_fd)
        if not same(final_stat, os.stat(final, dir_fd=directory_fd, follow_symlinks=False)):
            raise ValueError("ARTIFACT_FINAL_REPLACED")
        if any(
            getattr(os.stat(root, follow_symlinks=False), key) != value
            for key, value in contract["identity"].items()
        ):
            raise ValueError("ARTIFACT_DIRECTORY_IDENTITY_CHANGED")
        return {
            "protocol": "PERSISTENT_BIND_V1",
            "guest_sha256": source_sha256,
            "persisted_sha256": check.hexdigest(),
            "bytes": copied,
            "mode": "0o555",
            "owner_uid": final_stat.st_uid,
            "owner_gid": final_stat.st_gid,
            "device": final_stat.st_dev,
            "inode": final_stat.st_ino,
            "rename_noreplace": True,
            "file_fsync_completed": True,
            "directory_fsync_completed": True,
            "published": True,
            "runtime_verified": False,
        }
    except BaseException as error:
        error.artifact_published = published
        raise
    finally:
        if output_fd is not None:
            os.close(output_fd)
        if source_fd is not None:
            os.close(source_fd)
        os.close(directory_fd)


def installed_status_evidence(path: Path = Path("/var/lib/dpkg/status")) -> dict:
    """Bounded read of the actual guest database, not a build Manifest."""
    import stat

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size > 16 * 1024**2
        ):
            raise ValueError("GUEST_DPKG_STATUS_UNSAFE_OR_OVERSIZED")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(16 * 1024**2 + 1)
        after = os.fstat(fd)
        if (
            len(raw) != before.st_size
            or len(raw) > 16 * 1024**2
            or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns)
            != (after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns)
        ):
            raise ValueError("GUEST_DPKG_STATUS_CHANGED")
        return {
            "path": str(path),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "raw": raw.decode("utf-8"),
            "actual_guest_file": True,
        }
    finally:
        os.close(fd)


def inventory(*, compile_helper: bool = False, include_installed_status: bool = False) -> dict:
    if os.geteuid() != 65532 or os.environ.get("AAH_CAMERA_CLOSURE_PROBE") != "1":
        raise ValueError("APPROVED_CAMERA_GUEST_PROBE_REQUIRED")
    result = {
        "protocol": "AAH_CAMERA_CLOSURE_INVENTORY_V1",
        "uid": os.geteuid(),
        "architecture": platform.machine(),
        "python": sys.version.split()[0],
        "packages": [],
        "imports": {},
        "gazebo_started": False,
        "agent_started": False,
    }
    if include_installed_status:
        result["dpkg_status"] = installed_status_evidence()
        result["abi_libraries"] = [
            inspect_elf(Path(p))
            for p in (
                "/usr/lib/x86_64-linux-gnu/libgz-transport13.so.13",
                "/usr/lib/x86_64-linux-gnu/libgz-msgs10.so.10",
                "/usr/lib/x86_64-linux-gnu/libprotobuf.so.32",
                "/usr/lib/x86_64-linux-gnu/libstdc++.so.6",
                "/opt/ros/jazzy/lib/librclcpp.so",
                "/opt/ros/jazzy/lib/librmw_implementation.so",
                "/opt/ros/jazzy/lib/librmw_fastrtps_cpp.so",
                "/opt/ros/jazzy/lib/libsensor_msgs__rosidl_typesupport_fastrtps_c.so",
            )
        ]
    for package in PACKAGES:
        result["packages"].append(
            query(
                [
                    "/usr/bin/dpkg-query",
                    "-W",
                    "-f=${Package}\t${Status}\t${Version}\t${Architecture}\n",
                    package,
                ]
            )
        )
    result["bridge_package_files"] = query(["/usr/bin/dpkg-query", "-L", "ros-jazzy-ros-gz-bridge"])
    imports = (
        ("rclpy", "sensor_msgs.msg")
        if include_installed_status
        else ("rclpy", "sensor_msgs.msg", "cv2", "numpy", "pydantic")
    )
    for name in imports:
        try:
            module = importlib.import_module(name)
            record = {
                "status": "IMPORTED",
                "version": str(getattr(module, "__version__", "UNKNOWN")),
                "origin": str(getattr(module, "__file__", "UNKNOWN")),
            }
            if name == "rclpy":
                from rclpy.utilities import get_rmw_implementation_identifier

                record["rmw_implementation"] = get_rmw_implementation_identifier()
            if name == "sensor_msgs.msg":
                for kind in ("Image", "CameraInfo"):
                    cls = getattr(module, kind)
                    cls.__class__.__import_type_support__()
                    if cls._TYPE_SUPPORT is None:
                        raise ValueError("SENSOR_TYPE_SUPPORT_NOT_LOADED")
                record["Image_CameraInfo_type_support"] = True
            if name == "cv2":
                capture = module.VideoCapture("/opt/harness/probe.avi")
                decoded = hashlib.sha256()
                count = 0
                try:
                    if not capture.isOpened():
                        raise ValueError("OCI_AVI_DECODER_FAILED")
                    record["fps"] = float(capture.get(module.CAP_PROP_FPS))
                    while count < 3:
                        ok, frame = capture.read()
                        if not ok:
                            break
                        if frame.shape != (1, 2, 3):
                            raise ValueError("OCI_AVI_DIMENSIONS_MISMATCH")
                        decoded.update(frame.tobytes())
                        count += 1
                finally:
                    capture.release()
                if count != 2 or decoded.hexdigest() != hashlib.sha256(b"abcdef" * 2).hexdigest():
                    raise ValueError("OCI_AVI_PIXELS_MISMATCH")
                record.update(decoded_frames=count, decoded_sha256=decoded.hexdigest())
            result["imports"][name] = record
        except (ImportError, AttributeError, OSError, ValueError) as error:
            result["imports"][name] = {
                "status": "UNAVAILABLE_OR_ABI_FAILED",
                "error_type": type(error).__name__,
                "reason": str(error)[:512],
            }
    bridge = Path("/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge")
    result["bridge_executable"] = inspect_elf(bridge)
    lib = Path("/opt/ros/jazzy/lib/libros_gz_bridge.so")
    result["bridge_library"] = inspect_elf(lib)
    try:
        ctypes.CDLL(str(lib))
        result["bridge_library"]["load"] = "LOADED"
    except OSError as error:
        result["bridge_library"]["load"] = "UNAVAILABLE_OR_ABI_FAILED"
        result["bridge_library"]["load_reason"] = str(error)[:512]
    if compile_helper:
        target = Path("/work/gz-camera")
        if target.exists():
            raise ValueError("CAMERA_HELPER_OUTPUT_ALREADY_EXISTS")
        compile_result = query(
            [
                "/usr/bin/g++",
                "-std=c++17",
                "-O1",
                "-I/usr/include/gz/transport13",
                "-I/usr/include/gz/msgs10",
                "-I/usr/include/gz/utils2",
                "-I/usr/include/gz/math7",
                "-I/usr/include/eigen3",
                "/opt/harness/gazebo-camera-cli.cc",
                "-o",
                str(target),
                "-lgz-transport13",
                "-lgz-msgs10",
                "-lprotobuf",
                "-pthread",
            ],
            timeout=40,
        )
        result["helper_compile"] = compile_result
        if compile_result.get("exit_code") != 0:
            result["first_failure"] = "CAMERA_HELPER_COMPILE_FAILED"
            return result
        result["helper_elf"] = inspect_elf(target)
        try:
            contract = json.loads(Path("/opt/harness/artifact-output-contract.json").read_bytes())
            result["helper_export"] = publish_helper_artifact(
                target, Path("/artifacts"), contract, result["helper_elf"]["sha256"]
            )
            result["persisted_helper_elf"] = inspect_elf(Path("/artifacts/gz-camera"))
            # With no arguments, the unchanged helper returns 64 before creating
            # a Transport Node. This tests loader/entrypoint, never a GZ service.
            result["helper_entrypoint_probe"] = query(["/artifacts/gz-camera"])
            linked = result["persisted_helper_elf"]["shared_resolution"]
            if (
                linked.get("exit_code") != 0
                or "not found" in linked.get("stdout", "")
                or result["helper_entrypoint_probe"].get("exit_code") != 64
            ):
                result["first_failure"] = "CAMERA_HELPER_RUNTIME_PROBE_FAILED"
        except (OSError, ValueError, RuntimeError, AttributeError) as error:
            result["first_failure"] = "CAMERA_HELPER_PERSIST_EXPORT_FAILED"
            result["helper_export_error"] = {
                "type": type(error).__name__,
                "reason": str(error)[:1024],
                "published_but_unverified": getattr(error, "artifact_published", False),
            }
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["--installed-status"]:
        report = inventory(include_installed_status=True)
    elif sys.argv[1:] == ["--compile-helper", "--persist-artifact"]:
        report = inventory(compile_helper=True)
    else:
        raise SystemExit("EXACT_CAMERA_PROBE_ARGUMENT_REQUIRED")
    print(json.dumps(report, sort_keys=True), flush=True)
    raise SystemExit(1 if report.get("first_failure") else 0)
