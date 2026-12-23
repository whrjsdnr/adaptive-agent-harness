"""R14B offline signed-archive/symbol analysis and exact static-only review.

Only installed host archive/readelf tools run. No guest loader, installation,
network, Docker, image assembly or old session activation is implemented here.
"""

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from scripts import arm64_system_debs as acquisition
from scripts import vision_dependency_metadata as session

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.arm64_debs import compare_native_symbols, parse_readelf_symbols
from adaptive_agent_harness.porting.arm64_rpath import (
    LLVM_DEB_SHA,
    LLVM_ELF_SHA,
    LLVM_MEMBER,
    llvm_runpath_subject,
)
from adaptive_agent_harness.porting.foundation_artifacts import LimitedReader, host_deb_tar
from adaptive_agent_harness.porting.oci_rootfs import image_path
from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
from adaptive_agent_harness.runtime.managed import implementation_hash

R14 = Path("artifacts/phase17-r14-arm64-system-20261030")
ORIGINAL = R14 / "prepared-final/execution"
POST = R14 / "post-live-diagnostics"
BASE_ROOT = acquisition.BASE.parent
OPERATION = "ARM64_EXACT_LLVM_VIRTUAL_STATIC_REUSE_41_NO_NETWORK_V1"


def read_json(path):
    return json.loads(path.read_bytes())


def inspect_symbols(stream, entry, output: Path):
    """Anonymous inert bytes, explicit host parser, bounded output and lifetime."""
    started = time.monotonic()
    with tempfile.TemporaryFile(dir=output) as native, tempfile.TemporaryFile(dir=output) as stdout:
        digest, total = hashlib.sha256(), 0
        while raw := stream.read(1024**2):
            total += len(raw)
            if total > 256 * 1024**2:
                raise ValueError("ARM64_SYMBOL_NATIVE_LIMIT")
            native.write(raw)
            digest.update(raw)
        if digest.hexdigest() != entry["sha256"] or total != entry["size"]:
            raise ValueError("ARM64_SYMBOL_NATIVE_SHA_SIZE")
        native.flush()
        native.seek(0)
        child = subprocess.run(
            [
                "/usr/bin/readelf",
                "--wide",
                "--version-info",
                "--dyn-syms",
                f"/proc/self/fd/{native.fileno()}",
            ],
            pass_fds=(native.fileno(),),
            cwd=output,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=120,
            check=False,
        )
        size = stdout.tell()
        if child.returncode != 0 or child.stderr or size > 128 * 1024**2:
            raise ValueError("ARM64_HOST_SYMBOL_TOOL_FAILED_OR_LIMIT")
        stdout.seek(0)
        raw = stdout.read()
        fields = parse_readelf_symbols(raw.decode("utf-8", errors="strict"))
    result = {
        "file_sha256": entry["sha256"],
        "file_bytes": total,
        "tool_sha256": session.sha(Path("/usr/bin/readelf")),
        "argv": [
            "/usr/bin/readelf",
            "--wide",
            "--version-info",
            "--dyn-syms",
            "/proc/self/fd/<anonymous>",
        ],
        "exit_code": child.returncode,
        "stdout_sha256": hashlib.sha256(raw).hexdigest(),
        "stdout_bytes": size,
        "elapsed_seconds": time.monotonic() - started,
        "guest_execution": False,
        "anonymous_files_closed": True,
        **fields,
    }
    session.save(output, entry["sha256"] + ".json", result)
    return result


def native_closure(entries, roots):
    """SONAME candidate closure, deliberately separate from Loader search order."""
    providers = {}
    for path, entry in entries.items():
        if entry.get("kind") == "regular" and entry.get("elf", {}).get("soname"):
            providers.setdefault(entry["elf"]["soname"], []).append(path)
    todo, selected, edges, blockers = list(roots), set(), [], []
    while todo:
        path = todo.pop()
        if path in selected:
            continue
        selected.add(path)
        dynamic = entries[path].get("elf", {})
        if dynamic.get("status") not in {"STATIC_PARSED", "NO_DYNAMIC"}:
            blockers.append({"path": path, "reason": "DYNAMIC_UNKNOWN"})
            continue
        for needed in dynamic.get("needed", []):
            candidates = providers.get(needed, [])
            edges.append({"consumer": path, "needed": needed, "candidates": candidates})
            if len(candidates) == 1:
                todo.append(candidates[0])
            else:
                blockers.append(
                    {"path": path, "needed": needed, "reason": "PROVIDER_MISSING_OR_AMBIGUOUS"}
                )
    return selected, edges, blockers


