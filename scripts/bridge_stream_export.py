"""Pinned read-only local Engine export child; no registry or installation endpoints."""

import argparse
import json
import time
from pathlib import Path

from adaptive_agent_harness.runtime.buildx_session import stream_local_image_archive

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image_id")
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=int, required=True)
    args = parser.parse_args()
    result = stream_local_image_archive(
        args.image_id,
        args.output,
        deadline=time.monotonic() + args.seconds,
        bytes_per_second=2 * 1024**2,
        maximum_bytes=2 * 1024**3,
        sync_interval_bytes=16 * 1024**2,
        release_synced_cache=True,
        diagnostics=True,
    )
    print(json.dumps(result))
