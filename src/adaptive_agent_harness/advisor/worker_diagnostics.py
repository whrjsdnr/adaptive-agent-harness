"""Bounded, allowlisted phase observations. No model data or exception text is recorded."""

import importlib
import os
import time
from contextlib import contextmanager

from adaptive_agent_harness.contracts.laya_worker import WorkerStageEvent
from adaptive_agent_harness.harness._utils import read_regular


class StageObserver:
    def __init__(self, fd=None, origin_ns=None):
        self.fd = fd
        self.origin_ns = time.monotonic_ns() if origin_ns is None else origin_ns
        self.count = 0

    def emit(self, stage, event, timeout_source=None, *, validation_code=None):
        if self.fd is None:
            return
        item = WorkerStageEvent(
            stage=stage,
            event=event,
            elapsed_ms=max(0, (time.monotonic_ns() - self.origin_ns) / 1e6),
            timeout_source=timeout_source,
            validation_code=validation_code,
        )
        self.count += 1
        if self.count > 64:
            raise ValueError("WORKER_DIAGNOSTICS_LIMIT")
        data = (item.model_dump_json() + "\n").encode()
        if os.write(self.fd, data) != len(data):
            raise ValueError("WORKER_DIAGNOSTICS_WRITE_FAILED")

    @contextmanager
    def stage(self, stage):
        self.emit(stage, "START")
        yield
        # A failed/terminated stage deliberately has no END.
        self.emit(stage, "END")


def read_events(stage):
    """Retain a valid prefix after termination; never retain unvalidated/raw content."""
    events = []
    status = "VALID"
    try:
        raw, _ = read_regular(stage, "diagnostics.jsonl", 65536, reject_hardlinks=True)
        lines = raw.splitlines(keepends=True)
        if len(lines) > 128:
            raise ValueError("WORKER_DIAGNOSTICS_LIMIT")
        for line in lines:
            if not line.endswith(b"\n"):
                status = "TRUNCATED"
                break
            item = WorkerStageEvent.model_validate_json(line)
            events.append(item)
    except (OSError, ValueError):
        status = "INVALID"
    # Shared monotonic origin; append order can differ under process scheduling.
    return status, sorted(events, key=lambda e: e.elapsed_ms)


@contextmanager
def loading_observations(observer):
    """Scoped wrappers in the sole approved child. No vendor files are changed.

    Pinned Laya 0.4.12 calls these functions during Agent construction. Restore
    them even on failure; parameters, results and exceptions pass through untouched.
    Never invoke this context in the AAH parent or without approved model execution.
    """
    if observer.fd is None:
        yield
        return
    agent = importlib.import_module("laya.agent")
    safetensors = importlib.import_module("safetensors.torch")
    originals = []
    try:
        for module, name, stage in (
            (agent, "_load_tokenizer", "TOKENIZER_INITIALIZATION"),
            (agent, "build_model", "MODEL_CONFIGURATION"),
            (safetensors, "load_file", "SAFETENSORS_LOADING"),
        ):
            original = getattr(module, name)
            if not callable(original):
                raise ValueError("WORKER_DIAGNOSTIC_LOADING_API_CHANGED")

            def observed(*args, _fn=original, _stage=stage, **kwargs):
                with observer.stage(_stage):
                    return _fn(*args, **kwargs)

            originals.append((module, name, original))
            setattr(module, name, observed)
        yield
    finally:
        for module, name, original in reversed(originals):
            setattr(module, name, original)


def persist_diagnostics(output, identity, value):
    """Keep a validated sidecar even if later receipt/checkpoint persistence fails."""
    from adaptive_agent_harness.contracts.laya_worker import PersonalWorkerDiagnostics
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    data = PersonalWorkerDiagnostics.model_validate(value).model_dump_json().encode() + b"\n"
    if len(data) > 65536:
        raise ValueError("WORKER_DIAGNOSTICS_LIMIT")
    no_symlink_ancestors(output)
    fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != identity:
            raise ValueError("WORKER_OUTPUT_CHANGED")
        target = os.open(
            "diagnostics.json",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=fd,
        )
        with os.fdopen(target, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)
