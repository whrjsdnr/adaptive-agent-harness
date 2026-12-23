"""Fail-closed file inventory; no container, simulator, package installation or grant."""

import hashlib
import posixpath
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.px4_runtime_bundle import PX4RuntimeBundle
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular


def inspect_gazebo_plugins(
    runtime_root: Path,
    *,
    readelf: Callable[[Path], str],
    available_libraries: set[str] | None = None,
) -> dict:
    """Check configured custom plugins as data, without dlopen, ldd or execution.

    A SONAME inventory is only a presence check, never proof of transitive ABI or
    loader success. Standard Gazebo plugins still require image/live validation.
    """
    config, _ = read_regular(runtime_root, "server.config", 65536, reject_hardlinks=True)
    rows, blockers, inherited = [], [], []
    for plugin in ET.fromstring(config).iter("plugin"):
        filename = plugin.get("filename", "")
        if not filename.startswith("lib") or not filename.endswith(".so"):
            inherited.append(filename)
            continue
        row = dict(filename=filename, alias=plugin.get("name"), actual_loading="NOT_RUN")
        rows.append(row)
        if Path(filename).name != filename:
            blockers.append("INVALID_PLUGIN_PATH:" + filename)
            continue
        path = runtime_root / "lib" / filename
        if not path.exists():
            row.update(present=False, elf=None, dynamic=None, registration=None)
            blockers.append("MISSING_PLUGIN:" + filename)
            continue
        no_symlink_ancestors(path)
        raw, _ = read_regular(runtime_root, "lib/" + filename, 128 * 1024**2)
        row.update(present=True, sha256=hashlib.sha256(raw).hexdigest())
        if (
            raw[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(raw[16:18], "little") != 3
            or int.from_bytes(raw[18:20], "little") != 62
        ):
            blockers.append("PLUGIN_ELF_ABI_INVALID:" + filename)
            continue
        row["elf"] = "ELF64_LE_AMD64_SHARED"
        text = readelf(path)
        dynamic = parse_runtime_dynamic(text)
        row["dynamic"] = dynamic
        versions = {"sim": "8", "transport": "13", "sensors": "8", "msgs": "10"}
        for name in dynamic["needed"]:
            match = re.match(r"libgz-(sim|transport|sensors|msgs)(\d+)\.so", name)
            if match and match[2] != versions[match[1]]:
                blockers.append("PLUGIN_GAZEBO_ABI_MISMATCH:" + filename + ":" + name)
        # An undefined hook is not a registration exported by this ELF.
        row["registration"] = bool(
            re.search(r"FUNC\s+GLOBAL\s+DEFAULT\s+(?!UND\b)\S+\s+GzPluginHook\b", text)
        )
        if not row["registration"]:
            blockers.append("PLUGIN_REGISTRATION_MISSING:" + filename)
        row["dependency_presence"] = (
            None
            if available_libraries is None
            else {name: name in available_libraries for name in dynamic["needed"]}
        )
        if available_libraries is None:
            blockers.append("PLUGIN_DEPENDENCY_INVENTORY_UNKNOWN:" + filename)
        else:
            blockers.extend(
                "PLUGIN_DEPENDENCY_MISSING:" + filename + ":" + name
                for name, present in row["dependency_presence"].items()
                if not present
            )
    return dict(
        status="BLOCKED" if blockers else "CUSTOM_PLUGIN_STATIC_CHECKS_PASSED",
        plugins=rows,
        inherited_plugins=inherited,
        blockers=blockers,
        actual_loading="NOT_RUN",
        gazebo_discovery="UNKNOWN",
        execution_authority=False,
    )


def parse_runtime_dynamic(text: str) -> dict:
    """Interpret static readelf output; this never loads the inspected object."""
    fields: dict[str, list[str]] = {}
    for tag, value in re.findall(r"\((NEEDED|SONAME|RPATH|RUNPATH)\).*?\[([^\]]*)\]", text):
        fields.setdefault(tag, []).append(value)
    if any(len(fields.get(tag, [])) > 1 for tag in ("SONAME", "RPATH", "RUNPATH")):
        raise ValueError("PX4_DYNAMIC_DUPLICATE_TAG")
    needed = fields.get("NEEDED", [])
    if len(set(needed)) != len(needed) or any("/" in n or not n for n in needed):
        raise ValueError("PX4_DYNAMIC_NEEDED_INVALID")
    paths = [
        part for tag in ("RPATH", "RUNPATH") for v in fields.get(tag, []) for part in v.split(":")
    ]
    if any(not p or not (p.startswith("/") or p.startswith("$ORIGIN/")) for p in paths):
        raise ValueError("PX4_DYNAMIC_UNSAFE_SEARCH_PATH")
    return {
        "needed": needed,
        "soname": next(iter(fields.get("SONAME", [])), None),
        "rpath": fields.get("RPATH", []),
        "runpath": fields.get("RUNPATH", []),
        "build_directory_paths": [p for p in paths if p.startswith("/opt/aah-build/")],
        "actual_loading": "NOT_RUN",
    }


def resolve_image_file(entries: dict[str, dict], path: str) -> str:
    """Resolve image links as data, including directory links, never host links.

    The caller indexes effective layers (including whiteouts). A link's absolute
    target is rooted in that image. Cycles and lexical escapes fail closed.
    """
    if not path.startswith("/") or ".." in Path(path).parts:
        raise ValueError("PX4_IMAGE_PATH_INVALID")
    pending = path.lstrip("/").split("/")
    resolved: list[str] = []
    seen = set()
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                raise ValueError("PX4_IMAGE_LINK_ESCAPE")
            resolved.pop()
            continue
        candidate = "/".join((*resolved, part))
        item = entries.get(candidate)
        if item is None:
            raise ValueError("PX4_IMAGE_FILE_MISSING:" + candidate)
        if item["kind"] in ("symlink", "hardlink"):
            if candidate in seen or len(seen) >= 32:
                raise ValueError("PX4_IMAGE_LINK_CYCLE")
            seen.add(candidate)
            target = item["target"]
            if not target or "\x00" in target:
                raise ValueError("PX4_IMAGE_LINK_INVALID")
            if target.startswith("/") or item["kind"] == "hardlink":
                resolved = []
            pending = target.lstrip("/").split("/") + pending
        else:
            if pending and item["kind"] != "directory":
                raise ValueError("PX4_IMAGE_PARENT_NOT_DIRECTORY")
            resolved.append(part)
    final = posixpath.join(*resolved) if resolved else ""
    if entries.get(final, {}).get("kind") != "regular":
        raise ValueError("PX4_IMAGE_REGULAR_FILE_REQUIRED")
    return final


def runtime_loader_environment() -> dict[str, str]:
    """Fixed proposed layout, with no inherited empty/current-directory search."""
    return {
        "LD_LIBRARY_PATH": "/opt/aah-runtime/lib:/opt/ros/jazzy/lib:/opt/px4_ros2/install/px4_msgs/lib",
        "GZ_SIM_SYSTEM_PLUGIN_PATH": "/opt/aah-runtime/lib",
        "GZ_SIM_RESOURCE_PATH": "/opt/aah-runtime/models:/opt/aah-runtime/worlds:/opt/aah-user/maps",
        "GZ_SIM_SERVER_CONFIG_PATH": "/opt/aah-runtime/server.config",
        "PX4_GZ_MODELS": "/opt/aah-runtime/models",
        "PX4_GZ_WORLDS": "/opt/aah-runtime/worlds",
        "PX4_GZ_PLUGINS": "/opt/aah-runtime/lib",
        "HEADLESS": "1",
        "GZ_IP": "127.0.0.1",
        "ROS_DOMAIN_ID": "42",
        "ROS_LOCALHOST_ONLY": "1",
    }


def inspect_runtime_bundle(
    bundle: PX4RuntimeBundle, *, owner_uid: int, required_startup_files: tuple[str, ...] = ()
) -> dict:
    """Rehash available files; missing roles and unobserved runtime evidence block use.

    Host file checks do not execute ldd or ROS imports. Image observations must be
    supplied separately after the existing approved runtime verification path.
    """
    if (
        len(required_startup_files) > 128
        or len(set(required_startup_files)) != len(required_startup_files)
        or any(
            Path(n).is_absolute() or ".." in Path(n).parts or n in ("", ".")
            for n in required_startup_files
        )
    ):
        raise ValueError("PX4_BUNDLE_STARTUP_PATH_INVALID")
    roles: dict[str, list[str]] = {}
    total = 0
    for entry in bundle.files:
        no_symlink_ancestors(entry.root)
        path = entry.root / entry.relative_path
        no_symlink_ancestors(path)
        if path.stat().st_uid != owner_uid:
            raise ValueError("PX4_BUNDLE_OWNER_MISMATCH")
        raw, _ = read_regular(entry.root, entry.relative_path, 128 * 1024**2, reject_hardlinks=True)
        total += len(raw)
        if total > 512 * 1024**2:
            raise ValueError("PX4_BUNDLE_TOTAL_SIZE_EXCEEDED")
        if len(raw) != entry.size_bytes or hashlib.sha256(raw).hexdigest() != entry.sha256:
            raise ValueError("PX4_BUNDLE_FILE_CHANGED:" + entry.relative_path)
        if entry.role in (
            "PX4",
            "GAZEBO_PLUGIN",
            "SUPPORT_LIBRARY",
            "XRCE_AGENT",
            "ROS2_TYPE_SUPPORT",
        ):
            if (
                len(raw) < 20
                or raw[:6] != b"\x7fELF\x02\x01"
                or int.from_bytes(raw[16:18], "little") not in (2, 3)
                or int.from_bytes(raw[18:20], "little") != 62
            ):
                raise ValueError("PX4_BUNDLE_ELF_AMD64_REQUIRED")
        roles.setdefault(entry.role, []).append(entry.relative_path)
    blockers = [
        "MISSING_ROLE:" + role
        for role in (
            "PX4",
            "STARTUP",
            "AIRFRAME",
            "WORLD",
            "MODEL",
            "XRCE_AGENT",
            "ROS2_TYPE_SUPPORT",
        )
        if not roles.get(role)
    ]
    plugins = [Path(p).name for p in roles.get("GAZEBO_PLUGIN", [])]
    if len(set(plugins)) != len(plugins):
        raise ValueError("PX4_BUNDLE_DUPLICATE_PLUGIN_BASENAME")
    blockers.extend(
        "MISSING_PLUGIN:" + name for name in bundle.required_plugins if name not in plugins
    )
    startup = {*roles.get("STARTUP", []), *roles.get("AIRFRAME", [])}
    blockers.extend(
        "MISSING_STARTUP:" + name for name in required_startup_files if name not in startup
    )
    for flag in (
        "runtime_image_inventory_verified",
        "shared_libraries_verified",
        "xrce_2_4_3_verified",
        "ros2_jazzy_types_verified",
        "four_message_definitions_verified",
    ):
        if not getattr(bundle, flag):
            blockers.append("UNVERIFIED:" + flag)
    return {
        "status": "BLOCKED" if blockers else "FILES_AND_DECLARATIONS_VALIDATED",
        "bundle_sha256": content_hash(bundle.model_dump(mode="json")),
        "verified_file_count": len(bundle.files),
        "verified_bytes": total,
        "blockers": blockers,
        "execution_authority": False,
        "live_status": "NOT_RUN",
        "scope": "STATIC_LOCAL_FILE_AND_SUPPLIED_DECLARATIONS_ONLY",
    }
