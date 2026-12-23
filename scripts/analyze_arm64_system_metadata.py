"""Offline exact APT simulation over already authenticated Debian ARM64 metadata.

No update, acquisition, install or ARM64 execution. The existing cached APT
configuration denies all acquisition methods and isolates status/cache/hooks.
"""

import argparse
import hashlib
import json
import lzma
import subprocess
import time
from pathlib import Path

from scripts.vision_dependency_metadata import restore, save, sha

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.apt_repository import (
    parse_deb822,
    parse_new_install_plan,
    write_cached_solver_configuration,
)
from adaptive_agent_harness.porting.arm64_system import package_candidate, system_dependency_plan
from adaptive_agent_harness.runtime.managed import implementation_hash

ROOTS = ("libgl1", "libice6", "libsm6", "libx11-6", "libxext6", "libglib2.0-0t64", "libxcb1")
SONAMES = {
    "libGL.so.1": "libgl1",
    "libICE.so.6": "libice6",
    "libSM.so.6": "libsm6",
    "libX11.so.6": "libx11-6",
    "libXext.so.6": "libxext6",
    "libxcb.so.1": "libxcb1",
    "libglib-2.0.so.0": "libglib2.0-0t64",
    "libgthread-2.0.so.0": "libglib2.0-0t64",
}


def candidate_rows(rows: list[dict], pins: dict[str, str]) -> list[dict]:
    selected = []
    for name, version in sorted(pins.items()):
        matches = [
            r
            for r in rows
            if r.get("Package") == name
            and r.get("Version") == version
            and r.get("Architecture") in {"arm64", "all"}
        ]
        if len(matches) != 1:
            raise ValueError("ARM64_EXACT_CANDIDATE_AMBIGUOUS:" + name)
        package_candidate(matches[0])
        selected.append(matches[0])
    return selected


