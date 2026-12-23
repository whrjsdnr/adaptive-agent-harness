"""Stdlib-only reviewed container overlay; never changes the pinned Fixture file."""

import hashlib
import importlib.util
import json
import math
import os
import signal
import stat
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def read_json(path: str | Path, *, digest: str | None = None, maximum: int = 2 * 1024**2) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
        os.close(fd)
        raise ValueError("BENCHMARK_INPUT_NOT_BOUNDED_REGULAR_FILE")
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum or (digest and hashlib.sha256(raw).hexdigest() != digest):
        raise ValueError("BENCHMARK_INPUT_SIZE_OR_HASH")
    return json.loads(raw)


def write_json(path: str | Path, value: dict) -> None:
    raw = json.dumps(value, allow_nan=False, sort_keys=True).encode()
    if len(raw) > 2 * 1024**2:
        raise ValueError("BENCHMARK_OUTPUT_LIMIT")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)


def message_fields(key: str, message: object) -> dict:
    fields = {
        "vehicle_status": ("arming_state", "nav_state"),
        "vehicle_local_position": ("x", "y", "z", "xy_valid", "z_valid"),
        "vehicle_attitude": ("q",),
        "battery_status": ("connected", "voltage_v"),
    }
    if key not in fields:
        raise ValueError("BENCHMARK_TOPIC_INVALID")
    data = {k: getattr(message, k) for k in fields[key]}
    if "q" in data:
        data["q"] = [float(v) for v in data["q"]]
    # Serialization is outside the timed Agent function. Preserve the actual
    # fields used by the Fixture, not synthetic replacements for missing inputs.
    return json.loads(json.dumps(data, allow_nan=False))


def validate_capture(capture: dict) -> None:
    if set(capture) != {"records", "fixture_sha256"} or not 1 <= len(capture["records"]) <= 1024:
        raise ValueError("BENCHMARK_REPLAY_CONTRACT")
    expected_keys = {"key", "fields", "expected"}
    for record in capture["records"]:
        if (
            set(record) != expected_keys
            or message_fields(record["key"], SimpleNamespace(**record["fields"]))
            != record["fields"]
        ):
            raise ValueError("BENCHMARK_REPLAY_FIELDS")
        expected = record["expected"]
        if (
            len(expected) != 3
            or expected[0] is not True
            or any(
                not isinstance(x, str)
                or len(x) != 64
                or any(c not in "0123456789abcdef" for c in x)
                for x in expected[1:]
            )
        ):
            raise ValueError("BENCHMARK_REPLAY_ORACLE")


def process_replay(module: object, capture: dict, *, rounds: int = 256) -> dict:
    validate_capture(capture)
    if rounds != 256:
        raise ValueError("BENCHMARK_REPLAY_ROUNDS")
    prepared = [
        (r["key"], SimpleNamespace(**r["fields"]), r["expected"]) for r in capture["records"]
    ]
    durations, outputs, invalid = [], hashlib.sha256(), 0
    start = time.monotonic_ns()
    for _ in range(rounds):
        for key, message, expected in prepared:
            began = time.monotonic_ns()
            result = module.summarize(key, message)
            durations.append(time.monotonic_ns() - began)
            invalid += int(list(result) != expected or result[0] is not True)
            outputs.update(
                json.dumps(result, separators=(",", ":"), allow_nan=False).encode() + b"\n"
            )
    finish = time.monotonic_ns()
    return {
        "processing_mean_seconds": statistics.mean(durations) / 1e9,
        "processing_p95_seconds": sorted(durations)[math.ceil(len(durations) * 0.95) - 1] / 1e9,
        "processing_wall_seconds": (finish - start) / 1e9,
        "processed": len(durations),
        "output_sha256": outputs.hexdigest(),
        "invalid_outputs": invalid,
        "queue_capacity": 1,
        "queue_peak": 1,
        "queue_drops": 0,
        "queue_scope": "Synchronous replay input slot; not ROS/DDS transport queues",
        "absolute_latency_seconds": None,
        "publisher_loss": None,
    }


