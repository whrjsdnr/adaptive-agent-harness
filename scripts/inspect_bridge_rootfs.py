"""Offline virtual RootFS inspection. Never extracts or executes image payloads."""

import argparse
import json
import time
from pathlib import Path

from scripts.prepare_bridge_runtime_review import save, sha

from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.porting.apt_repository import parse_deb822
from adaptive_agent_harness.porting.oci_rootfs import (
    inspect_archive_rootfs,
    static_dependency_closure,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.oci_io import OCIIOControl, process_memory_snapshot


def main(proof_path, output):
    output = output.absolute()
    output.mkdir(mode=0o700)
    proof = json.loads(proof_path.read_bytes())
    sampler = LinuxBuildHostSampler((output,), observe_oom=True)
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    baseline = sampler.sample()
    last = 0
    printed = 0
    maxima = {}
    started = time.monotonic()

    def observe():
        nonlocal last, printed
        now = time.monotonic()
        if now - last < 0.5:
            return
        sample = sampler.sample()
        memory = process_memory_snapshot()
        last = now
        for key, val in {
            "full_PSI": sample.memory_full_avg10,
            "some_PSI": sample.memory_some_avg10,
            "RSS_bytes": memory["process"].get("VmRSS", 0),
        }.items():
            maxima[key] = max(maxima.get(key, 0), val)
        reason = guard.evaluate(sample, baseline, now)
        if reason:
            raise RuntimeError(reason)
        if now - printed > 30:
            print(
                json.dumps(
                    {
                        "stage": "VIRTUAL_ROOTFS_LAYER_SCAN",
                        "seconds": now - started,
                        "maxima": maxima,
                    }
                ),
                flush=True,
            )
            printed = now

    io = OCIIOControl(deadline=started + 1800, observe=observe, bytes_per_second=2 * 1024**2)
    try:
        result = inspect_archive_rootfs(proof, io)
        save(output / "rootfs-index.json", result)
        entries = result["entries"]
        starts = [
            "/" + p
            for p in entries
            if p.endswith("/parameter_bridge")
            or (p.startswith("opt/ros/jazzy/lib/") and "ros_gz_bridge" in p and p.endswith(".so"))
        ]
        env = dict(v.split("=", 1) for v in proof["expected_runtime_config"]["Env"])
        closure = static_dependency_closure(entries, starts, env["LD_LIBRARY_PATH"].split(":"))
        rows = parse_deb822(result["captured"]["var/lib/dpkg/status"].encode())
        installed = {p["Package"]: p for p in rows if p.get("Status") == "install ok installed"}
        lock = json.loads(
            Path(
                "artifacts/phase16-i-isolated-apt-20261027/bridge-dependency-lock.json"
            ).read_bytes()
        )
        package_checks = [
            {
                "package": p["package"],
                "expected_version": p["version"],
                "installed": installed.get(p["package"]),
                "version_arch_match": installed.get(p["package"], {}).get("Version") == p["version"]
                and installed.get(p["package"], {}).get("Architecture") == p["architecture"],
            }
            for p in lock["packages"]
        ]
        report = {
            "scope": result["scope"],
            "source_proof_sha256": sha(proof_path),
            "archive_sha256": proof["sha256"],
            "layers": result["layers"],
            "entry_count": len(entries),
            "expanded_bytes": result["expanded_bytes"],
            "maxima": maxima,
            "seconds": time.monotonic() - started,
            "Bridge_starts": starts,
            "static_dependency_closure": closure,
            "installed_package_count": len(installed),
            "package_checks": package_checks,
            "index_sha256": sha(output / "rootfs-index.json"),
            "actual_namespace_executions": 0,
            "actual_Docker_calls": 0,
            "verdicts": {
                "OCI_ROOTFS_CONTENT_VERIFIED": True,
                "BRIDGE_STATIC_DEPENDENCY_PATHS_VERIFIED": bool(starts)
                and closure["static_paths_resolved"],
                "BRIDGE_STATIC_ABI_VERIFIED": False,
                "BRIDGE_ROOTFS_RUNTIME_VERIFIED": False,
                "DERIVED_OCI_IMAGE_VERIFIED": False,
                "ROS_GZ_BRIDGE_ABI_VERIFIED": False,
            },
            "limits": "Virtual file hashes and DiffIDs verified. Symbol versions, relocations, actual dlopen and installed Engine config NOT verified.",
        }
    except BaseException as exc:
        report = {
            "scope": "OFFLINE_VIRTUAL_ROOTFS",
            "status": "BLOCKED",
            "first_failure": {"type": type(exc).__name__, "reason": str(exc)},
            "maxima": maxima,
            "seconds": time.monotonic() - started,
            "actual_namespace_executions": 0,
            "actual_Docker_calls": 0,
        }
        save(output / "summary.json", report)
        save(output / "IO.json", io.report())
        raise
    save(output / "summary.json", report)
    save(output / "IO.json", io.report())
    print(
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in ["package_checks", "layers", "static_dependency_closure"]
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    main(args.proof, args.output)
