"""Approval-bound, one-shot worker orchestration using existing Host and SQLite machinery."""

import json
import os
import shutil
import signal
import threading
import time
from pathlib import Path
from threading import Lock

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.laya_worker import (
    WorkerAudit,
    WorkerEvent,
    WorkerOutput,
    WorkerReceipt,
    WorkerRequest,
    WorkerState,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.runtime.laya_sandbox import DockerLayaWorkerSandbox
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

from .worker_files import implementation_hash, snapshot_engine, snapshot_model


class WorkerHandle:
    def __init__(self, backend, request, stage):
        self.backend, self.request, self.stage = backend, request, stage
        self.report = None
        self.started = False

    def start(self):
        self.started = True
        from .time_budget import bounded

        with bounded(self.request.plan.timeout_seconds):
            self.report = self.backend.run(self.request, self.stage)

    def stop(self):
        # Never launch a second termination command, inference or automatic recovery here.
        return self.report is not None and self.report.get("cleanup_verified") is True


class LayaWorkerExecutor:
    request_type = WorkerRequest
    output_type = WorkerOutput
    execution_scope = None

    @staticmethod
    def ram_budget(request):
        return request.plan.sandbox.ram_bytes

    def validate_runtime(self, request):
        pass  # Managed runtime validation remains in the Docker backend preflight/probe.

    def stage_inputs(self, request, stage):
        snapshot_model(request.plan, stage / "model")
        snapshot_engine(stage / "engine", request.plan.implementation_sha256)

    def preparation_events(self):
        return None

    def preserve_result(self, request, approval, report, status, output_identity):
        return None  # Personal-only extension; Managed execution is unchanged.

    @staticmethod
    def verified_report(report):
        return report.get("host_policy_verified") is True and report.get("probe_passed") is True

    def __init__(
        self, manager: HostHarnessManager, *, backend=None, admission=sample_admission_pool
    ):
        if manager.max_concurrent != 1:
            raise ValueError("WORKER_SINGLE_HOST_SLOT_REQUIRED")
        self.manager = manager
        self.backend = backend or DockerLayaWorkerSandbox()
        self.admission = admission
        self._lock = Lock()

    def run(self, request: WorkerRequest, approval: IntegrationApproval) -> WorkerReceipt:
        request = self.request_type.model_validate_json(request.model_dump_json())
        approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
        approval.require(IntegrationAction.TOOL, request.digest)
        if (
            os.name != "posix"
            or not hasattr(signal, "setitimer")
            or threading.current_thread() is not threading.main_thread()
        ):
            raise ValueError("WORKER_DEADLINE_BACKEND_REQUIRED")
        if os.geteuid() == 0:
            raise ValueError("WORKER_UNPRIVILEGED_CALLER_REQUIRED")
        if request.plan.implementation_sha256 != implementation_hash():
            raise ValueError("WORKER_IMPLEMENTATION_CHANGED")
        self.validate_runtime(request)
        if len(request.context.model_dump_json().encode()) > request.plan.max_input_bytes:
            raise ValueError("WORKER_INPUT_LIMIT")
        if len(request.model_dump_json().encode()) > 120000:
            raise ValueError("WORKER_ENVELOPE_LIMIT")
        output, ledger = Path(request.output_root), Path(request.ledger_path)
        source = Path(request.plan.model_root)
        for path in (output, ledger, source):
            no_symlink_ancestors(path)
        parent = output.parent.stat()
        if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
            raise ValueError("WORKER_PRIVATE_OUTPUT_PARENT_REQUIRED")
        if (
            output.exists()
            or output == source
            or output.is_relative_to(source)
            or source.is_relative_to(output)
        ):
            raise ValueError("WORKER_OUTPUT_CONFLICT")
        if ledger.is_relative_to(output) or ledger.is_relative_to(source):
            raise ValueError("WORKER_LEDGER_OVERLAP")
        if not self._lock.acquire(blocking=False):
            raise ValueError("WORKER_BUSY")
        try:
            with SQLiteHarnessStateStore(ledger) as store:
                state = store.load() or WorkerState()
                if not isinstance(state, WorkerState):
                    raise ValueError("WORKER_LEDGER_KIND_MISMATCH")
                if state.held_request is not None:
                    raise ValueError("WORKER_TERMINATION_UNKNOWN")
                if (
                    request.plan.request_id in state.used_requests
                    or approval.approval_id in state.used_approvals
                ):
                    raise ValueError("WORKER_ALREADY_ATTEMPTED")
                limits = ResourceLimits(cpu_cores=1, ram_bytes=self.ram_budget(request))
                event = WorkerEvent(
                    sequence=len(state.reports.audit) + 1,
                    kind="RESERVED",
                    subject_sha256=request.digest,
                )
                state = WorkerState(
                    used_requests=(*state.used_requests, request.plan.request_id),
                    used_approvals=(*state.used_approvals, approval.approval_id),
                    held_request=request.plan.request_id,
                    held_limits=limits,
                    receipts=state.receipts,
                    reports=WorkerAudit(audit=(*state.reports.audit, event)),
                )
                store.save(state, operation="BEFORE_START")
                return self._execute(request, approval, store, state, limits)
        finally:
            self._lock.release()

    def validate_output(self, request, result):
        if result.choice_signal is not None:
            from .laya_choice import validate_choice_binding

            validate_choice_binding(request.context, request.plan.model, result.choice_signal)
        ids = [s.candidate_id for s in result.scores]
        if (
            result.input_sha256 != request.context.digest
            or result.model_sha256 != request.plan.model.weights_sha256
            or len(ids) != len(request.context.candidates)
            or set(ids) != {c.candidate_id for c in request.context.candidates}
        ):
            raise ValueError("WORKER_OUTPUT_EVIDENCE_CHANGED")

    def _execute(self, request, approval, store, state, limits):
        started = time.monotonic()
        output, stage = Path(request.output_root), Path(request.output_root) / "stage"
        handle = WorkerHandle(self.backend, request, stage)
        status, result, report = "BLOCKED", None, {}
        clean, reserved = True, False
        output_identity = stage_identity = None
        try:
            self.manager.update_availability(
                self.admission(
                    self.manager.capacity, dict(self.manager.resource_snapshot().reservations)
                )
            )
            available = self.manager.resource_snapshot().remaining_ram_bytes
            if (
                available is None
                or available < limits.ram_bytes + request.plan.reserve_headroom_bytes
            ):
                raise ValueError("WORKER_MEMORY_HEADROOM_UNKNOWN_OR_INSUFFICIENT")
            if (
                shutil.disk_usage(output.parent).free
                < sum(f.size_bytes for f in request.plan.model_files) + 1024**3
            ):
                raise ValueError("WORKER_STAGING_DISK_INSUFFICIENT")
            output.mkdir(mode=0o700)
            output_identity = (output.stat().st_dev, output.stat().st_ino)
            stage.mkdir(mode=0o700)
            stage_identity = (stage.stat().st_dev, stage.stat().st_ino)
            (stage / "input").mkdir(mode=0o755)
            if not Path(request.plan.model_root).is_dir():
                raise FileNotFoundError()
            self.stage_inputs(request, stage)
            self.manager.start(request.plan.request_id, limits, handle)
            reserved = True
            report = handle.report or {}
            clean = report.get("cleanup_verified") is True
            if not clean:
                status = "CLEANUP_UNKNOWN"
            elif report.get("oom_killed") is True:
                status = "OOM"
            elif report.get("memory_threshold_exceeded") is True:
                status = "MEMORY_LIMIT_EXCEEDED"
            elif report.get("timeout") is True:
                status = "TIMEOUT"
            elif report.get("container_exit_code") == 73:
                status = "TIMEOUT"
            elif report.get("container_exit_code") == 71:
                status = "OOM"
            elif report.get("container_exit_code") == 72:
                status = "MODEL_MISSING"
            elif report.get("container_exit_code") == 70:
                status = "BLOCKED"
            elif report.get("container_exit_code") != 0:
                status = "PROCESS_FAILED"
            elif not self.verified_report(report):
                status = "BLOCKED"
            else:
                raw = report.get("worker_output")
                if len(json.dumps(raw, allow_nan=False).encode()) > request.plan.max_output_bytes:
                    raise ValueError("WORKER_OUTPUT_LIMIT")
                result = self.output_type.model_validate(raw)
                self.validate_output(request, result)
                status = "SUCCESS"
        except FileNotFoundError:
            status = "MODEL_MISSING"
        except MemoryError:
            status = "OOM"
        except TimeoutError:
            status = "TIMEOUT"
            if handle.report and handle.report.get("diagnostics"):
                handle.report["diagnostics"]["timeout_source"] = "HOST_DEADLINE"
        except Exception as error:
            safe = getattr(error, "code", "")
            if safe == "COMMAND_TIMEOUT":
                status = "TIMEOUT"
            elif safe == "SANDBOX_CLEANUP_UNKNOWN":
                status = "CLEANUP_UNKNOWN"
            elif isinstance(error, ValueError) and str(error).startswith("WORKER_MODEL"):
                status = "HASH_MISMATCH"
            else:
                status = "OUTPUT_INVALID" if handle.started else "BLOCKED"
        finally:
            # A Host/start deadline can unwind after the backend produced its
            # bounded observation. Preserve that evidence in the failure Receipt.
            report = handle.report or report
            if report.get("diagnostics") is not None and output_identity is not None:
                from .worker_diagnostics import persist_diagnostics

                try:
                    persist_diagnostics(output, output_identity, report["diagnostics"])
                except (OSError, ValueError):
                    # Observation loss cannot become success or prevent process cleanup.
                    report["diagnostics"] = {"status": "INVALID"}
                    status, result = "OUTPUT_INVALID", None
            if handle.started:
                clean = handle.stop()
            if clean and stage_identity is not None:
                try:
                    no_symlink_ancestors(stage)
                    info = stage.stat()
                    if (info.st_dev, info.st_ino) != stage_identity:
                        raise OSError("WORKER_STAGE_CHANGED")
                    shutil.rmtree(stage)
                except (OSError, ValueError):
                    clean = False
            held = request.plan.request_id in self.manager.resource_snapshot().reservations
            if held and clean:
                # Host Manager releases only after the backend has confirmed process removal.
                self.manager.stop(request.plan.request_id)
            elif held:
                self.manager.mark_unknown(request.plan.request_id)
            reserved = request.plan.request_id in self.manager.resource_snapshot().reservations
        worker_status = status
        if not clean:
            status = (
                "BLOCKED"
                if self.execution_scope == "PERSONAL_CPU_PROCESS"
                and report.get("local_memory_observation") is not None
                else "CLEANUP_UNKNOWN"
            )
            result = None
        if status != "SUCCESS":
            result = None
        preserved = None
        try:
            preserved = self.preserve_result(request, approval, report, status, output_identity)
            if preserved and "RESULT_QUARANTINED" in preserved["states"]:
                if status == "SUCCESS":
                    status = "BLOCKED"
                result = None
        except (OSError, ValueError):
            status, result = "BLOCKED", None
        receipt = WorkerReceipt(
            preserved_result=preserved,
            request_id=request.plan.request_id,
            request_sha256=request.digest,
            input_sha256=request.context.digest,
            model=request.plan.model,
            approval_id=approval.approval_id,
            status=status,
            worker_status=worker_status,
            output=result,
            elapsed_ms=(time.monotonic() - started) * 1000,
            process_attempted=handle.started,
            process_started=True if result is not None else None if handle.started else False,
            cleanup_confirmed=clean,
            reservation_held=reserved,
            exit_code=report.get("container_exit_code"),
            evidence_kind=self.backend.evidence_kind,
            execution_scope=self.execution_scope,
            memory_observation=report.get("memory_observation"),
            local_memory_observation=report.get("local_memory_observation"),
            diagnostics=report.get("diagnostics"),
            preparation_events=self.preparation_events(),
        )
        event = WorkerEvent(
            sequence=len(state.reports.audit) + 1,
            kind="RESULT",
            subject_sha256=request.digest,
            result_sha256=content_hash(receipt.model_dump(mode="json")),
        )
        updated = WorkerState(
            used_requests=state.used_requests,
            used_approvals=state.used_approvals,
            held_request=request.plan.request_id if reserved or not clean else None,
            held_limits=limits if reserved or not clean else None,
            receipts=(*state.receipts, receipt),
            reports=WorkerAudit(audit=(*state.reports.audit, event)),
        )
        if output_identity is not None:
            no_symlink_ancestors(output)
            fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) != output_identity:
                    raise ValueError("WORKER_OUTPUT_CHANGED")
                receipt_fd = os.open(
                    "receipt.json",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=fd,
                )
                with os.fdopen(receipt_fd, "w") as f:
                    f.write(receipt.model_dump_json(indent=2) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            finally:
                os.close(fd)
        store.save(updated, operation="CHECKPOINT")
        return receipt
