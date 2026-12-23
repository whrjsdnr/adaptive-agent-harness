"""Inert Debian payload inspection; never install, extract a RootFS or load ELF."""

import gzip
import io
import lzma
import re
import struct
from pathlib import Path

from adaptive_agent_harness.contracts.arm64 import Arm64DebianArtifact
from adaptive_agent_harness.contracts.harness import reject_packaging_content
from adaptive_agent_harness.porting.apt_repository import parse_deb822
from adaptive_agent_harness.porting.foundation_artifacts import (
    LimitedReader,
    deb_ar_members,
    host_deb_tar,
    inspect_tar,
)
from adaptive_agent_harness.porting.oci_rootfs import apply_layer

MAX_EXPANDED = 512 * 1024**2


def parse_readelf_symbols(text: str) -> dict:
    """Decode host readelf text, keeping requirements separate from definitions.

    This proves only symbol-table candidates. It does not perform relocation,
    model the complete Loader search order or certify runtime ABI behavior.
    """
    if len(text) > 128 * 1024**2:
        raise ValueError("ARM64_SYMBOL_REPORT_LIMIT")
    mode, provider = None, None
    requirements, definitions, undefined, exports = {}, set(), [], set()
    version_providers, defaults = {}, set()
    for line in text.splitlines():
        if line.startswith("Version definition section"):
            mode, provider = "definitions", None
        elif line.startswith("Version needs section"):
            mode, provider = "requirements", None
        elif line.startswith("Version symbols section"):
            mode, provider = None, None
        if mode == "requirements":
            file = re.search(r"\bFile: (\S+)\s+Cnt:", line)
            if file:
                provider = file[1]
                requirements.setdefault(provider, set())
            name = re.search(r"\bName: (\S+)\s+Flags:", line)
            if name:
                if provider is None:
                    raise ValueError("ARM64_VERSION_PROVIDER_MISSING")
                requirements[provider].add(name[1])
                index = re.search(r"\bVersion: (\d+)", line)
                if index:
                    version_providers[index[1]] = provider
        elif mode == "definitions":
            name = re.search(r"\bName: (\S+)", line)
            if name:
                definitions.add(name[1])
        parts = line.split(None, 7)
        if len(parts) != 8 or not re.fullmatch(r"\d+:", parts[0]):
            continue
        if parts[4] not in {"GLOBAL", "WEAK", "UNIQUE"}:
            continue
        symbol = parts[7].split()[0]
        if parts[6] == "UND":
            record = {"name": symbol, "weak": parts[4] == "WEAK"}
            index = re.search(r"\((\d+)\)$", parts[7])
            if index:
                record["version_index"] = index[1]
            undefined.append(record)
        elif parts[5] in {"DEFAULT", "PROTECTED"}:
            exports.add(symbol.replace("@@", "@"))
            if "@@" in symbol or "@" not in symbol:
                defaults.add(symbol.split("@")[0])
    return {
        "version_requirements": {k: sorted(v) for k, v in sorted(requirements.items())},
        "version_definitions": sorted(definitions),
        "undefined_symbols": undefined,
        "exported_symbols": sorted(exports),
        "default_exported_symbols": sorted(defaults),
        "version_index_providers": version_providers,
        "runtime_loading_verified": False,
    }


def compare_native_symbols(proofs: dict, edges: list[dict]) -> list[dict]:
    """Match versioned imports to declared providers, not an unrelated union."""
    graph = {}
    for edge in edges:
        graph.setdefault(edge["consumer"], {})[edge["needed"]] = edge["candidates"]
    checks = []
    for path, proof in sorted(proofs.items()):
        reachable, todo = set(), [path]
        while todo:
            node = todo.pop()
            if node in reachable:
                continue
            reachable.add(node)
            for candidates in graph.get(node, {}).values():
                if len(candidates) == 1 and candidates[0] in proofs:
                    todo.append(candidates[0])
        defaults = {s for p in reachable for s in proofs[p]["default_exported_symbols"]}
        missing, weak_missing, strong = [], [], 0
        for symbol in proof["undefined_symbols"]:
            name = symbol["name"]
            if not symbol["weak"]:
                strong += 1
            if "@" in name:
                needed = proof["version_index_providers"].get(symbol.get("version_index"))
                candidates = graph.get(path, {}).get(needed, [])
                found = (
                    len(candidates) == 1
                    and candidates[0] in proofs
                    and name in proofs[candidates[0]]["exported_symbols"]
                )
            else:
                found = name in defaults
            if not found:
                (weak_missing if symbol["weak"] else missing).append(name)
        checks.append(
            {
                "consumer": path,
                "strong_undefined_count": strong,
                "missing_export_candidates": missing,
                "unresolved_optional_weak_symbols": weak_missing,
                "reachable_objects": len(reachable),
            }
        )
    return checks


