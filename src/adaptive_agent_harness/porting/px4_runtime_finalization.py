"""Offline guards for official runtime-data and ROS type-support generation."""

import hashlib
import os
import re
import shlex
from pathlib import Path

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.px4_plugin_recovery import PLUGIN_FILES
from adaptive_agent_harness.porting.px4_runtime_bundle import (
    resolve_image_file,
    runtime_loader_environment,
)

MESSAGES = ("VehicleStatus", "VehicleLocalPosition", "VehicleAttitude", "BatteryStatus")


def validate_runtime_data_graph(graph: dict[str, dict]) -> tuple[str, ...]:
    """Only utility dependencies of the ROMFS target may be built, never PX4."""
    visited, active = set(), set()

    def visit(name):
        if name in active:
            raise ValueError("ROMFS_DEPENDENCY_CYCLE")
        if name in visited:
            return
        if name not in graph or graph[name]["type"] != "UTILITY":
            raise ValueError("ROMFS_COMPILED_OR_MISSING_TARGET:" + name)
        active.add(name)
        for dependency in graph[name]["dependencies"]:
            visit(dependency)
        active.remove(name)
        visited.add(name)

    visit("romfs_gen_files_target")
    return tuple(sorted(visited))


def validate_runtime_data_commands(text: str) -> None:
    """Ninja dry command listing is checked before the data-only build."""
    if not text.strip() or len(text.encode()) > 1024 * 1024:
        raise ValueError("ROMFS_COMMAND_LIST_INVALID")
    for line in text.splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
        segments: list[list[str]] = [[]]
        for token in tokens:
            if token == "&&":
                segments.append([])
                continue
            if token in (";", "|", "||", "&", ">", ">>", "<"):
                raise ValueError("ROMFS_COMMAND_OPERATOR_REJECTED")
            if "$(" in token or "`" in token:
                raise ValueError("ROMFS_COMMAND_SUBSTITUTION_REJECTED")
            segments[-1].append(token)
        for command in segments:
            allowed = False
            if command and command[0] == "cd":
                allowed = len(command) == 2 and command[1].startswith("/opt/aah-build/")
            elif len(command) >= 3 and command[:2] == ["/usr/bin/cmake", "-E"]:
                allowed = command[2] in {
                    "tar",
                    "remove_directory",
                    "make_directory",
                    "copy_if_different",
                    "copy_directory",
                    "touch",
                    "copy",
                }
            elif len(command) >= 2 and command[0] == "/usr/bin/python3":
                allowed = command[1] in {
                    "/opt/aah-build/sources/PX4-Autopilot/Tools/px_process_airframes.py",
                    "/opt/aah-build/sources/PX4-Autopilot/Tools/serial/generate_config.py",
                    "/opt/aah-build/sources/PX4-Autopilot/Tools/filepaths/generate_config.py",
                }
            if not allowed:
                raise ValueError("ROMFS_COMMAND_EXECUTABLE_REJECTED")


def validate_generated_aliases(
    alias: str, template: str, apps_cpp: str, *, apps_template: str | None = None
) -> tuple[str, ...]:
    """Compare CMake outputs and official template; never invent a module subset."""
    pattern = r"alias ([A-Za-z0-9_]+)='px4-\1 --instance \$px4_instance'\n"
    names = re.findall(pattern, alias)
    if not names or len(names) != len(set(names)) or len(names) > 1024:
        raise ValueError("PX4_ALIAS_SET_INVALID")
    module_code = apps_cpp
    if apps_template is not None:
        left, right = apps_template.split("${builtin_apps_string}")
        bridge = left.split("${builtin_apps_decl_string}")[-1]
        if not right or not apps_cpp.endswith(right) or apps_cpp.count(bridge) != 1:
            raise ValueError("PX4_APPS_TEMPLATE_MISMATCH")
        module_code = apps_cpp[: -len(right)].split(bridge)[1]
    module_names = set(
        re.findall(r'apps\["([A-Za-z0-9_]+)"\]\s*=\s*[A-Za-z0-9_]+_main;', module_code)
    )
    if apps_template is None:
        module_names -= {"shutdown", "list_tasks", "list_files", "sleep"}
    if set(names) != module_names:
        raise ValueError("PX4_ALIAS_BUILTIN_MISMATCH")
    generated = "".join(f"alias {n}='px4-{n} --instance $px4_instance'\n" for n in names)
    if (
        template.count("${alias_string}") != 1
        or template.replace("${alias_string}", generated) != alias
    ):
        raise ValueError("PX4_ALIAS_TEMPLATE_MISMATCH")
    return tuple(names)


def validate_ros_type_hashes(rows: dict[str, str]) -> None:
    """Require actual generated RIHS hashes, not normalized source SHA values."""
    if set(rows) != set(MESSAGES) or any(
        re.fullmatch(r"RIHS01_[0-9a-f]{64}", value) is None or value == "RIHS01_" + "0" * 64
        for value in rows.values()
    ):
        raise ValueError("ROS_RUNTIME_TYPE_HASH_INVALID")


