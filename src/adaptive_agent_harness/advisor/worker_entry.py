"""Fixed isolated entry point. Never called or imported to load models in the parent."""

import contextlib
import hashlib
import json
import math
import os
import resource
import sys
import time
from pathlib import Path


def probe(request, host_namespace):
    s = request.plan.sandbox

    def read(p):
        return Path(p).read_text().strip()

    status = dict(line.split(":", 1) for line in read("/proc/self/status").splitlines())
    quota, period = read("/sys/fs/cgroup/cpu.max").split()
    # Address space is supplementary: RSS is enforced by memory.max, not RLIMIT_AS.
    resource.setrlimit(resource.RLIMIT_AS, (s.address_space_bytes, s.address_space_bytes))
    resource.setrlimit(resource.RLIMIT_CPU, (s.cpu_seconds, s.cpu_seconds))
    checks = {
        "uid": os.geteuid() == 10001,
        "caps": int(status["CapEff"], 16) == 0,
        "no_new_privileges": status["NoNewPrivs"].strip() == "1",
        "seccomp": status["Seccomp"].strip() == "2",
        "user_namespace": os.readlink("/proc/self/ns/user") != host_namespace,
        "network": [p.name for p in Path("/sys/class/net").iterdir()] == ["lo"],
        "memory": int(read("/sys/fs/cgroup/memory.max")) == s.ram_bytes,
        "swap": read("/sys/fs/cgroup/memory.swap.max") == "0",
        "pids": int(read("/sys/fs/cgroup/pids.max")) == 16,
        "cpu": quota != "max" and abs(int(quota) / int(period) - 1) < 0.00001,
        "python": sys.version.split()[0] == s.python_version,
        "offline": os.environ.get("HF_HUB_OFFLINE") == "1",
        "output_file_limit": resource.getrlimit(resource.RLIMIT_FSIZE)[0]
        == request.plan.max_output_bytes,
    }
    if not all(checks.values()):
        raise ValueError("WORKER_ISOLATION_NOT_CONFIRMED")
    return checks


def initialize_model(request, *, model_root, observer):
    """Only the separately approved child calls this; never predicts or downloads."""
    from adaptive_agent_harness.advisor.time_budget import bounded
    from adaptive_agent_harness.advisor.worker_diagnostics import loading_observations

    try:
        with bounded(request.plan.initialization_timeout_seconds or request.plan.timeout_seconds):
            with observer.stage("TORCH_IMPORT"):
                import torch
            with observer.stage("LAYA_IMPORT"):
                from laya import Agent
            torch.set_num_threads(1)
            torch.set_num_interop_threads(1)
            with observer.stage("MODEL_INITIALIZATION"), loading_observations(observer):
                agent = Agent(
                    model_root,
                    device="cpu",
                    fast=False,
                    compile=False,
                    backend="eager",
                    expected_sha256={f.path: f.sha256 for f in request.plan.model_files},
                    hooks=None,
                )
    except TimeoutError as error:
        observer.emit(
            "MODEL_INITIALIZATION",
            "TIMEOUT",
            "INITIALIZATION_DEADLINE"
            if str(error) in ("INTERACTIVE_TOOL_TIMEOUT", "ADVISOR_OUTER_DEADLINE_EXPIRED")
            else "CHILD_TIMEOUT_UNKNOWN",
        )
        raise
    with observer.stage("MODEL_READY"):
        pass
    return agent


def initialize_only(request, *, model_root, observer=None):
    """Model construction only. The Agent predict method is never invoked."""
    from adaptive_agent_harness.advisor.worker_diagnostics import StageObserver
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    expected = Path(request.output_root) / "stage/model"
    if (
        request.plan.operation != "PERSONAL_LAYA_CPU_INITIALIZE_ONCE"
        or Path(model_root) != expected
    ):
        raise ValueError("PERSONAL_INITIALIZATION_SCOPE_OR_PATH_MISMATCH")
    no_symlink_ancestors(expected)
    if not expected.is_dir() or any(
        not (expected / f.path).is_file() or (expected / f.path).is_symlink()
        for f in request.plan.model_files
    ):
        raise ValueError("PERSONAL_INITIALIZATION_LOCAL_MODEL_REQUIRED")
    observer = observer or StageObserver()
    started = time.monotonic()
    model = initialize_model(request, model_root=str(expected), observer=observer)
    loaded = time.monotonic()
    output = {
        "operation": "MODEL_INITIALIZATION_ONLY",
        "input_sha256": request.context.digest,
        "model_sha256": request.plan.model.weights_sha256,
        "model_ready": True,
        "initialization_ms": (loaded - started) * 1000,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "cpu_seconds": resource.getrusage(resource.RUSAGE_SELF).ru_utime
        + resource.getrusage(resource.RUSAGE_SELF).ru_stime,
        "inference_calls": 0,
    }
    del model  # Process exit is the final resource boundary; no global model cache.
    return output


