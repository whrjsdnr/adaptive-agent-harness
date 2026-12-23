"""Explicit local mutation commands, separate from the read-only management CLI.

This is a trusted local operator interface, not remote authentication. Approval
files never authorize themselves: the operator must supply their reviewed SHA.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel

from adaptive_agent_harness.cli import _Parser
from adaptive_agent_harness.contracts.connections import ConnectionBinding
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest
from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    IntegrationApproval,
    OnboardedAgent,
    PlatformConfiguration,
)
from adaptive_agent_harness.contracts.profiles import (
    HostProfile,
    OperationalRequirements,
    TargetProfile,
)
from adaptive_agent_harness.data import PreparedData
from adaptive_agent_harness.data.local import directory_fd
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.execution_review import accept_reviewed_request
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class OnboardingInput(BaseModel):
    model_config = {"extra": "forbid"}
    source: str
    host: HostProfile
    target: TargetProfile
    request: ContainerHarnessRequest
    requirements: OperationalRequirements
    output_root: str
    agent_id: UUID | None = None
    bindings: tuple[ConnectionBinding, ...] = ()
    prepared_data_directory: str | None = None


def _load(path, model, digest=None):
    path = Path(path).absolute()
    with directory_fd(path.parent):
        raw, _ = read_regular(path.parent, path.name, 16 * 1024**2)
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("REVIEW_SHA256_MISMATCH")
    return model.model_validate_json(raw)


def _write_new(path, payload):
    path = Path(path).absolute()
    with directory_fd(path.parent) as directory:
        fd = os.open(
            path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        with os.fdopen(fd, "w") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(directory)


def main(values: Sequence[str], *, progress: Callable[[dict], None] | None = None) -> int:
    parser = _Parser(prog="aah platform", description="명시적 로컬 변경·실행 인터페이스")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "onboard", "register", "submit", "run", "dispatch", "cancel", "reconcile"):
        leaf = sub.add_parser(name)
        leaf.add_argument("--db", required=True)
        if name == "init":
            leaf.add_argument("--configuration", required=True)
        elif name == "onboard":
            leaf.add_argument("--input", required=True)
            leaf.add_argument("--output", required=True)
        elif name == "register":
            leaf.add_argument("--registration", required=True)
        elif name in ("submit", "run", "dispatch"):
            leaf.add_argument("--request", required=True)
            leaf.add_argument("--approved-sha256", required=True)
            if name in ("run", "dispatch"):
                leaf.add_argument("--execute-approved", action="store_true", required=True)
        else:
            leaf.add_argument("--run-id", type=UUID, required=True)
            if name == "cancel":
                leaf.add_argument("--approval", required=True)
                leaf.add_argument("--approved-sha256", required=True)
    try:
        args = parser.parse_args(values)
        path = Path(args.db).absolute()
        if args.command == "init":
            configuration = _load(args.configuration, PlatformConfiguration)
            if path.exists():
                raise ValueError("DATABASE_ALREADY_EXISTS")
            with SQLiteHarnessStateStore(path) as store:
                available = sample_admission_pool(configuration.capacity, {})
                platform = IntegratedHarnessPlatform(store, configuration, availability=available)
                platform.close()
            output = {"state": "INITIALIZED", "execution": "NOT_STARTED"}
        else:
            if not path.exists():
                raise ValueError("DATABASE_NOT_INITIALIZED")
            with SQLiteHarnessStateStore(path) as store:
                platform = IntegratedHarnessPlatform.resume(store)
                try:
                    if args.command == "onboard":
                        request = _load(args.input, OnboardingInput)
                        record = PortingManager().onboard_agent(
                            Path(request.source),
                            host=request.host,
                            target=request.target,
                            request=request.request,
                            requirements=request.requirements,
                            output_root=Path(request.output_root),
                            agent_id=request.agent_id,
                            bindings=request.bindings,
                            prepared_data=PreparedData.load(Path(request.prepared_data_directory))
                            if request.prepared_data_directory
                            else None,
                        )
                        _write_new(args.output, record.model_dump_json(indent=2))
                        platform.register(record)
                        output = {
                            "harness_id": str(record.context.harness_id),
                            "verification": "STATIC_VERIFIED",
                            "blockers": record.blockers,
                            "execution": "NOT_STARTED",
                        }
                    elif args.command == "register":
                        record = _load(args.registration, OnboardedAgent)
                        output = {
                            "harness_id": str(platform.register(record)),
                            "execution": "NOT_STARTED",
                        }
                    elif args.command in ("submit", "run", "dispatch"):
                        request = _load(
                            args.request, IntegratedExecutionRequest, args.approved_sha256
                        )
                        request = accept_reviewed_request(
                            request,
                            review_sha256=args.approved_sha256,
                            actor_reference=f"local-uid-{os.getuid()}",
                        )
                        if args.command == "dispatch":
                            stored = platform._runs.get(request.context.run_id)
                            if stored is None or stored.execution != request:
                                raise ValueError("STORED_EXECUTION_REQUEST_MISMATCH")
                        else:
                            platform.submit(request)
                        output = {"run_id": str(request.context.run_id), "state": "QUEUED"}
                        if args.command in ("run", "dispatch"):
                            available = sample_admission_pool(
                                platform.configuration.capacity,
                                platform.host.resource_snapshot().reservations,
                            )
                            state = platform.dispatch_next(
                                availability=available, expected_run_id=request.context.run_id
                            )
                            if state is None:
                                output["state"] = "QUEUED"
                            else:
                                deadline = (
                                    time.monotonic()
                                    + request.baseline_plan.build_timeout_seconds
                                    + request.baseline_plan.timeout_seconds
                                    + 20
                                )
                                last_update = 0.0
                                while (receipt := platform.poll(request.context.run_id)) is None:
                                    platform.tick_reports()
                                    if (
                                        progress is not None
                                        and time.monotonic() - last_update >= 0.5
                                    ):
                                        queued = platform.host.status(state.request.request_id)
                                        progress(
                                            {
                                                "run_id": str(request.context.run_id),
                                                "scheduler_state": queued.state,
                                                "reservation_held": queued.reservation_held,
                                                "CPU": "UNKNOWN",
                                                "RAM": "UNKNOWN",
                                                "FPS": "UNKNOWN",
                                                "Latency": "UNKNOWN",
                                                "Cleanup": "UNKNOWN",
                                                "progress": "INDETERMINATE",
                                            }
                                        )
                                        last_update = time.monotonic()
                                    if time.monotonic() >= deadline:
                                        platform.cancel(request.context.run_id)
                                        raise ValueError("EXECUTION_RESULT_UNKNOWN")
                                    time.sleep(0.1)
                                output.update(
                                    state=platform.host.status(state.request.request_id).state,
                                    receipt_sha256=platform._runs[
                                        request.context.run_id
                                    ].receipt_sha256,
                                    benchmark_id=str(receipt.result.benchmark.benchmark_id),
                                    verification="CONTAINER_RECEIPT_RECORDED"
                                    if receipt.result.runtime.execution_started
                                    else "NOT_EXECUTED",
                                )
                    elif args.command == "cancel":
                        approval = _load(args.approval, IntegrationApproval, args.approved_sha256)
                        row = platform._runs[args.run_id]
                        if (
                            row.approval_consumed
                            and platform.host.status(row.queue_request.request_id).reservation_held
                        ):
                            result = platform.reconcile_runtime(
                                args.run_id, termination_approval=approval
                            )
                            output = {
                                "state": result.state,
                                "reservation_held": bool(
                                    platform.host.resource_snapshot().reservations.get(args.run_id)
                                ),
                            }
                        else:
                            result = platform.cancel(args.run_id, termination_approval=approval)
                            output = {
                                "state": result.state,
                                "reservation_held": result.reservation_held,
                            }
                    else:
                        receipt = platform.poll(args.run_id)
                        output = {
                            "run_id": str(args.run_id),
                            "receipt_found": receipt is not None,
                            "liveness": "UNKNOWN",
                            "automatic_execution": False,
                        }
                finally:
                    platform.close()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, RuntimeError):
        # Never echo untrusted source/Tool errors, credentials or approval payloads.
        print(
            json.dumps({"error": "PLATFORM_OPERATION_BLOCKED", "phase6a": "BLOCKED/INCONCLUSIVE"})
        )
        return 2
