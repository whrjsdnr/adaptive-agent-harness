"""Read-only full OCI archive verification; no Docker, network, activation or extraction."""

import argparse
import json
import time
from pathlib import Path

from scripts.prepare_bridge_runtime_review import save, sha

from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.porting.local_oci import (
    verify_bridge_load_archive,
    verify_oci_archive_graph,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.oci_io import process_memory_snapshot


def main(output, load_attempt=None):
    project = Path.cwd()
    output = output.absolute()
    output.mkdir(mode=0o700)
    prior = (
        project
        / "artifacts/phase16-i-autonomous-recovery-20261028/review-final/attempt-322dc02f-06cd-4176-afe8-892ea86c8639/execution"
    )
    source = json.loads(next((prior / "commands").glob("*postflight-source.stdout")).read_bytes())[
        0
    ]
    base = json.loads((prior / "preflight.json").read_bytes())["image"]
    archive = prior / "source-image.tar"
    export = json.loads(next((prior / "commands").glob("*export-source.stdout")).read_bytes())
    sampler = LinuxBuildHostSampler((output,), observe_oom=True)
    policy = DevTestBuildKitWatchdogPolicy()
    guard = BuildPressureGuard(policy)
    baseline = sampler.sample()
    last = 0.0
    printed = 0.0
    maximum = {}
    samples = []
    code_hash = sha(project / "src/adaptive_agent_harness/porting/local_oci.py")

    def observe():
        nonlocal last, printed
        now = time.monotonic()
        if now - last < 0.5:
            return
        sample = sampler.sample()
        memory = process_memory_snapshot()
        reason = guard.evaluate(sample, baseline, now)
        last = now
        snapshot = {"host": sample.model_dump(mode="json"), **memory}
        samples.append(snapshot)
        del samples[:-32]
        for key, value in {
            "RSS": memory["process"].get("VmRSS"),
            "PSI_full": sample.memory_full_avg10,
            "PSI_some": sample.memory_some_avg10,
            "cgroup_file": memory["cgroup"].get("memory.stat", {}).get("file"),
        }.items():
            if value is not None:
                maximum[key] = max(maximum.get(key, value), value)
        if now - printed >= 30:
            print(
                json.dumps(
                    {
                        "progress": "READ_ONLY_ARCHIVE_HASH",
                        "PSI_full": sample.memory_full_avg10,
                        "RSS": memory["process"].get("VmRSS"),
                    }
                ),
                flush=True,
            )
            printed = now
        if reason:
            raise RuntimeError(reason)

    started = time.monotonic()
    try:
        if load_attempt is not None:
            load_attempt = load_attempt.absolute()
            scope = json.loads(
                (load_attempt.parent / "execution-approval-request.json").read_bytes()
            )["scope"]
            install = json.loads(Path(scope["prior_install_result"]).read_bytes())
            source_proof = json.loads(Path(scope["verified_archive"]["proof_path"]).read_bytes())
            proof = verify_bridge_load_archive(
                load_attempt / "repaired-image.tar",
                json.loads((load_attempt / "archive-pack.json").read_bytes()),
                json.loads((load_attempt / "config-repair.json").read_bytes()),
                source_proof,
                base,
                scope["run_id"],
                scope["image_tag"],
                install["runtime_library_path"],
                deadline=started + 1200,
                observe=observe,
            )
        else:
            proof = verify_oci_archive_graph(
                archive,
                export["sha256"],
                export["bytes"],
                source,
                base,
                deadline=started + 1200,
                bytes_per_second=2 * 1024**2,
                observe=observe,
            )
        save(output / "archive-graph-proof.json", proof)
        result = {
            "status": "OCI_ARCHIVE_GRAPH_VERIFIED",
            "scope": "READ_ONLY_OFFLINE_NO_RUNTIME_AUTHORITY",
            "proof": str(output / "archive-graph-proof.json"),
            "elapsed_seconds": time.monotonic() - started,
            "maximum_observed": maximum,
            "last_samples": samples,
            "verifier_code_sha256_at_start": code_hash,
            "original_images_and_failed_sessions": "not modified",
            "Docker_calls": 0,
            "network_calls": 0,
            "layer_staging_bytes": 0,
        }
    except BaseException as exc:
        result = {
            "status": "BLOCKED",
            "first_failure": {"type": type(exc).__name__, "reason": str(exc)},
            "elapsed_seconds": time.monotonic() - started,
            "maximum_observed": maximum,
            "last_samples": samples,
            "Docker_calls": 0,
            "network_calls": 0,
            "layer_staging_bytes": 0,
        }
        save(output / "verification-report.json", result)
        raise
    save(output / "verification-report.json", result)
    print(json.dumps({k: v for k, v in result.items() if k != "last_samples"}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--load-attempt", type=Path)
    args = parser.parse_args()
    main(args.output, args.load_attempt)
