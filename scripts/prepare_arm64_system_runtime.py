"""R12 offline system-library trust and explicit child integration, never a dispatcher."""

import argparse
import gzip
import hashlib
import json
import subprocess
import tarfile
import tempfile
from pathlib import Path

from scripts.prepare_arm64_runtime import load_json
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.apt_repository import parse_deb822
from adaptive_agent_harness.porting.arm64_system import system_dependency_plan
from adaptive_agent_harness.porting.foundation_artifacts import LimitedReader
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.vision_standalone_review import execution_command, write_once
from adaptive_agent_harness.runtime.managed import implementation_hash

R11 = Path("artifacts/phase17-r11-native-integration-20261029/prepared-final-r3")
R11_INDEX = "8080815bb49c745b69e24e68dfaa873b4e8a6e6864a61eb1586b2ba1fd8f42ed"
R10 = Path("artifacts/phase17-r10-base-qemu-acquisition-20261029/review-final-r2")
OLD_REVIEW = Path(
    "artifacts/phase16-k-integrated-standalone-20261028/approval-final/execution-approval-request.json"
)
OLD_REVIEW_SHA = "430ff650a5141a0e47b3bc71794734792a85ed7886958d1de2a5092890470693"


def selected_base_data(root: Path, entries: dict, names: tuple[str, ...], sources: dict) -> dict:
    """Read tiny regular data files from existing layers without RootFS extraction."""
    if any(entries.get(n, {}).get("kind") != "regular" for n in names):
        raise ValueError("ARM64_SYSTEM_BASE_REGULAR_DATA_REQUIRED")
    selected = {}
    for layer in sorted({entries[n]["layer"] for n in names}):
        path = root / f"layer-{layer}"
        if sha(path) != sources[str(path.absolute())]:
            raise ValueError("ARM64_SYSTEM_BASE_LAYER_CHANGED")
        with (
            regular_file(root.absolute(), path.name) as stream,
            gzip.GzipFile(fileobj=stream) as zipped,
        ):
            bounded = LimitedReader(zipped, lambda: None)
            with tarfile.open(fileobj=bounded, mode="r|") as archive:
                for member in archive:
                    name = member.name.removeprefix("./")
                    if name not in names or entries[name]["layer"] != layer:
                        continue
                    if name in selected or not member.isfile() or not 0 < member.size <= 1024**2:
                        raise ValueError("ARM64_SYSTEM_BASE_DATA_KIND_OR_SIZE")
                    raw = archive.extractfile(member).read(1024**2 + 1)
                    if (
                        len(raw) != entries[name]["size"]
                        or hashlib.sha256(raw).hexdigest() != entries[name]["sha256"]
                    ):
                        raise ValueError("ARM64_SYSTEM_BASE_MEMBER_CHANGED")
                    selected[name] = raw
    if set(selected) != set(names):
        raise ValueError("ARM64_SYSTEM_BASE_DATA_MISSING")
    return selected


