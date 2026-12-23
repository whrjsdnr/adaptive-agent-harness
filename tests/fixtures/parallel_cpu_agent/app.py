"""Pinned synthetic process-pool CPU fixture, never executed on import."""

import argparse
import hashlib
import json
import multiprocessing
import os
import resource
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def hash_job(job):
    pattern, copies, rounds, expected = job
    payload = pattern.encode("ascii") * copies
    for _ in range(rounds):
        digest = hashlib.sha256(payload).hexdigest()
    if digest != expected:
        raise ValueError("PARALLEL_OUTPUT_MISMATCH")
    values = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    cpu = int(Path("/proc/self/stat").read_text().rsplit(") ", 1)[1].split()[36])
    return {
        "digest": digest,
        "pid": os.getpid(),
        "cpu": cpu,
        "affinity": sorted(os.sched_getaffinity(0)),
        "rss_bytes": int(values["VmRSS"].split()[0]) * 1024,
        "swap_bytes": int(values["VmSwap"].split()[0]) * 1024,
        "lifetime_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, choices=(1, 2, 4), required=True)
    parser.add_argument("--rounds", type=int, choices=(1000,), required=True)
    args = parser.parse_args()
    w = json.loads(Path(__file__).with_name("workload.json").read_bytes())
    if w["jobs"] != 32 or w["rounds"] != args.rounds:
        raise ValueError("PARALLEL_FIXED_WORK_REQUIRED")
    job = (w["pattern"], w["copies"], w["rounds"], w["expected_digest"])
    with ProcessPoolExecutor(
        max_workers=args.workers, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        results = list(pool.map(hash_job, [job] * w["jobs"], chunksize=1))
    if len(results) != 32 or {v["digest"] for v in results} != {w["expected_digest"]}:
        raise ValueError("PARALLEL_OUTPUT_MISMATCH")
    fd = os.open(
        "worker-observations.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "w") as stream:
        json.dump([{k: v for k, v in row.items() if k != "digest"} for row in results], stream)
    print(
        json.dumps({"completed_hashes": 32000, "digest": results[0]["digest"]}, sort_keys=True),
        flush=True,
    )


if __name__ == "__main__":
    main()
