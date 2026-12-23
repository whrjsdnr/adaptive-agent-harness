"""Virtual OCI layer application: no extraction, chown, namespace or payload execution."""

import gzip
import hashlib
import os
import posixpath
import re
import resource
import stat
import struct
import subprocess
import tarfile
import tempfile
from pathlib import Path

from adaptive_agent_harness.porting.local_oci import verify_archive_identity
from adaptive_agent_harness.porting.px4_runtime_bundle import (
    parse_runtime_dynamic,
    resolve_image_file,
)


def shared_object_filename(name: str) -> bool:
    """Name hint only. ELF magic remains authoritative; .solver.js is not .so."""
    return re.search(r"\.so(?:\.[0-9]+)*$", Path(name).name) is not None


def image_path(raw: str) -> str:
    if "\x00" in raw or ".." in Path(raw).parts or raw.startswith("/"):
        raise ValueError("ROOTFS_MEMBER_PATH_ESCAPE")
    return posixpath.normpath(raw).removeprefix("./").rstrip("/")


def elf_dynamic_fields(prefix: bytes, dynamic: bytes, *, external_strings=None) -> dict:
    """Decode bounded raw fields; this function grants no search-path acceptance."""
    if prefix[:6] != b"\x7fELF\x02\x01":
        return {"status": "UNKNOWN_ELF_CLASS"}
    machine = struct.unpack_from("<H", prefix, 18)[0]
    phoff = struct.unpack_from("<Q", prefix, 32)[0]
    size, count = struct.unpack_from("<HH", prefix, 54)
    if size != 56 or count > 128 or phoff + count * size > len(prefix):
        return {"status": "UNKNOWN_PROGRAM_HEADER_LIMIT", "machine": machine}
    headers = [struct.unpack_from("<IIQQQQQQ", prefix, phoff + n * size) for n in range(count)]
    if not dynamic:
        return {"status": "NO_DYNAMIC", "machine": machine}
    tags = {}
    for off in range(0, len(dynamic) - 15, 16):
        tag, value = struct.unpack_from("<qQ", dynamic, off)
        if tag == 0:
            break
        tags.setdefault(tag, []).append(value)
    else:
        raise ValueError("ROOTFS_ELF_DYNAMIC_UNTERMINATED")
    addr, length = tags.get(5, [None])[0], tags.get(10, [None])[0]
    if addr is None or length is None:
        return {"status": "UNKNOWN_DYNAMIC_STRINGS", "machine": machine}
    position = next(
        (
            h[2] + addr - h[3]
            for h in headers
            if h[0] == 1 and h[3] <= addr and addr + length <= h[3] + h[5]
        ),
        None,
    )
    if position is None or (position + length > len(prefix) and external_strings is None):
        return {
            "status": "UNKNOWN_STRING_PREFIX_LIMIT",
            "machine": machine,
            "string_table_offset": position,
            "string_table_bytes": length,
        }
    if external_strings is not None:
        offset, strings = external_strings
        if offset != position or len(strings) != length or length > 1024**2:
            raise ValueError("ROOTFS_EXTERNAL_STRING_RANGE")
    else:
        strings = prefix[position : position + length]

    def string(index):
        end = strings.find(b"\0", index)
        if index >= len(strings) or end < 0:
            raise ValueError("ROOTFS_ELF_STRING_RANGE")
        return strings[index:end].decode("utf-8", errors="strict")

    text = "\n".join(
        f"({name}) [{string(v)}]"
        for tag, name in [(1, "NEEDED"), (14, "SONAME"), (15, "RPATH"), (29, "RUNPATH")]
        for v in tags.get(tag, [])
    )
    interp = next(
        (
            prefix[h[2] : h[2] + h[5]].rstrip(b"\0").decode()
            for h in headers
            if h[0] == 3 and h[2] + h[5] <= len(prefix)
        ),
        None,
    )
    return {
        "status": "RAW_DYNAMIC_FIELDS_ONLY",
        "machine": machine,
        "interpreter": interp,
        "dynamic_text": text,
    }


