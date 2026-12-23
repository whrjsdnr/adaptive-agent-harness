"""Fixed-work CPU fixture. Execute only in an explicitly approved Harness trial."""

import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--rounds", type=int, required=True)
    args = parser.parse_args()
    workload = json.loads(Path(__file__).with_name("workload.json").read_bytes())
    if not 1 <= args.workers <= 4 or args.rounds != workload["rounds"]:
        raise ValueError("FIXED_WORKLOAD_OR_WORKER_BOUNDS")
    payload = workload["pattern"].encode("ascii") * workload["copies"]

    def hash_job(_):
        digest = None
        for _ in range(args.rounds):
            # >2047 bytes allows CPython hashlib to release the GIL. No I/O/credentials.
            digest = hashlib.sha256(payload).hexdigest()
        if digest != workload["expected_digest"]:
            raise ValueError("INCORRECT_HASH_RESULT")
        return digest

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(hash_job, range(workload["jobs"])))
    print(
        json.dumps(
            {"completed_hashes": len(results) * args.rounds, "digest": results[0]},
            sort_keys=True,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
