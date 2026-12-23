"""Virtual ARM64 environment binding, without filesystem staging or authorization."""

import copy
import io
import posixpath
import tokenize
from pathlib import PurePosixPath

from adaptive_agent_harness.porting.px4_runtime_bundle import resolve_image_file
from adaptive_agent_harness.porting.wheel_review import credential_match_context


def exact_docstring_matches(body: bytes, matches: list[dict]) -> list[dict]:
    """Match character offsets inside actual docstring tokens, not line numbers."""
    text = body.decode("utf-8")
    lines = text.splitlines(keepends=True)
    starts, total = [], 0
    for line in lines:
        starts.append(total)
        total += len(line)

    context = credential_match_context(body)
    doc_matches = {
        (m.get("start"), m.get("end"))
        for m in context["matches"]
        if m["context"] == "DOCSTRING_LITERAL"
    }
    tokens = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type != tokenize.STRING:
            continue
        start = starts[token.start[0] - 1] + token.start[1]
        end = starts[token.end[0] - 1] + token.end[1]
        tokens.append((start, end))
    return [
        {
            "start": m["start"],
            "end": m["end"],
            "inside_docstring_token": (m["start"], m["end"]) in doc_matches
            and any(a <= m["start"] < m["end"] <= b for a, b in tokens),
        }
        for m in matches
    ]


def join_virtual_rootfs(system_entries: dict, payload: dict, packages: list[dict]) -> dict:
    """Combine immutable inventories; directories/modes are a plan, not a mount."""
    entries = copy.deepcopy(system_entries)
    added = []
    for path, item in sorted(payload.items()):
        pure = PurePosixPath(path)
        if pure.is_absolute() or ".." in pure.parts or str(pure) != path or "\\" in path:
            raise ValueError("ARM64_ROOTFS_PAYLOAD_PATH")
        for parent in reversed(pure.parents):
            name = str(parent)
            if name == ".":
                continue
            if name in entries and entries[name]["kind"] != "directory":
                raise ValueError("ARM64_ROOTFS_PARENT_ALIAS:" + name)
            entries.setdefault(
                name,
                {
                    "kind": "directory",
                    "mode": 0o555,
                    "uid": 0,
                    "gid": 0,
                    "origin": "PLANNED_PAYLOAD_DIRECTORY",
                },
            )
        if path in entries:
            raise ValueError("ARM64_ROOTFS_FILE_CONFLICT:" + path)
        entries[path] = {
            "kind": "regular",
            "mode": 0o444,
            "uid": 0,
            "gid": 0,
            "sha256": item["sha256"],
            "size": item["bytes"],
            "origin": item["package"],
            "source_archive": item["source_archive"],
            "source_member": item["source_member"],
        }
        added.append(path)
    for package in packages:
        for native in package["native_files"]:
            path = "opt/vision-runtime/" + native["path"]
            row = entries.get(path, {})
            if row.get("sha256") != native["sha256"] or native["elf"].get("machine") != 183:
                raise ValueError("ARM64_ROOTFS_NATIVE_IDENTITY:" + path)
            row["elf"] = native["elf"]
    if "usr/lib/lib" in entries:
        raise ValueError("ARM64_LLVM_ABSENT_DIRECTORY_CHANGED")
    return {
        "entries": entries,
        "added_files": len(added),
        "materialized": False,
        "file_conflicts": [],
        "runtime_verified": False,
    }


def virtual_native_suppliers(entries: dict, required_roots: tuple[str, ...] = ()) -> dict:
    """Catalog exact SONAME suppliers and planned direct search, never emulate ld.so."""
    suppliers = {}
    unparsed = []
    for path, row in entries.items():
        elf = row.get("elf", {})
        if row["kind"] == "regular" and elf.get("machine") == 183:
            if elf.get("status") != "STATIC_PARSED":
                unparsed.append({"path": path, "status": elf.get("status", "UNKNOWN")})
                continue
            name = elf.get("soname") or PurePosixPath(path).name
            suppliers.setdefault(name, []).append(path)
    edges, missing = [], []
    for path, row in sorted(entries.items()):
        elf = row.get("elf", {})
        if (
            row["kind"] != "regular"
            or elf.get("machine") != 183
            or elf.get("status") != "STATIC_PARSED"
        ):
            continue
        origin = posixpath.dirname(path)
        raw_paths = elf.get("rpath", []) + elf.get("runpath", [])
        if any(
            not value
            or (not value.startswith("/") and "$ORIGIN" not in value and "${ORIGIN}" not in value)
            for value in raw_paths
        ):
            raise ValueError("ARM64_VIRTUAL_CWD_SEARCH_PATH:" + path)
        explicit = [
            posixpath.normpath(
                value.replace("${ORIGIN}", origin).replace("$ORIGIN", origin)
            ).lstrip("/")
            for value in raw_paths
        ]
        if any(p.startswith("../") or "$" in p for p in explicit):
            raise ValueError("ARM64_VIRTUAL_SEARCH_PATH_ESCAPE:" + path)
        for needed in elf.get("needed", []):
            candidates = suppliers.get(needed, [])
            planned = []
            for directory in explicit + ["usr/lib/aarch64-linux-gnu", "lib/aarch64-linux-gnu"]:
                try:
                    resolved = resolve_image_file(entries, "/" + directory + "/" + needed)
                except ValueError:
                    continue
                if resolved in candidates:
                    planned.append(resolved)
            edge = {
                "consumer": path,
                "needed": needed,
                "catalog_candidates": candidates,
                "planned_direct_search_candidates": sorted(set(planned)),
                "search_inheritance_and_symbol_binding": "NOT_EXECUTED",
            }
            edges.append(edge)
            if not candidates:
                missing.append(edge)
    reachable = set(required_roots)
    if not reachable <= entries.keys():
        raise ValueError("ARM64_REQUIRED_NATIVE_ROOT_MISSING")
    while True:
        before = len(reachable)
        for edge in edges:
            if edge["consumer"] in reachable:
                reachable.update(edge["catalog_candidates"])
        if len(reachable) == before:
            break
    return {
        "edges": edges,
        "missing_catalog_suppliers": missing,
        "required_roots": list(required_roots),
        "required_reachable_native_paths": sorted(reachable),
        "required_missing_suppliers": [e for e in missing if e["consumer"] in reachable],
        "unparsed_native_objects": unparsed,
        "required_unparsed_native_objects": [e for e in unparsed if e["path"] in reachable],
        "outside_required_scope_missing_suppliers": [
            e for e in missing if e["consumer"] not in reachable
        ],
        "runtime_loader_verified": False,
        "native_objects": sum(
            row.get("elf", {}).get("machine") == 183
            and row.get("elf", {}).get("status") == "STATIC_PARSED"
            for row in entries.values()
            if row["kind"] == "regular"
        ),
    }