def elf_dynamic(prefix: bytes, dynamic: bytes, *, external_strings=None) -> dict:
    """Decode fields and enforce the unchanged default dynamic-path contract."""
    fields = elf_dynamic_fields(prefix, dynamic, external_strings=external_strings)
    if fields["status"] != "RAW_DYNAMIC_FIELDS_ONLY":
        return fields
    text = fields.pop("dynamic_text")
    return {**fields, "status": "STATIC_PARSED", **parse_runtime_dynamic(text)}


class FileInspection:
    """Hash every byte, retain at most4MiB prefix +1MiB dynamic segment per file."""

    def __init__(self, prefix_limit=4 * 1024**2):
        if prefix_limit not in {4 * 1024**2, 64 * 1024**2}:
            raise ValueError("ELF_PREFIX_LIMIT")
        self.prefix_limit = prefix_limit
        self.hash = hashlib.sha256()
        self.prefix = bytearray()
        self.dynamic = bytearray()
        self.dynamic_range = None
        self.offset = 0

    def consume(self, raw):
        self.hash.update(raw)
        if len(self.prefix) < self.prefix_limit:
            self.prefix.extend(raw[: self.prefix_limit - len(self.prefix)])
        if (
            self.dynamic_range is None
            and self.prefix[:6] == b"\x7fELF\x02\x01"
            and len(self.prefix) >= 64
        ):
            off = struct.unpack_from("<Q", self.prefix, 32)[0]
            size, count = struct.unpack_from("<HH", self.prefix, 54)
            if size == 56 and count <= 128 and off + size * count <= len(self.prefix):
                for n in range(count):
                    h = struct.unpack_from("<IIQQQQQQ", self.prefix, off + n * size)
                    if h[0] == 2 and h[5] <= 1024**2:
                        self.dynamic_range = (h[2], h[2] + h[5])
        if self.dynamic_range:
            left, right = self.dynamic_range
            lo, hi = max(left, self.offset), min(right, self.offset + len(raw))
            if hi > lo:
                self.dynamic.extend(raw[lo - self.offset : hi - self.offset])
        self.offset += len(raw)

    def result(self):
        result = {"sha256": self.hash.hexdigest(), "size": self.offset}
        if self.prefix[:4] == b"\x7fELF":
            try:
                result["elf"] = elf_dynamic(bytes(self.prefix), bytes(self.dynamic))
            except (ValueError, struct.error, UnicodeError) as exc:
                result["elf"] = {
                    "status": "UNKNOWN_MALFORMED_OR_DYNAMIC_CONTRACT",
                    "reason": str(exc),
                }
        return result


def apply_layer(lower: dict, changes: list[tuple[str, dict]]) -> dict:
    """Whiteouts affect lower entries only; hardlinks capture inode content now."""
    result = dict(lower)
    for name, _item in changes:
        parent, base = posixpath.split(name)
        if base == ".wh..wh..opq":
            prefix = parent + "/" if parent else ""
            result = {p: v for p, v in result.items() if not p.startswith(prefix) or p == parent}
        elif base.startswith(".wh."):
            target = posixpath.join(parent, base[4:])
            result = {
                p: v for p, v in result.items() if p != target and not p.startswith(target + "/")
            }
    pending = []
    for name, item in changes:
        if posixpath.basename(name).startswith(".wh."):
            continue
        # Never follow an image symlink into a host path. Prefix aliases remain
        # explicit UNKNOWN rather than silently assigning wrong effective files.
        parts = name.split("/")
        for n in range(1, len(parts)):
            parent = "/".join(parts[:n])
            if result.get(parent, {}).get("kind") in {"symlink", "hardlink"}:
                raise ValueError("ROOTFS_PARENT_ALIAS_REQUIRES_RESOLUTION:" + name)
            result.setdefault(parent, {"kind": "directory", "implicit": True})
        if item["kind"] != "directory" and result.get(name, {}).get("kind") == "directory":
            result = {p: v for p, v in result.items() if not p.startswith(name + "/")}
        if item["kind"] == "hardlink":
            try:
                target = resolve_image_file(result, "/" + item["target"])
                inode = result[target]
                if any(inode.get(k) != item.get(k) for k in ["mode", "uid", "gid"]):
                    raise ValueError("ROOTFS_HARDLINK_METADATA_MISMATCH")
                result[name] = {**inode, "hardlink_source": target}
            except ValueError as exc:
                if "FILE_MISSING" not in str(exc):
                    raise
                pending.append((name, item))
        else:
            result[name] = item
    for name, item in pending:
        target = resolve_image_file(result, "/" + item["target"])
        inode = result[target]
        if any(inode.get(k) != item.get(k) for k in ["mode", "uid", "gid"]):
            raise ValueError("ROOTFS_HARDLINK_METADATA_MISMATCH")
        result[name] = {**inode, "hardlink_source": target}
    return result