def prepare(output: Path) -> dict:
    output = output.absolute()
    no_symlink_ancestors(output)
    if output.exists() or not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_SYSTEM_NEW_OUTPUT_REQUIRED")
    index = load_json(R11 / "final-evidence-index.json", R11_INDEX)
    for name, digest in index.items():
        if sha(Path(name)) != digest:
            raise ValueError("ARM64_SYSTEM_R11_EVIDENCE_CHANGED:" + name)
    sources = load_json(R11 / "preserved-source-hashes.json")
    for name, digest in sources.items():
        if sha(Path(name)) != digest:
            raise ValueError("ARM64_SYSTEM_PRIOR_SOURCE_CHANGED:" + name)
    base = load_json(R10 / "execution/base-static-report.json")
    base_entries = base["entries"]
    names = (
        "usr/share/keyrings/debian-archive-trixie-automatic.pgp",
        "usr/share/keyrings/debian-archive-trixie-stable.pgp",
        "usr/share/doc/debian-archive-keyring/copyright",
        "etc/apt/sources.list.d/debian.sources",
        "var/lib/dpkg/status",
    )
    data = selected_base_data(R10 / "execution", base_entries, names, sources)
    output.mkdir(mode=0o700, parents=True)
    trust = {}
    for name, raw in data.items():
        target = output / ("base-" + Path(name).name)
        write_once(target, raw)
        trust[name] = {
            "copy": str(target),
            "sha256": sha(target),
            "source_layer": base_entries[name]["layer"],
            "bytes": len(raw),
            "source_mode": base_entries[name]["mode"],
            "source_uid": base_entries[name]["uid"],
            "source_gid": base_entries[name]["gid"],
        }
    for name in names[:2]:
        with tempfile.TemporaryDirectory(prefix="aah-debian-key-inspect-") as home:
            argv = [
                "/usr/bin/gpg",
                "--no-options",
                "--homedir",
                home,
                "--auto-key-locate",
                "clear",
                "--no-auto-key-retrieve",
                "--with-colons",
                "--show-keys",
                trust[name]["copy"],
            ]
            result = subprocess.run(argv, capture_output=True, check=True, timeout=10, cwd=output)
        if len(result.stdout) > 65536 or len(result.stderr) > 65536:
            raise ValueError("ARM64_SYSTEM_GPG_OUTPUT_LIMIT")
        trust[name]["fingerprints"] = [
            line.split(":")[9]
            for line in result.stdout.decode().splitlines()
            if line.startswith("fpr:")
        ]
        if not trust[name]["fingerprints"]:
            raise ValueError("ARM64_SYSTEM_TRUST_FINGERPRINT_REQUIRED")
        trust[name]["inspection"] = "HOST_GPG_SHOW_KEYS_ONLY_NO_IMPORT_NO_TRUST_DATABASE_REUSE"
    save(
        output,
        "base-metadata-trust.json",
        {
            "files": trust,
            "host_gpg_sha256": sha(Path("/usr/bin/gpg")),
            "host_gpgv_sha256": sha(Path("/usr/bin/gpgv")),
        },
    )
    missing = load_json(R11 / "missing-library-acquisition.pending.json")["libraries"]
    roots = tuple(
        sorted(
            {
                h["host_package"].split(":")[0]
                for m in missing
                for h in m["host_supplier_hints_not_target_evidence"]
            }
        )
    )
    installed = parse_deb822(data["var/lib/dpkg/status"])
    dependency_plan = system_dependency_plan(installed, [], roots, {})
    system_manifest = {
        **dependency_plan,
        "root_names_are_host_hints_only": True,
        "missing_sonames": [m["soname"] for m in missing],
        "installed_base_packages": len(installed),
        "providers": missing,
        "locked": False,
    }
    save(output, "system-dependency-plan.pending.json", system_manifest)
    save(
        output,
        "metadata-acquisition-plan.pending.json",
        {
            "status": "PLANNED_NOT_AUTHORIZED_NOT_EXECUTED",
            "purpose": "OFFICIAL_DEBIAN_TRIXIE_ARM64_METADATA_ONLY_NO_DEBS",
            "origin": "Debian",
            "codename": "trixie",
            "architecture": "arm64",
            "component": "main",
            "requests": [
                {
                    "url": "https://deb.debian.org/debian/dists/trixie/InRelease",
                    "maximum_bytes": 1024**2,
                    "verify": "GPGV_WITH_BASE_PINNED_TRIXIE_KEYS",
                },
                {
                    "url_template": "https://deb.debian.org/debian/dists/trixie/main/binary-arm64/by-hash/SHA256/{signed_Packages_xz_sha256}",
                    "maximum_bytes": 32 * 1024**2,
                    "verify": "SHA_SIZE_FROM_SIGNED_main/binary-arm64/Packages.xz_AND_DECODED_INDEX",
                },
            ],
            "maximum_requests": 2,
            "maximum_response_bytes": 33 * 1024**2,
            "maximum_decoded_index_bytes": 256 * 1024**2,
            "xz_memory_limit_bytes": 128 * 1024**2,
            "maximum_seconds": 600,
            "request_timeout_seconds": 60,
            "redirects": 0,
            "retries": 0,
            "concurrency": 1,
            "TLS_verification": True,
            "trust_manifest_sha256": sha(output / "base-metadata-trust.json"),
            "no_signed_expiry": "UNKNOWN_REPLAY_FRESHNESS_NOT_AUTOMATICALLY_ACCEPTED",
            "implementation_dispatch": "NOT_ACTIVATED_USE_EXISTING_SESSION_AUDIT_TRANSPORT_AFTER_EXACT_REVIEW",
            "new_deb_requests": 0,
            "Docker_QEMU_Agent_runs": 0,
        },
    )
    prior = load_json(OLD_REVIEW, OLD_REVIEW_SHA)
    old_plan = load_json(
        OLD_REVIEW.parent / "support/guest-plan.json",
        prior["support_manifest"]["guest-plan.json"]["sha256"],
    )
    qemu = load_json(R10 / "post-live-diagnostics/qemu-offline-recovery-verified.json")
    b = QemuPythonBinding(
        base_manifest_digest="sha256:" + sha(R10 / "execution/manifest"),
        image_id="sha256:" + sha(R10 / "execution/config"),
        dependency_lock_sha256=sha(R11 / "arm64-dependency-lock.pending.json"),
        system_dependency_manifest_sha256=content_hash(system_manifest),
        emulator_sha256=qemu["report"]["binary"]["sha256"],
        python_sha256=base_entries["usr/local/bin/python3.12"]["sha256"],
        loader_sha256=base_entries["usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1"]["sha256"],
    ).model_dump(mode="json")
    bound = PortingManager().bind_arm64_child_execution(
        {
            k: old_plan[k]
            for k in ("agent_argv", "agent_files", "input_path", "input_sha256", "output_columns")
        },
        b,
    )
    bound["scope"] = "NEW_SUPPORT_REVISION_REQUIRES_STAGING_NO_X86_RUNTIME_FILES_INHERITED"
    save(output, "qemu-child-binding.pending.json", bound)
    scope = {
        "session_id": "UNISSUED",
        "image_id": b["image_id"],
        "qemu_runtime": b,
        "qemu_runtime_sha256": content_hash(b),
        "mounts": {"/UNMATERIALIZED/qemu-aarch64-static": b["emulator"]},
    }
    save(
        output,
        "runtime-command-plan.pending.json",
        {
            "status": "BLOCKED_NOT_STAGED_NO_SESSION",
            "proposed_commands": {p: execution_command(scope, p) for p in ("probe", "agent")},
            "all_mount_sources_unbound": True,
            "guest_child_argv": bound["argv"],
            "agent_seconds": 120,
            "container_seconds": 180,
            "native_overlay_permissions": "EXACT_ELF_0444_RO_ORIGINAL_RELATIVE_PATHS",
            "work_noexec": True,
        },
    )
    content = load_json(R11 / "pydantic-content.pending.json")
    content["environment"]["member_target"] = "/opt/vision-runtime/pydantic/networks.py"
    content["environment"]["qemu_runtime_sha256"] = content_hash(b)
    content["approval"] = None
    save(output, "pydantic-content.pending.json", content)
    implementation = [
        "AGENTS.md",
        "docs/PHASE17_R12_SYSTEM_RUNTIME.md",
        "scripts/prepare_arm64_system_runtime.py",
        "scripts/vision_standalone_guest.py",
        "scripts/prepare_edge_validation_review.py",
        "src/adaptive_agent_harness/contracts/arm64.py",
        "src/adaptive_agent_harness/porting/arm64_system.py",
        "src/adaptive_agent_harness/porting/apt_repository.py",
        "src/adaptive_agent_harness/porting/bridge_dependencies.py",
        "src/adaptive_agent_harness/porting/manager.py",
        "src/adaptive_agent_harness/porting/vision_standalone_review.py",
        "src/adaptive_agent_harness/runtime/child_measurement.py",
        "src/adaptive_agent_harness/runtime/scheduler_lifecycle.py",
        "src/adaptive_agent_harness/runtime/vision_standalone.py",
        "scripts/run_vision_integrated_review.py",
        "tests/unit/test_arm64_system.py",
        "tests/unit/test_qemu_child_execution.py",
        "tests/unit/test_edge_validation.py",
    ]
    files = {p: sha(Path(p)) for p in implementation}
    files.update({str(p): sha(p) for p in output.iterdir() if p.is_file()})
    save(
        output,
        "execution-approval-request.json",
        {
            "status": "BLOCKED_NOT_REQUESTED",
            "implementation_sha256": implementation_hash(),
            "bound_files": files,
            "prior_evidence_index_sha256": R11_INDEX,
            "blockers": [
                "DEBIAN_ARM64_SIGNED_PACKAGES_METADATA_NOT_ACQUIRED",
                "EIGHT_SONAME_PROVIDERS_VERSION_SHA_SIZE_UNBOUND",
                "TRANSITIVE_DEBS_AND_BASE_FILE_CONFLICTS_UNKNOWN",
                "QEMU_CHILD_OFFLINE_IMPLEMENTED_RUNTIME_STAGING_UNBOUND",
                "PYDANTIC_AND_RUNTIME_RPATH_APPROVAL_REQUIRED",
                "BASE_NOT_IMPORTED_AND_UPDATED_SUPPORT_NOT_STAGED",
            ],
            "commands": [],
            "session_id": None,
            "expires_at": None,
            "proposed_resources": {
                "cpu": 2,
                "ram_bytes": 3221225472,
                "pids": 128,
                "network": "none",
            },
            "proposed_runtime_limits": {"seconds": 1800, "probe": 3, "agent": 3, "concurrency": 1},
            "new_deb_count": None,
            "new_deb_bytes": None,
            "execution_authority": False,
            "runtime_verified": False,
        },
    )
    return {
        "output": str(output),
        "review_sha256": sha(output / "execution-approval-request.json"),
        "new_runtime_runs": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    print(json.dumps(prepare(parser.parse_args().output), indent=2))