def inspect_system_deb(
    path: Path, candidate: dict, check=lambda: None, *, runpath_approval=None, rootfs_entries=None
) -> dict:
    """Bind Control/Data bytes to an exact signed-index pin and default policies."""
    artifact = Arm64DebianArtifact.model_validate(
        {
            k: candidate[k]
            for k in ("package", "version", "architecture", "filename", "size_bytes", "sha256")
        }
    )
    members = deb_ar_members(path, candidate)
    control_body = None
    native = []

    def policy(name, inspection):
        nonlocal control_body
        raw = bytes(inspection.prefix)
        if prefix == "control.tar" and name == "control":
            if inspection.offset > 65536:
                raise ValueError("ARM64_DEB_CONTROL_LIMIT")
            control_body = raw
        if raw.startswith(b"\x7fELF"):
            if (
                len(raw) < 64
                or raw[:6] != b"\x7fELF\x02\x01"
                or struct.unpack_from("<H", raw, 18)[0] != 183
                or artifact.architecture != "arm64"
            ):
                raise ValueError("ARM64_DEB_ELF_ARCHITECTURE:" + name)
            elf = inspection.result()["elf"]
            # No OpenCV/Pillow exception applies to a system DEB.
            if elf.get("status") == "UNKNOWN_MALFORMED_OR_DYNAMIC_CONTRACT":
                raise ValueError("ARM64_DEB_ELF_POLICY:" + name + ":" + elf.get("reason", ""))
            if str(elf.get("status", "UNKNOWN")).startswith("UNKNOWN"):
                raise ValueError("ARM64_DEB_ELF_DYNAMIC_UNVERIFIED:" + name)
            if elf.get("rpath") or elf.get("runpath"):
                if runpath_approval is None or rootfs_entries is None:
                    raise ValueError("ARM64_SYSTEM_DEB_RPATH_APPROVAL_REQUIRED:" + name)
                from adaptive_agent_harness.porting.arm64_rpath import accept_llvm_runpath

                elf = accept_llvm_runpath(
                    artifact.sha256,
                    name,
                    inspection.hash.hexdigest(),
                    elf,
                    rootfs_entries,
                    runpath_approval,
                )
            native.append(
                {
                    "path": name,
                    "sha256": inspection.hash.hexdigest(),
                    "machine": 183,
                    "dynamic": elf,
                    "symbol_versions": "UNKNOWN_REQUIRES_FULL_SYMBOL_INSPECTION",
                }
            )
        else:
            # Stream hashes cover all bytes. Text is scanned only when fully retained;
            # unknown oversized text cannot silently pass the content policy.
            text = b"\0" not in raw
            if text and inspection.offset > len(raw):
                raise ValueError("ARM64_DEB_TEXT_CONTENT_LIMIT:" + name)
            if text:
                reject_packaging_content(name, raw)
        return {"content_policy": "PASS_STATIC_TEXT_OR_NON_TEXT_BINARY"}

    inventories = {}
    for prefix, limit in (("control.tar", 8 * 1024**2), ("data.tar", MAX_EXPANDED)):
        names = [
            name
            for name in members
            if name in {prefix, prefix + ".gz", prefix + ".xz", prefix + ".zst"}
        ]
        if len(names) != 1:
            raise ValueError("ARM64_DEB_TAR_REQUIRED")
        member_name = names[0]
        source = io.BytesIO(members[member_name])
        expanded = (
            host_deb_tar(path, prefix)
            if member_name.endswith(".zst")
            else lzma.LZMAFile(source)
            if member_name.endswith(".xz")
            else gzip.GzipFile(fileobj=source)
            if member_name.endswith(".gz")
            else source
        )
        with expanded as stream:
            changes = inspect_tar(
                LimitedReader(stream, check, limit),
                file_policy=policy,
                file_prefix_limit=64 * 1024**2,
            )
        names = [n for n, _ in changes]
        if len(set(names)) != len(names):
            raise ValueError("ARM64_DEB_DUPLICATE_PATH")
        for name, item in changes:
            if any(part.startswith(".wh.") for part in Path(name).parts):
                raise ValueError("ARM64_DEB_WHITEOUT_FORBIDDEN")
            if item["kind"] in {"regular", "directory"} and (
                item["mode"] & 0o6022 or item["uid"] != 0 or item["gid"] != 0
            ):
                raise ValueError("ARM64_DEB_UNSAFE_PERMISSIONS:" + name)
        inventories[prefix] = dict(changes)
    rows = parse_deb822(control_body or b"")
    if len(rows) != 1:
        raise ValueError("ARM64_DEB_CONTROL_REQUIRED")
    control = rows[0]
    for key, field in (
        ("Package", "package"),
        ("Version", "version"),
        ("Architecture", "architecture"),
    ):
        if control.get(key) != candidate[field]:
            raise ValueError("ARM64_DEB_CONTROL_MISMATCH:" + key)
    for key in ("Depends", "Pre-Depends", "Conflicts", "Breaks"):
        if " ".join(control.get(key, "").split()) != " ".join(candidate.get(key, "").split()):
            raise ValueError("ARM64_DEB_RELATION_MISMATCH:" + key)
    deb_ar_members(path, candidate)  # Recheck original bytes after static readers finish.
    return {
        "package": artifact.package,
        "artifact_sha256": artifact.sha256,
        "artifact_bytes": artifact.size_bytes,
        "control": control,
        "files": inventories["data.tar"],
        "control_files": inventories["control.tar"],
        "native_files": native,
        "content_policy": "PASS_STATIC",
        "maintainer_scripts_executed": False,
        "installed": False,
        "symbol_closure": "UNKNOWN",
        "runtime_verified": False,
    }


def merge_system_files(base: dict, packages: list[dict]) -> dict:
    """Reject file replacement/alias tricks; combine directory entries as data."""
    result = dict(base)
    shared = []
    for package in packages:
        changes = []
        for name, item in package["files"].items():
            old = result.get(name)
            if old and old["kind"] == item["kind"] == "directory":
                continue
            if old:
                keys = ("kind", "sha256", "size", "mode", "uid", "gid", "target")
                if any(old.get(k) != item.get(k) for k in keys):
                    raise ValueError("ARM64_DEB_FILE_CONFLICT:" + name)
                shared.append({"path": name, "package": package["package"]})
                continue
            changes.append((name, item))
        result = apply_layer(result, changes)
    return {
        "entries": result,
        "shared_identical": shared,
        "file_conflicts": [],
        "rootfs_extracted": False,
        "dependency_lock_verified": False,
        "runtime_verified": False,
    }