def inspect_archive_rootfs(
    proof: dict, io_control, *, maximum_entries=200000, maximum_bytes=12 * 1024**3
) -> dict:
    """Sequential compressed-layer hashes + full uncompressed DiffIDs + virtual files."""
    entries = {}
    layers = []
    captured = {}
    total = 0
    archive = Path(proof["archive"])
    with os.fdopen(os.open(archive, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        verify_archive_identity(stream, proof)
        for index, layer in enumerate(proof["manifest"]["layers"]):
            loc = proof["blob_ranges"][layer["digest"][7:]]
            if loc["size"] != layer["size"]:
                raise ValueError("ROOTFS_COMPRESSED_SIZE")
            stream.seek(loc["offset"])
            compressed = hashlib.sha256()
            diff = hashlib.sha256()
            left = loc["size"]
            expanded = 0

            class Compressed:
                def read(self, amount=-1, _digest=compressed):
                    nonlocal left
                    amount = left if amount < 0 else min(left, amount)
                    raw = stream.read(min(amount, 1024**2))
                    left -= len(raw)
                    _digest.update(raw)
                    io_control.advance(len(raw))
                    io_control.release_read_cache(stream, stream.tell() - len(raw), len(raw))
                    return raw

            class Expanded:
                def read(self, amount=-1, _digest=diff):
                    nonlocal expanded, total
                    io_control.check()
                    raw = gz.read(amount)
                    _digest.update(raw)
                    expanded += len(raw)
                    total += len(raw)
                    if total > maximum_bytes:
                        raise ValueError("ROOTFS_EXPANSION_LIMIT")
                    return raw

            changes = []
            with (
                io_control.phase("ROOTFS_LAYER_" + str(index)),
                gzip.GzipFile(fileobj=Compressed()) as gz,
            ):
                reader = Expanded()
                with tarfile.open(fileobj=reader, mode="r|") as tar:
                    for member in tar:
                        name = image_path(member.name)
                        if name == ".":
                            name = ""
                        item = {
                            "kind": "directory"
                            if member.isdir()
                            else "regular"
                            if member.isfile()
                            else "symlink"
                            if member.issym()
                            else "hardlink"
                            if member.islnk()
                            else "special",
                            "mode": member.mode,
                            "uid": member.uid,
                            "gid": member.gid,
                            "layer": index,
                            "mtime": member.mtime,
                            "pax_headers": member.pax_headers,
                            "devmajor": member.devmajor,
                            "devminor": member.devminor,
                        }
                        if member.islnk():
                            item["target"] = image_path(member.linkname)
                        if member.issym():
                            item["target"] = member.linkname
                            target = posixpath.normpath(
                                posixpath.join(posixpath.dirname(name), member.linkname)
                            )
                            if (
                                "\x00" in member.linkname
                                or target == ".."
                                or target.startswith("../")
                            ):
                                raise ValueError("ROOTFS_SYMLINK_ESCAPE")
                        if member.isfile():
                            check = FileInspection()
                            data = tar.extractfile(member)
                            keep = bytearray()
                            for raw in iter(lambda data=data: data.read(1024**2), b""):
                                check.consume(raw)
                                if name == "var/lib/dpkg/status":
                                    if len(keep) + len(raw) > 16 * 1024**2:
                                        raise ValueError("ROOTFS_STATUS_LIMIT")
                                    keep.extend(raw)
                            item.update(check.result())
                            if name == "var/lib/dpkg/status":
                                captured[name] = keep.decode()
                        changes.append((name, item))
                        tar.members.clear()
                        if len(changes) > maximum_entries:
                            raise ValueError("ROOTFS_ENTRY_LIMIT")
                while reader.read(1024**2):
                    pass
            if (
                left
                or compressed.hexdigest() != layer["digest"][7:]
                or "sha256:" + diff.hexdigest() != proof["rootfs_diff_ids"][index]
            ):
                raise ValueError("ROOTFS_LAYER_DIGEST_OR_DIFFID")
            entries = apply_layer(entries, changes)
            if len(entries) > maximum_entries:
                raise ValueError("ROOTFS_ENTRY_LIMIT")
            layers.append(
                {
                    "index": index,
                    "compressed_digest": layer["digest"],
                    "DiffID": "sha256:" + diff.hexdigest(),
                    "expanded_bytes": expanded,
                    "members": len(changes),
                }
            )
        verify_archive_identity(stream, proof)
    return {
        "scope": "VIRTUAL_ROOTFS_NOT_EXTRACTED_OR_EXECUTED",
        "layers": layers,
        "entries": entries,
        "captured": captured,
        "expanded_bytes": total,
        "archive_unchanged": True,
    }


def static_dependency_closure(entries, starts, library_dirs, *, machine=62):
    if machine not in {62, 183}:
        raise ValueError("ROOTFS_CLOSURE_TARGET_MACHINE_UNSUPPORTED")
    triplet = "aarch64-linux-gnu" if machine == 183 else "x86_64-linux-gnu"
    pending = list(starts)
    visited = {}
    missing = []
    unknown = []
    while pending:
        path = pending.pop()
        try:
            path = resolve_image_file(entries, path)
        except ValueError as exc:
            missing.append(str(exc))
            continue
        if path in visited:
            continue
        row = entries[path]
        elf = row.get("elf", {})
        visited[path] = row.get("sha256")
        if elf.get("status") != "STATIC_PARSED" or elf.get("machine") != machine:
            unknown.append(path)
            continue
        if elf.get("interpreter"):
            pending.append(elf["interpreter"])
        origin = "/" + posixpath.dirname(path)
        paths = [
            part.replace("$ORIGIN", origin)
            for group in elf.get("rpath", []) + elf.get("runpath", [])
            for part in group.split(":")
        ]
        before = paths if elf.get("rpath") and not elf.get("runpath") else []
        after = paths if elf.get("runpath") else []
        for needed in elf["needed"]:
            found = None
            for directory in [
                *before,
                *library_dirs,
                *after,
                "/lib/" + triplet,
                "/usr/lib/" + triplet,
                "/lib64",
                "/usr/lib64",
                "/lib",
                "/usr/lib",
            ]:
                try:
                    found = resolve_image_file(entries, directory + "/" + needed)
                    break
                except ValueError:
                    continue
            if found is None:
                missing.append(path + ":" + needed)
            else:
                pending.append("/" + found)
    return {
        "files": visited,
        "missing": missing,
        "unknown": unknown,
        "static_paths_resolved": not missing and not unknown,
        "symbol_versions_or_runtime_loading": "NOT_VERIFIED",
    }


def assess_native_dependency_graph(consumers, providers, *, machine=62, roots=None):
    """Generic exact-name/version catalog evaluation, never Loader path approval.

    The caller supplies already inspected rows. Only declared consumer dependency
    lists are traversed; dependencies of provider-only rows remain unproved.
    SONAME/basename candidates do not establish actual search order or symbols.
    """
    if machine not in {62, 183} or len(consumers) > 4096 or len(providers) > 8192:
        raise ValueError("NATIVE_CATALOG_INPUT_LIMIT")
    if sum(len(r.get("needed", ())) for r in consumers) > 32768:
        raise ValueError("NATIVE_CATALOG_EDGE_LIMIT")
    if roots is not None and not roots and consumers:
        raise ValueError("NATIVE_CATALOG_ROOT_REQUIRED")
    if (
        sum(len(v) for row in consumers for v in row.get("version_requirements", {}).values())
        > 65536
    ):
        raise ValueError("NATIVE_CATALOG_VERSION_LIMIT")
    index, catalog = {}, {}
    for row in (*consumers, *providers):
        path = row["path"]
        if (
            any(ord(c) < 32 or ord(c) == 127 for c in path)
            or "\x00" in path
            or "\\" in path
            or ".." in Path(path).parts
            or posixpath.normpath(path) != path
        ):
            raise ValueError("NATIVE_CATALOG_PATH")
        if not isinstance(row.get("sha256"), str) or not re.fullmatch(
            "[a-f0-9]{64}", row["sha256"]
        ):
            raise ValueError("NATIVE_CATALOG_SHA")
        if path in index and index[path]["sha256"] != row["sha256"]:
            raise ValueError("NATIVE_CATALOG_CONFLICT")
        if row.get("machine") is not None and type(row["machine"]) is not int:
            raise ValueError("NATIVE_CATALOG_MACHINE")
        index[path] = row
    declared = {row["path"] for row in consumers}
    for path, row in index.items():
        sonames = row.get("soname") or ()
        if isinstance(sonames, str):
            sonames = (sonames,)
        if len(sonames) > 1:
            raise ValueError("NATIVE_CATALOG_SONAME_COUNT")
        names = [posixpath.basename(path), *sonames]
        for name in set(names):
            if not name or "/" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ValueError("NATIVE_CATALOG_SONAME")
            catalog.setdefault(name, []).append(row)
    pending = list(declared if roots is None else roots)
    if not set(pending) <= declared:
        raise ValueError("NATIVE_CATALOG_ROOT_UNKNOWN")
    visited, edges, version_checks = set(), [], []
    while pending:
        path = pending.pop()
        if path in visited:
            continue
        visited.add(path)
        row = index[path]
        for name in row.get("needed", ()):
            if not name or "/" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ValueError("NATIVE_CATALOG_NEEDED")
            candidates = [p for p in catalog.get(name, ()) if p.get("machine") == machine]
            if len(candidates) > 64:
                raise ValueError("NATIVE_CATALOG_PROVIDER_LIMIT")
            edge = {
                "consumer": path,
                "needed": name,
                "candidates": [{"path": p["path"], "sha256": p["sha256"]} for p in candidates],
                "status": "CANDIDATES_ONLY"
                if candidates
                else "ARCHITECTURE_MISMATCH"
                if catalog.get(name)
                else "NO_PROVIDER",
                "loader_verified": False,
            }
            edges.append(edge)
            pending.extend(p["path"] for p in candidates if p["path"] in declared)
            for required in row.get("version_requirements", {}).get(name, ()):
                matching = [
                    p["path"] for p in candidates if required in p.get("version_definitions", ())
                ]
                version_checks.append(
                    {
                        "consumer": path,
                        "needed": name,
                        "version": required,
                        "matching_candidates": matching,
                        "status": "VERSION_CANDIDATES_ONLY" if matching else "UNRESOLVED",
                    }
                )
        for name, versions in row.get("version_requirements", {}).items():
            if name not in row.get("needed", ()):
                version_checks.extend(
                    {
                        "consumer": path,
                        "needed": name,
                        "version": version,
                        "matching_candidates": [],
                        "status": "UNRESOLVED",
                    }
                    for version in versions
                )
    return {
        "consumer_dependencies_unknown": sorted(p for p in visited if "needed" not in index[p]),
        "consumer_version_information_unknown": sorted(
            p for p in visited if "version_requirements" not in index[p]
        ),
        "consumer_architecture_mismatches": sorted(
            p for p in visited if index[p].get("machine") not in (None, machine)
        ),
        "consumer_architecture_unknown": sorted(
            p for p in visited if index[p].get("machine") is None
        ),
        "scope": "DECLARED_CONSUMERS_AND_EXACT_CATALOG_ONLY_NOT_RUNTIME_OR_FEATURE_EQUIVALENCE",
        "selected_consumers": sorted(visited),
        "edges": edges,
        "version_checks": version_checks,
        "missing_sonames": sorted({r["needed"] for r in edges if r["status"] == "NO_PROVIDER"}),
        "architecture_mismatches": [r for r in edges if r["status"] == "ARCHITECTURE_MISMATCH"],
        "unresolved_versions": [r for r in version_checks if r["status"] == "UNRESOLVED"],
        "provider_dependencies_not_evaluated": sorted(
            {p["path"] for r in edges for p in r["candidates"] if p["path"] not in declared}
        ),
        "unversioned_symbols_verified": False,
        "search_order_verified": False,
        "runtime_verified": False,
        "policy_exception": False,
    }


ELF_DIAGNOSTIC_MAX_BYTES = 2 * 1024**3
ELF_DIAGNOSTIC_MAX_REPORT_BYTES = 64 * 1024**2


def parse_readelf_fields(text):
    from adaptive_agent_harness.porting.arm64_debs import parse_readelf_symbols

    machine = re.search(r"^\s*Machine:\s*(.+)$", text, re.M)
    if machine is None:
        raise ValueError("READELF_MACHINE_MISSING")
    fields = {
        key: re.findall(r"\(" + key + r"\).*?\[([^\]]*)\]", text)
        for key in ("NEEDED", "SONAME", "RPATH", "RUNPATH")
    }
    versions = parse_readelf_symbols(text)
    return {
        "machine": machine[1].strip(),
        "needed": fields["NEEDED"],
        "soname": fields["SONAME"],
        "rpath": [p for v in fields["RPATH"] for p in v.split(":")],
        "runpath": [p for v in fields["RUNPATH"] for p in v.split(":")],
        "version_requirements": versions["version_requirements"],
        "version_definitions": versions["version_definitions"],
        "cpu_properties": [
            line.strip()
            for line in text.splitlines()
            if "ISA needed:" in line or "feature:" in line
        ],
        "runtime_loading_verified": False,
    }


def _readelf_limits():
    resource.setrlimit(
        resource.RLIMIT_FSIZE, (ELF_DIAGNOSTIC_MAX_REPORT_BYTES, ELF_DIAGNOSTIC_MAX_REPORT_BYTES)
    )
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))


