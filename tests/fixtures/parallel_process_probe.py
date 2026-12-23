"""Tiny kernel/process probe only: no Agent hash workload, model, API or Benchmark."""

import json
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor

barrier = None


def initialize(value):
    global barrier
    barrier = value


def observe():
    barrier.wait(timeout=5)
    return {"pid": os.getpid(), "affinity": sorted(os.sched_getaffinity(0))}


def main():
    cpu = min(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {cpu})
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(
        max_workers=2, mp_context=ctx, initializer=initialize, initargs=(ctx.Barrier(2),)
    ) as pool:
        futures = [pool.submit(observe) for _ in range(2)]
        result = [future.result(timeout=6) for future in futures]
    print(json.dumps({"parent": os.getpid(), "workers": result, "expected_affinity": [cpu]}))


if __name__ == "__main__":
    main()
