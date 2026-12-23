"""Capture overlay around the unchanged simulation supervisor, not an Agent patch."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path


def main() -> int:
    spec = importlib.util.spec_from_file_location(
        "preserved_supervisor", "/opt/harness/simulation_supervisor_base.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = module.main()
    if len(captured.getvalue().encode()) > 1024**2:
        raise ValueError("BENCHMARK_SUPERVISOR_OUTPUT_LIMIT")
    result = json.loads(captured.getvalue())
    if code == 0:
        result["benchmark_measurement"] = json.loads(
            Path("/work/agent-benchmark.json").read_bytes()
        )
        result["benchmark_input"] = json.loads(Path("/work/benchmark-input.json").read_bytes())
    print(json.dumps(result, allow_nan=False), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