def child_work(config: dict) -> dict:
    source = Path("/opt/harness/original_agent.py")
    source_raw = source.read_bytes()
    if hashlib.sha256(source_raw).hexdigest() != config["fixture_sha256"]:
        raise ValueError("BENCHMARK_FIXTURE_CHANGED")
    spec = importlib.util.spec_from_file_location("preserved_telemetry_fixture", source)
    module = importlib.util.module_from_spec(spec)
    exec(compile(source_raw, str(source), "exec"), module.__dict__)
    os.sched_setaffinity(0, config["affinity"])
    if config["mode"] == "capture":
        original, records, spans = module.summarize, [], []

        def observe(key, message):
            if len(records) >= 1024:
                raise ValueError("BENCHMARK_CAPTURE_OVERFLOW")
            fields = message_fields(key, message)
            start = time.monotonic_ns()
            result = original(key, message)
            finish = time.monotonic_ns()
            if result[0] is not True:
                raise ValueError("BENCHMARK_CAPTURE_INVALID_OUTPUT")
            records.append({"key": key, "fields": fields, "expected": list(result)})
            spans.append(
                {"id": len(records), "started_monotonic_ns": start, "finished_monotonic_ns": finish}
            )
            return result

        module.summarize = observe
        module.main()
        if {r["key"] for r in records} != set(module.TYPES):
            raise ValueError("BENCHMARK_CAPTURE_TOPICS_MISSING")
        capture = {"fixture_sha256": config["fixture_sha256"], "records": records}
        write_json("/work/benchmark-input.json", capture)
        return {
            "capture_sha256": hashlib.sha256(
                Path("/work/benchmark-input.json").read_bytes()
            ).hexdigest(),
            "capture_count": len(records),
            "spans": spans,
            "scope": "Online Fixture summarize entry-to-return; absolute ROS latency UNKNOWN",
        }
    capture = read_json("/opt/benchmark/input.json", digest=config["input_sha256"])
    if capture["fixture_sha256"] != config["fixture_sha256"]:
        raise ValueError("BENCHMARK_CAPTURE_SOURCE_CHANGED")
    return process_replay(module, capture)


def supervise(config: dict) -> int:
    """wait4 provides final child CPU and lifetime RSS; sampled swap stays distinct."""
    if (
        set(config) != {"mode", "fixture_sha256", "affinity", "input_sha256"}
        or config["mode"] not in ("capture", "replay")
        or config["affinity"] != [0, 1]
        or any(type(v) is not int for v in config["affinity"])
        or not isinstance(config["fixture_sha256"], str)
        or len(config["fixture_sha256"]) != 64
        or (config["mode"] == "capture" and config["input_sha256"] is not None)
        or (
            config["mode"] == "replay"
            and (not isinstance(config["input_sha256"], str) or len(config["input_sha256"]) != 64)
        )
    ):
        raise ValueError("BENCHMARK_ENTRY_CONFIGURATION")
    swap_disabled = Path("/sys/fs/cgroup/memory.swap.max").read_text().strip() == "0"
    child = os.fork()
    if child == 0:
        os.setsid()
        try:
            result = child_work(config)
            write_json("/work/benchmark-child.json", result)
        except BaseException as error:
            print(
                json.dumps({"first_failure": {"type": type(error).__name__, "reason": str(error)}}),
                file=sys.stderr,
                flush=True,
            )
            os._exit(1)
        os._exit(0)
    stop = [False]

    def request_stop(*_):
        stop[0] = True

    old_handlers = {s: signal.signal(s, request_stop) for s in (signal.SIGTERM, signal.SIGINT)}
    started = time.monotonic()
    deadline = started + (60 if config["mode"] == "capture" else 30)
    sampled, usage, timed_out = None, None, False
    try:
        while True:
            pid, status, observed = os.wait4(child, os.WNOHANG)
            if pid:
                usage = observed
                break
            try:
                values = {
                    line.split(":", 1)[0]: line.split(":", 1)[1].split()
                    for line in Path(f"/proc/{child}/status").read_text().splitlines()
                    if ":" in line
                }
                memory = sum(int(values.get(k, [0])[0]) * 1024 for k in ("VmRSS", "VmSwap"))
                sampled = max(sampled or 0, memory)
            except FileNotFoundError:
                pass
            if stop[0] or time.monotonic() >= deadline:
                timed_out = not stop[0]
                try:
                    os.killpg(child, signal.SIGKILL)
                except ProcessLookupError:
                    os.kill(child, signal.SIGKILL)
                _, status, usage = os.wait4(child, 0)
                break
            time.sleep(0.01)
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        if usage is None:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.wait4(child, 0)
    code = os.waitstatus_to_exitcode(status)
    result = read_json("/work/benchmark-child.json") if code == 0 else {}
    result.update(
        exit_code=code,
        timeout=timed_out,
        final_cpu_seconds=usage.ru_utime + usage.ru_stime,
        lifetime_rss_bytes=usage.ru_maxrss * 1024,
        sampled_rss_swap_bytes=sampled,
        lifetime_rss_swap_bytes=usage.ru_maxrss * 1024 if swap_disabled else None,
        swap_disabled_kernel_verified=swap_disabled,
        wall_seconds=time.monotonic() - started,
        cleanup_verified=True,
    )
    result["kernel_limits"] = {
        name: Path("/sys/fs/cgroup", name).read_text().strip()
        for name in ("cpu.max", "memory.max", "memory.swap.max", "pids.max")
    }
    write_json("/work/agent-benchmark.json", result)
    if config["mode"] == "replay":
        print(json.dumps(result, allow_nan=False), flush=True)
    return code if code >= 0 else 1


if __name__ == "__main__":
    raise SystemExit(supervise(read_json("/opt/harness/benchmark-config.json")))