def analyze(root: Path):
    root = root.absolute()
    if not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_RECOVERY_OUTPUT_SCOPE")
    session.no_symlink_ancestors(root)
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    symbols_root = root / "symbols"
    symbols_root.mkdir(mode=0o700)
    plan = acquisition.pinned_plan()
    session.save(root, "signed-metadata-recheck.json", acquisition.recheck_metadata(plan))
    session.save(
        root,
        "historical-restore.json",
        {
            "original": session.restore(ORIGINAL),
            "protective_supplement": verify_attempt_audit(POST / "post-static-audit.sqlite3", 3),
            "old_session_reactivated": False,
        },
    )
    inventory = read_json(ORIGINAL / "system-files-static.json")["entries"]
    llvm = read_json(POST / "llvm-static-supplement.json")
    dynamic = {
        k: llvm["dynamic"][k]
        for k in ("needed", "soname", "rpath", "runpath", "build_directory_paths")
    }
    dynamic.update(status="STATIC_PARSED", machine=183)
    inventory[LLVM_MEMBER] = {**inventory[LLVM_MEMBER], "elf": dynamic}
    subject = llvm_runpath_subject(LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA, dynamic, inventory)
    session.save(
        root, "rootfs-static-inventory.json", {"entries": inventory, "runtime_mounted": False}
    )
    session.save(root, "llvm-runpath-approval.pending.json", subject)
    reports, archive_rows, owners = [], [], {}
    for index, pin in enumerate(plan["artifacts"]):
        source = ORIGINAL / f"metadata-{index}.partial"
        raw, _ = session.read_regular(
            source.parent, source.name, 32 * 1024**2, reject_hardlinks=True
        )
        if len(raw) != pin["size_bytes"] or hashlib.sha256(raw).hexdigest() != pin["sha256"]:
            raise ValueError("ARM64_REUSED_ARCHIVE_CHANGED")
        report = read_json(ORIGINAL / f"deb-{index}-static.json")
        if any(
            report["control"][k] != pin[v]
            for k, v in (
                ("Package", "package"),
                ("Version", "version"),
                ("Architecture", "architecture"),
            )
        ):
            raise ValueError("ARM64_REUSED_CONTROL_CHANGED")
        reports.append(report)
        owners.update(
            {n: index for n in report["files"] if report["files"][n]["kind"] == "regular"}
        )
        archive_rows.append(
            {
                "index": index,
                **pin,
                "actual_sha256": hashlib.sha256(raw).hexdigest(),
                "re_downloaded": False,
            }
        )
    roots = {f["path"] for r in reports for f in r["native_files"]}
    selected, edges, blockers = native_closure(inventory, roots)
    symbol_proofs = {}
    for index in sorted({owners[p] for p in selected if p in owners}):
        with host_deb_tar(ORIGINAL / f"metadata-{index}.partial", "data.tar") as stream:
            with tarfile.open(
                fileobj=LimitedReader(stream, lambda: None, 512 * 1024**2), mode="r|"
            ) as archive:
                for member in archive:
                    name = image_path(member.name)
                    if name in selected and owners.get(name) == index:
                        with archive.extractfile(member) as body:
                            symbol_proofs[name] = inspect_symbols(
                                body, inventory[name], symbols_root
                            )
    base = read_json(acquisition.BASE)
    for layer in sorted({base["entries"][p]["layer"] for p in selected if p not in owners}):
        source = BASE_ROOT / f"layer-{layer}"
        base_review = read_json(BASE_ROOT.parent / "execution-approval-request.json")
        descriptor = base_review["scope"]["base"]["blobs"][layer + 1]
        if (
            session.sha(source) != descriptor["digest"][7:]
            or source.stat().st_size != descriptor["size_bytes"]
        ):
            raise ValueError("ARM64_BASE_LAYER_CHANGED")
        with gzip.open(source, "rb") as stream:
            with tarfile.open(fileobj=LimitedReader(stream, lambda: None), mode="r|") as archive:
                for member in archive:
                    name = image_path(member.name)
                    if (
                        name in selected
                        and name not in owners
                        and base["entries"][name]["layer"] == layer
                    ):
                        with archive.extractfile(member) as body:
                            symbol_proofs[name] = inspect_symbols(
                                body, inventory[name], symbols_root
                            )
    missing_files = selected - symbol_proofs.keys()
    if missing_files:
        raise ValueError("ARM64_SYMBOL_FILES_MISSING:" + str(sorted(missing_files)))
    checks = []
    for path in sorted(selected):
        proof = symbol_proofs[path]
        for needed, versions in proof["version_requirements"].items():
            candidates = [
                e["candidates"] for e in edges if e["consumer"] == path and e["needed"] == needed
            ]
            provider = (
                candidates[0][0] if len(candidates) == 1 and len(candidates[0]) == 1 else None
            )
            available = set(symbol_proofs[provider]["version_definitions"]) if provider else set()
            missing = sorted(set(versions) - available)
            checks.append(
                {
                    "consumer": path,
                    "provider": provider,
                    "soname": needed,
                    "required_versions": versions,
                    "missing_versions": missing,
                }
            )
    symbol_checks = compare_native_symbols(symbol_proofs, edges)
    session.save(root, "archives-reverified.json", archive_rows)
    session.save(
        root,
        "symbol-closure.json",
        {
            "system_elf_roots": len(roots),
            "objects_inspected": len(symbol_proofs),
            "needed_edges": edges,
            "provider_blockers": blockers,
            "version_checks": checks,
            "symbol_checks": symbol_checks,
            "strong_symbol_candidate_closure": not any(
                c["missing_export_candidates"] for c in symbol_checks
            ),
            "version_node_closure": not any(c["missing_versions"] for c in checks),
            "loader_search_order_verified": False,
            "relocations_executed": False,
            "runtime_abi_verified": False,
            "llvm_policy_approval_applied": False,
        },
    )
    return root