def analyze(execution: Path, output: Path, status: Path) -> dict:
    execution, output, status = execution.absolute(), output.absolute(), status.absolute()
    no_symlink_ancestors(output)
    if not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_ANALYSIS_OUTPUT_SCOPE")
    proof = restore(execution)
    final = json.loads((execution / "final-report.json").read_bytes())
    if (
        final.get("status") != "COMPLETED_METADATA_ONLY"
        or final.get("first_failure")
        or final.get("secondary_errors")
    ):
        raise ValueError("ARM64_METADATA_SESSION_NOT_COMPLETED")
    claim = json.loads((execution / "claim.json").read_bytes())
    if claim["operation"] != "DEBIAN_TRIXIE_ARM64_SIGNED_METADATA_ONLY_V1":
        raise ValueError("ARM64_SIGNED_METADATA_OPERATION")
    reviewed = json.loads((execution.parent / "execution-approval-request.json").read_bytes())
    if sha(execution.parent / "execution-approval-request.json") != claim["review_sha256"]:
        raise ValueError("ARM64_METADATA_REVIEW_BINDING")
    expected_status = reviewed["scope"]["bound_files"].get(str(status))
    # The Base status is indirectly bound by the preserved R12 evidence index.
    index_path = next(
        Path(p)
        for p in reviewed["scope"]["bound_files"]
        if p.endswith("prepared-final-r2/final-evidence-index.json")
    )
    if sha(index_path) != reviewed["scope"]["bound_files"][str(index_path)]:
        raise ValueError("ARM64_BASE_STATUS_INDEX_CHANGED")
    index = json.loads(index_path.read_bytes())
    expected_status = expected_status or index.get(str(status.relative_to(Path.cwd())))
    raw_status, _ = read_regular(status.parent, status.name, 4 * 1024**2, reject_hardlinks=True)
    if expected_status is None or hashlib.sha256(raw_status).hexdigest() != expected_status:
        raise ValueError("ARM64_BASE_STATUS_SHA")
    raw, _ = read_regular(execution, "metadata-1.partial", 32 * 1024**2, reject_hardlinks=True)
    candidate = json.loads((execution / "candidate-1.json").read_bytes())
    if hashlib.sha256(raw).hexdigest() != candidate["index_sha256"]:
        raise ValueError("ARM64_INDEX_SHA")
    decoder = lzma.LZMADecompressor(memlimit=128 * 1024**2)
    decoded = decoder.decompress(raw, max_length=256 * 1024**2 + 1)
    if len(decoded) > 256 * 1024**2 or not decoder.eof or decoder.unused_data.strip(b"\0"):
        raise ValueError("ARM64_INDEX_EXPANDED_LIMIT")
    if hashlib.sha256(decoded).hexdigest() != candidate["decoded_sha256"]:
        raise ValueError("ARM64_DECODED_INDEX_SHA")
    rows = parse_deb822(decoded)
    root_pins = {}
    for name in ROOTS:
        versions = {
            r["Version"]
            for r in rows
            if r.get("Package") == name and r.get("Architecture") in {"arm64", "all"}
        }
        if len(versions) != 1:
            raise ValueError("ARM64_ROOT_VERSION_NOT_UNIQUE:" + name)
        root_pins[name] = versions.pop()
    output.mkdir(mode=0o700, parents=True)
    index_file = output / "Packages"
    with index_file.open("xb") as stream:
        stream.write(decoded)
    config = write_cached_solver_configuration(
        output / "apt-state",
        raw_status,
        (
            (
                index_file,
                candidate["decoded_sha256"],
                "https://deb.debian.org/debian",
                "trixie",
                "main",
            ),
        ),
        platform_scope="DEBIAN_TRIXIE_ARM64",
    )
    argv = [
        "/usr/bin/apt-get",
        "--simulate",
        "--no-remove",
        "--no-install-recommends",
        "install",
        *(f"{n}={v}" for n, v in sorted(root_pins.items())),
    ]
    started = time.monotonic()
    result = subprocess.run(
        argv,
        cwd=output,
        env={"APT_CONFIG": str(config), "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=90,
        check=False,
    )
    save(
        output,
        "apt-simulation.json",
        {
            "command": argv,
            "environment": {"APT_CONFIG": str(config), "LC_ALL": "C.UTF-8"},
            "exit_code": result.returncode,
            "stdout": result.stdout.decode(errors="replace"),
            "stderr": result.stderr.decode(errors="replace"),
            "elapsed_seconds": time.monotonic() - started,
            "apt_binary_sha256": sha("/usr/bin/apt-get"),
            "configuration_sha256": sha(config),
            "implementation_sha256": implementation_hash(),
            "new_downloads": 0,
            "installed_packages": 0,
        },
    )
    denied = list((config.parent / "methods").glob("denied-requests.log"))
    if denied or result.returncode:
        raise ValueError("ARM64_OFFLINE_APT_SIMULATION_FAILED_OR_ACQUISITION_ATTEMPTED")
    pins = parse_new_install_plan(result.stdout.decode(), raw_status, architecture="arm64")
    selected = candidate_rows(rows, pins)
    installed = parse_deb822(raw_status)
    constraints = system_dependency_plan(installed, selected, ROOTS, pins)
    artifacts = [package_candidate(r) for r in selected]
    save(output, "selected-package-rows.json", selected)
    save(output, "static-constraint-analysis.json", constraints)
    summary = {
        "scope": "AUTHENTICATED_METADATA_AND_OFFLINE_APT_SIMULATION_NOT_DEB_OR_ABI_VERIFICATION",
        "metadata_restore": proof,
        "root_pins": root_pins,
        "pins": pins,
        "root_provider_package_count": len(ROOTS),
        "missing_soname_count": len(SONAMES),
        "providers": [
            {
                "soname": s,
                "package": p,
                "version": pins[p],
                "status": "ARM64_SUPPLIER_CANDIDATE_FROM_METADATA_ACTUAL_SONAME_FILE_NOT_INSPECTED",
            }
            for s, p in SONAMES.items()
        ],
        "new_deb_count": len(artifacts),
        "new_deb_bytes": sum(r["size_bytes"] for r in artifacts),
        "artifacts": artifacts,
        "base_package_count": len(installed),
        "base_upgrades_or_removals": 0,
        "apt_solver_resolved": True,
        "static_constraint_blockers": constraints["blockers"],
        "freshness": candidate["freshness"],
        "freshness_accepted": candidate["freshness_accepted"],
        "DEB_files_downloaded": 0,
        "actual_ELF_soname_symbols_and_collisions": "UNKNOWN_UNTIL_DEB_INSPECTION",
        "dependency_lock_verified": False,
        "runtime_verified": False,
        "execution_authority": False,
    }
    save(output, "system-dependency-analysis.json", summary)
    return {
        k: v
        for k, v in summary.items()
        if k not in {"artifacts", "pins", "providers", "root_pins", "metadata_restore"}
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("execution", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--status", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(analyze(args.execution, args.output, args.status)))