def inspect_native_diagnostic(stream, expected_bytes, expected_sha256, scratch):
    """One non-executable inert ELF copy for host binutils; removed even on failure."""
    if not 0 < expected_bytes <= ELF_DIAGNOSTIC_MAX_BYTES:
        raise ValueError("ELF_DIAGNOSTIC_SIZE_LIMIT")
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    scratch = Path(scratch).absolute()
    no_symlink_ancestors(scratch)
    identity = scratch.lstat()
    if (
        not stat.S_ISDIR(identity.st_mode)
        or identity.st_uid != os.getuid()
        or stat.S_IMODE(identity.st_mode) != 0o700
    ):
        raise ValueError("ELF_DIAGNOSTIC_PRIVATE_SCRATCH_REQUIRED")
    with tempfile.TemporaryDirectory(prefix="readelf-", dir=scratch) as temporary:
        path = Path(temporary) / "inert-elf.bin"
        digest, total = hashlib.sha256(), 0
        with path.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            while raw := stream.read(1024**2):
                total += len(raw)
                if total > expected_bytes:
                    raise ValueError("ELF_DIAGNOSTIC_SIZE_CHANGED")
                digest.update(raw)
                output.write(raw)
        if total != expected_bytes or digest.hexdigest() != expected_sha256:
            raise ValueError("ELF_DIAGNOSTIC_HASH_CHANGED")
        with (Path(temporary) / "report.txt").open("w+b") as output:
            process = subprocess.run(
                ["/usr/bin/readelf", "-h", "-d", "-V", "-n", "--wide", str(path)],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.PIPE,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                timeout=40,
                preexec_fn=_readelf_limits,
                check=False,
            )
            if output.tell() > ELF_DIAGNOSTIC_MAX_REPORT_BYTES:
                raise ValueError("ELF_DIAGNOSTIC_REPORT_LIMIT")
            output.seek(0)
            text = output.read().decode("utf-8", errors="replace")
        if process.returncode != 0:
            return {
                "status": "UNKNOWN_READELF_FAILED",
                "exit_code": process.returncode,
                "sha256": digest.hexdigest(),
            }
        fields = parse_readelf_fields(text)
        try:
            parse_runtime_dynamic(text)
            decision = "DEFAULT_DYNAMIC_POLICY_PASS"
        except ValueError as exc:
            decision = "BLOCKED_DYNAMIC_POLICY:" + str(exc)
        return {
            "status": "STATIC_FIELDS_PARSED_NO_LOADING",
            "sha256": digest.hexdigest(),
            "size": total,
            **fields,
            "default_dynamic_policy": decision,
            "policy_exception": False,
        }