def prepare_review(root: Path):
    """Review only; no automatic content/RUNPATH consent or session activation."""
    output = root / "review-final"
    output.mkdir(mode=0o700, exist_ok=False)
    now = datetime.now(UTC)
    sources = [p for p in root.rglob("*.json") if "review-final" not in p.parts]
    sources += [ORIGINAL / f"metadata-{i}.partial" for i in range(41)]
    sources += [ORIGINAL / n for n in ("receipt.json", "ledger.json", "audit.sqlite3")]
    sources += [
        acquisition.BASE,
        acquisition.BASE_STATUS,
        acquisition.PLAN,
        acquisition.PYTHON_LOCK,
        POST / "post-static-protection-halt.json",
        POST / "llvm-static-supplement.json",
        *[ORIGINAL / f"deb-{i}-static.json" for i in range(41)],
    ]
    sources += [Path("/usr/bin/readelf").resolve(), Path("/usr/bin/dpkg-deb").resolve()]
    sources += [
        Path("AGENTS.md"),
        Path("docs/PHASE17_R14_ARM64_SYSTEM_DEBS.md"),
        Path(__file__),
        Path("tests/unit/test_llvm_system_runpath.py"),
        Path("scripts/verify_arm64_system_recovery.py"),
    ]
    command = [
        str(Path(sys.executable).absolute()),
        "-m",
        "scripts.verify_arm64_system_recovery",
        str(output / "execution-approval-request.json"),
    ]
    scope = {
        "operation": OPERATION,
        "command_sha256": content_hash(command),
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=24)).isoformat(),
        "implementation_sha256": implementation_hash(),
        "execution_root": str(output / "execution"),
        "maximum_seconds": 1800,
        "maximum_static_validation_attempts": 1,
        "maximum_requests": 0,
        "downloads": 0,
        "installations": 0,
        "Docker_runs": 0,
        "QEMU_runs": 0,
        "concurrency": 1,
        "network": "none",
        "runtime_loading_authorized": False,
        "minimum_disk_bytes": 4 * 1024**3,
        "host_minimum_available_bytes": 3 * 1024**3,
        "host_memory_full_avg10_limit": 10,
        "host_swap_growth_limit_bytes": 256 * 1024**2,
        "oom_increase_or_unknown": "HALT",
        "resource_scope": "HOST_POINT_MONITORING_STATIC_ONLY_NOT_OCI_CPU_RAM_PID_QUOTA",
        "artifacts": acquisition.pinned_plan()["artifacts"],
        "bound_files": {str(p.absolute()): session.sha(p) for p in sources},
        "llvm_subject": read_json(root / "llvm-runpath-approval.pending.json"),
        "metadata_freshness": "UNKNOWN_NO_SIGNED_EXPIRY",
        "freshness_accepted": False,
        "native_runtime_stage": "BLOCKED_NOT_REQUESTED",
    }
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED_STATIC_ONLY",
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "commands": [command],
        "approvals": [
            {"action": a, "subject_sha256": content_hash(scope)}
            for a in ("SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT")
        ],
        "preserve_old_halt": True,
        "runtime_success_claimed": False,
        "invocation": "Append --review-sha256 <exact review SHA> --approvals <external grants JSON> to the fixed command; neither argument changes its approved operation.",
    }
    session.save(output, "execution-approval-request.json", review)
    return {
        "review": str(output / "execution-approval-request.json"),
        "sha256": session.sha(output / "execution-approval-request.json"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--review-only", action="store_true")
    args = parser.parse_args()
    root = args.root.absolute() if args.review_only else analyze(args.root)
    print(json.dumps(prepare_review(root), indent=2))
