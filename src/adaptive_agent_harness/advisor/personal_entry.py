"""Fixed Personal CPU child; no inference runs on import. This process is not a sandbox."""

import contextlib
import json
import os
import resource
import sys
from pathlib import Path


def main():
    # Parent verifies the selected memory guard before releasing one byte.
    # No package/model imports occur before this gate.
    gate = int(os.environ.pop("AAH_LAYA_START_FD"))
    try:
        if os.read(gate, 1) != b"1":
            raise ValueError("PERSONAL_LAYA_MEMORY_GATE_DENIED")
    finally:
        os.close(gate)
    stage = Path.cwd()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (32768, 32768))
    resource.setrlimit(resource.RLIMIT_CPU, (30, 90))
    sys.path.insert(0, str(stage / "engine"))
    # -S avoids executing startup hooks; dependencies come only from this venv.
    # Python 3.12 -S does not adjust sys.prefix for a venv. Preserve the invoked
    # bin/python path instead of resolving its link into the shared uv Runtime.
    environment = Path(sys.executable).absolute().parent.parent
    sys.path.append(str(environment / "lib/python3.12/site-packages"))
    from adaptive_agent_harness.advisor.worker_diagnostics import StageObserver
    from adaptive_agent_harness.advisor.worker_entry import infer, initialize_only
    from adaptive_agent_harness.advisor.worker_files import implementation_hash
    from adaptive_agent_harness.contracts.laya_worker import InitializationOutput, WorkerOutput
    from adaptive_agent_harness.contracts.personal_laya import (
        PersonalLayaChoiceRequest,
        PersonalLayaInitializationRequest,
        PersonalLayaRequest,
    )

    observer = StageObserver(
        fd=int(os.environ.pop("AAH_LAYA_DIAGNOSTIC_FD")),
        origin_ns=int(os.environ.pop("AAH_LAYA_DIAGNOSTIC_ORIGIN_NS")),
    )
    observer.emit("CHILD_VALIDATION", "START")
    raw = (stage / "input/request.json").read_bytes()
    if len(raw) > 120000:
        raise ValueError("PERSONAL_LAYA_INPUT_LIMIT")
    payload = json.loads(raw)
    initialization_only = (
        payload.get("plan", {}).get("operation") == "PERSONAL_LAYA_CPU_INITIALIZE_ONCE"
    )
    choice_only = payload.get("plan", {}).get("operation") == "PERSONAL_LAYA_CPU_CHOICE_ONCE"
    request_type = (
        PersonalLayaChoiceRequest
        if choice_only
        else PersonalLayaInitializationRequest
        if initialization_only
        else PersonalLayaRequest
    )
    request = request_type.model_validate(payload)
    from adaptive_agent_harness.advisor.time_budget import bounded

    budget = getattr(request.plan, "time_budget", None)
    cpu_limit = budget.cpu_time_seconds if budget else 30
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    try:
        with (
            bounded(budget.child_validation_seconds) if budget else contextlib.nullcontext(),
            observer.stage("CHILD_RUNTIME_VERIFICATION"),
        ):
            if (
                str(environment) != request.plan.environment_root
                or sys.version_info[:2] != (3, 12)
                or implementation_hash() != request.plan.implementation_sha256
            ):
                raise ValueError("PERSONAL_LAYA_RUNTIME_CHANGED")
    except TimeoutError as error:
        observer.emit(
            "CHILD_RUNTIME_VERIFICATION",
            "TIMEOUT",
            "CHILD_VALIDATION_DEADLINE"
            if str(error) in ("INTERACTIVE_TOOL_TIMEOUT", "ADVISOR_OUTER_DEADLINE_EXPIRED")
            else "CHILD_TIMEOUT_UNKNOWN",
        )
        raise
    from adaptive_agent_harness.advisor.model_guard import verified_model

    model = stage / "model"
    with contextlib.ExitStack() as model_stack:
        try:
            with (
                bounded(budget.model_verification_seconds) if budget else contextlib.nullcontext(),
                observer.stage("MODEL_FILE_VERIFICATION"),
            ):
                guard = model_stack.enter_context(verified_model(request.plan, model, observer))
        except TimeoutError as error:
            observer.emit(
                "MODEL_FILE_VERIFICATION",
                "TIMEOUT",
                "MODEL_VERIFICATION_DEADLINE"
                if str(error) in ("INTERACTIVE_TOOL_TIMEOUT", "ADVISOR_OUTER_DEADLINE_EXPIRED")
                else "CHILD_TIMEOUT_UNKNOWN",
            )
            raise
        observer.emit("CHILD_VALIDATION", "END")
        with (
            open(os.devnull, "w") as null,
            contextlib.redirect_stdout(null),
            contextlib.redirect_stderr(null),
        ):
            if initialization_only:
                output = InitializationOutput.model_validate(
                    initialize_only(request, model_root=str(model), observer=observer)
                )
            else:
                raw_output = infer(request, model_root=str(model), observer=observer)
                if choice_only:
                    raw_output["model_binding"] = guard.binding.model_dump(mode="json")
                output = WorkerOutput.model_validate(raw_output)
        # A replaced path/modified file cannot become an accepted model result.
        guard.check()
    encoded = output.model_dump_json().encode()
    if len(encoded) > request.plan.max_output_bytes:
        raise ValueError("PERSONAL_LAYA_OUTPUT_LIMIT")
    with observer.stage("RESULT_RETURN"):
        sys.stdout.buffer.write(encoded)
        sys.stdout.buffer.flush()
    os.close(observer.fd)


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
        sys.exit(70)