def finalized_runtime_environment() -> dict[str, str]:
    """Fixed allowlisted paths; bind this whole mapping in the reviewed request."""
    return {
        **runtime_loader_environment(),
        "PATH": "/opt/aah-runtime/bin:/opt/ros/jazzy/bin:/usr/local/bin:/usr/bin:/bin",
        "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp",
        "PYTHONPATH": "/opt/px4_ros2/install/px4_msgs/lib/python3.12/site-packages:/opt/ros/jazzy/lib/python3.12/site-packages",
        "AMENT_PREFIX_PATH": "/opt/px4_ros2/install/px4_msgs:/opt/ros/jazzy",
        "PYTHONNOUSERSITE": "1",
        "PYTHONSAFEPATH": "1",
        "PX4_UXRCE_DDS_NS": "",
        "PX4_GZ_STANDALONE": "1",
        "PX4_SIM_MODEL": "gz_x500",
        "PX4_GZ_WORLD": "default",
        "HOME": "/work",
        "TMPDIR": "/work",
    }


def inspect_finalization_export(root: Path, *, owner_uid: int) -> dict[str, dict]:
    """Hash bounded exported files and validate links entirely inside the export.

    Explicit module links are relative to the existing PX4 executable. Generated
    ROS links may only resolve inside this export, not into the build workspace.
    """
    no_symlink_ancestors(root)
    entries = {}
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in (*dirs, *files):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            info = path.lstat()
            if info.st_uid != owner_uid:
                raise ValueError("RUNTIME_EXPORT_OWNER_MISMATCH")
            if path.is_symlink():
                target = os.readlink(path)
                if target.startswith("/"):
                    raise ValueError("RUNTIME_EXPORT_ABSOLUTE_LINK")
                entries[relative] = {"kind": "symlink", "target": target}
            elif path.is_dir():
                entries[relative] = {"kind": "directory"}
            elif path.is_file():
                raw, _ = read_regular(root, relative, 128 * 1024**2, reject_hardlinks=True)
                total += len(raw)
                if total > 512 * 1024**2:
                    raise ValueError("RUNTIME_EXPORT_BYTES_EXCEEDED")
                entries[relative] = {
                    "kind": "regular",
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            else:
                raise ValueError("RUNTIME_EXPORT_SPECIAL_FILE")
            if len(entries) > 20000:
                raise ValueError("RUNTIME_EXPORT_FILE_COUNT")
    for path, row in entries.items():
        if row["kind"] == "symlink":
            final = resolve_image_file(entries, "/" + path)
            row["resolved"] = final
            if path.startswith("runtime/bin/px4-") and (
                row["target"] != "px4" or final != "runtime/bin/px4"
            ):
                raise ValueError("RUNTIME_MODULE_LINK_TARGET_INVALID")
    return entries


def verify_finalized_runtime_tree(root: Path, *, owner_uid: int) -> dict[str, dict]:
    entries = inspect_finalization_export(root, owner_uid=owner_uid)
    package = "px4_ros2/install/px4_msgs/"
    required = {
        "runtime/bin/px4",
        "runtime/bin/MicroXRCEAgent",
        "runtime/bin/px4-alias.sh",
        "runtime/etc/init.d-posix/rcS",
        "runtime/etc/init.d-posix/airframes/4001_gz_x500",
        package + "share/ament_index/resource_index/packages/px4_msgs",
        package + "share/px4_msgs/package.xml",
        "runtime/lib/libOpticalFlow.so",
        *("runtime/lib/" + n for n in PLUGIN_FILES),
    }
    for kind in ("c", "cpp", "fastrtps_c", "fastrtps_cpp"):
        required.add(package + "lib/libpx4_msgs__rosidl_typesupport_" + kind + ".so")
    for name in MESSAGES:
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
        required.add(package + "share/px4_msgs/msg/" + name + ".msg")
        required.add(package + "lib/python3.12/site-packages/px4_msgs/msg/_" + snake + ".py")
    if any(path not in entries for path in required):
        raise ValueError("RUNTIME_REQUIRED_PRODUCT_MISSING")
    for path in required:
        final = resolve_image_file(entries, "/" + path)
        if path.endswith(".so") or path in ("runtime/bin/px4", "runtime/bin/MicroXRCEAgent"):
            raw, _ = read_regular(root, final, 128 * 1024**2, reject_hardlinks=True)
            if (
                len(raw) < 20
                or raw[:6] != b"\x7fELF\x02\x01"
                or int.from_bytes(raw[18:20], "little") != 62
            ):
                raise ValueError("RUNTIME_PRODUCT_ELF_AMD64_REQUIRED")
    return entries