def infer(request, *, model_root="/model", observer=None):
    """Only called after manifest, input and actual enforcement validation in the child."""
    started = time.monotonic()
    from adaptive_agent_harness.advisor.time_budget import bounded
    from adaptive_agent_harness.advisor.worker_diagnostics import StageObserver

    observer = observer or StageObserver()
    choice_input = None
    if request.context.scoring is not None:
        from adaptive_agent_harness.advisor.laya_choice import (
            build_choice_input,
            require_staged_choice_model,
        )

        choice_input = build_choice_input(request.context)
        model_root = require_staged_choice_model(request, model_root)
    agent = initialize_model(request, model_root=model_root, observer=observer)
    loaded = time.monotonic()
    questions = {
        str(c.candidate_id): {
            "type": "noul",
            "instructions": "Is this candidate a suitable resource configuration for the stated constraints?",
            "criteria": {"false": "candidate is unsuitable", "true": "candidate is suitable"},
        }
        for c in request.context.candidates
    }
    c = request.context
    state = {
        "objective": c.objective,
        "scoring": c.scoring.model_dump(mode="json") if c.scoring else None,
        "hardware": {
            "cpu_total": c.hardware.cpu_total,
            "ram_total_bytes": c.hardware.ram_total_bytes,
            "gpu_present": c.hardware.gpu_present,
        },
        "candidates": [
            {
                "id": str(v.candidate_id),
                "cpu": v.resources.cpu_cores,
                "ram_bytes": v.resources.ram_bytes,
                "core_verdict": v.compatibility.value,
                "resource_policy": v.resource_policy,
            }
            for v in c.candidates
        ],
        "benchmark": [
            {"name": v.name, "value": v.value, "unit": v.unit, "evidence": v.evidence}
            for v in c.benchmark
        ],
    }
    execution_payload = None
    if choice_input is not None:
        if getattr(request.plan, "operation", None) == "PERSONAL_LAYA_CPU_CHOICE_ONCE":
            from adaptive_agent_harness.advisor.laya_choice import choice_execution_input

            execution_payload = choice_execution_input(request.context)
            choice_input = execution_payload
        state, questions = choice_input["state"], choice_input["questions"]
    try:
        with (
            bounded(request.plan.inference_timeout_seconds or request.plan.timeout_seconds),
            observer.stage("INFERENCE"),
        ):
            result = agent.predict(
                state, questions, max_len=request.plan.max_sequence_tokens, head_max_len=192
            )
    except TimeoutError as error:
        observer.emit(
            "INFERENCE",
            "TIMEOUT",
            "INFERENCE_DEADLINE"
            if str(error) in ("INTERACTIVE_TOOL_TIMEOUT", "ADVISOR_OUTER_DEADLINE_EXPIRED")
            else "CHILD_TIMEOUT_UNKNOWN",
        )
        raise
    observer.emit("RESULT_VALIDATION", "START")
    choice_signal = None
    if choice_input is not None:
        from adaptive_agent_harness.advisor.laya_choice import parse_choice_result

        try:
            choice_signal = parse_choice_result(
                result, request.context, request.plan.model, execution_payload=execution_payload
            )
        except ValueError as error:
            code = error.args[0] if type(error) is ValueError and error.args else None
            allowed = {
                "WORKER_INPUT_COVERAGE_UNKNOWN",
                "LAYA_CHOICE_QUESTION_MISMATCH",
                "LAYA_CHOICE_ANSWER_SCHEMA_INVALID",
                "LAYA_CHOICE_CANDIDATE_IDS_CHANGED",
                "LAYA_CHOICE_EVIDENCE_CHANGED",
                "LAYA_CHOICE_WIRE_INPUT_CHANGED",
            }
            observer.emit(
                "RESULT_VALIDATION",
                "ERROR",
                validation_code=code if code in allowed else "RESULT_SCHEMA_INVALID",
            )
            raise
        scores = [
            {
                "candidate_id": str(p.candidate_id),
                "raw_score": p.probability,
                "score_type": "CHOICE_RELATIVE_PROBABILITY",
            }
            for p in choice_signal.probabilities
        ]
    else:
        if result.get("usage", {}).get("truncated") is not False:
            raise ValueError("WORKER_INPUT_COVERAGE_UNKNOWN")
        answers = result["answers"]
        if set(answers) != set(questions):
            raise ValueError("WORKER_OUTPUT_CANDIDATES_MISMATCH")
        scores = []
        for candidate in request.context.candidates:
            value = answers[str(candidate.candidate_id)]["noul"]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0 <= value <= 1
            ):
                raise ValueError("WORKER_SCORE_INVALID")
            scores.append({"candidate_id": str(candidate.candidate_id), "raw_score": float(value)})
    observer.emit("RESULT_VALIDATION", "END")
    output = {
        "input_sha256": request.context.digest,
        "model_sha256": request.plan.model.weights_sha256,
        "scores": scores,
        "initialization_ms": (loaded - started) * 1000,
        "inference_ms": (time.monotonic() - loaded) * 1000,
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "cpu_seconds": resource.getrusage(resource.RUSAGE_SELF).ru_utime
        + resource.getrusage(resource.RUSAGE_SELF).ru_stime,
    }
    if choice_signal is not None:
        output["choice_signal"] = choice_signal.model_dump(mode="json")
    return output


def main():
    # No site initialization/.pth execution before probes. Only immutable reviewed engine code.
    sys.path.insert(0, "/engine")
    # Pydantic is needed before parsing; its immutable runtime is supplied by the reviewed image.
    import sysconfig

    sys.path.append(sysconfig.get_path("purelib"))
    from adaptive_agent_harness.advisor.worker_files import implementation_hash
    from adaptive_agent_harness.contracts.laya_worker import WorkerOutput, WorkerRequest

    with Path("/input/request.json").open("rb") as stream:
        raw = stream.read(131073)
    if len(raw) > 131072:
        raise ValueError("WORKER_INPUT_LIMIT")
    payload = json.loads(raw)
    request = WorkerRequest.model_validate(payload["request"])
    if implementation_hash() != request.plan.implementation_sha256:
        raise ValueError("WORKER_CODE_CHANGED")
    if len(request.context.model_dump_json().encode()) > request.plan.max_input_bytes:
        raise ValueError("WORKER_INPUT_LIMIT")
    checks = probe(request, payload["host_user_namespace"])
    for item in request.plan.model_files:
        path = Path("/model") / item.path
        if path.is_symlink() or path.stat().st_size != item.size_bytes:
            raise ValueError("WORKER_MODEL_CHANGED")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if digest != item.sha256:
            raise ValueError("WORKER_MODEL_CHANGED")
    # Discard third-party prints and warnings rather than retaining raw model or filesystem logs.
    with (
        open(os.devnull, "w") as null,
        contextlib.redirect_stdout(null),
        contextlib.redirect_stderr(null),
    ):
        output = WorkerOutput.model_validate(infer(request))
    encoded = json.dumps(
        {
            "probe_passed": True,
            "worker_output": output.model_dump(mode="json"),
            "probe_checks": checks,
        }
    ).encode()
    if len(encoded) > request.plan.max_output_bytes:
        raise ValueError("WORKER_OUTPUT_LIMIT")
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    try:
        main()
    except MemoryError:
        sys.exit(71)
    except ModuleNotFoundError:
        sys.exit(72)
    except TimeoutError:
        sys.exit(73)
    except BaseException:
        print(json.dumps({"probe_passed": False, "worker_error": "WORKER_VALIDATION_FAILED"}))
        sys.exit(70)
