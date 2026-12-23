"""Explicitly approved real Host/SQLite baseline, never enabled by the offline suite."""

import hashlib
import json
import time
from pathlib import Path

import pytest

from adaptive_agent_harness.cli import main as cli_main
from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    OnboardedAgent,
    PlatformConfiguration,
)
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionReceipt
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.execution_review import accept_reviewed_request
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

pytestmark = pytest.mark.platform_runtime


def test_approved_integrated_baseline_once(request):
    """Nine unique runs; expected negative outcomes are evidence, unexpected failures stop."""
    path = request.config.getoption("--platform-runtime-review")
    digest = request.config.getoption("--platform-runtime-review-sha256")
    assert path and digest, "Exact operator-reviewed file and SHA required"
    raw = Path(path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest, "Reviewed file changed"
    review = json.loads(raw)
    assert review["stage"] == "8B_BASELINE_HOST_SQLITE_INTEGRATION"
    assert review["implementation_sha256"] == implementation_hash()
    assert len(review["tickets"]) == 9
    for name, expected in review["protected_files"].items():
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == expected
    registration = OnboardedAgent.model_validate(review["registration"])
    configuration = PlatformConfiguration.model_validate(review["configuration"])
    execution_root = Path(review["execution_root"])
    execution_root.mkdir(mode=0o700, exist_ok=False)  # Durable once-only whole-review claim.
    store = SQLiteHarnessStateStore(execution_root / "central.sqlite")
    availability = sample_admission_pool(configuration.capacity, {})
    platform = IntegratedHarnessPlatform(
        store, configuration, availability=availability, host_id=registration.host.host_id
    )
    for raw_registration in review["registrations"]:
        enrolled = OnboardedAgent.model_validate(raw_registration)
        platform.register(enrolled)
        verify_onboarding(platform.porting, enrolled)
    outcomes = []
    deadline = time.monotonic() + 230  # Leave the reviewed parent timeout time for cleanup.
    current = None
    try:
        for index, case in enumerate(review["tickets"]):
            draft = IntegratedExecutionRequest.model_validate(case["request"])
            assert (
                time.monotonic()
                + draft.baseline_plan.build_timeout_seconds
                + draft.baseline_plan.timeout_seconds
                + 30
                < deadline
            )
            ticket = accept_reviewed_request(
                draft, review_sha256=digest, actor_reference="explicit Phase 8B review approval"
            )
            assert ticket.context.source_sha256 == registration.context.source_sha256
            output = Path(ticket.output_directory)
            output.mkdir(mode=0o700, exist_ok=False)
            current = ticket.context.run_id
            mode = case["mode"]
            if index == 0:
                platform.close()
                store.close()
                request_file = Path(case["request_file"])
                assert (
                    hashlib.sha256(request_file.read_bytes()).hexdigest()
                    == case["request_file_sha256"]
                )
                cli_code = cli_main(
                    [
                        "platform",
                        "run",
                        "--db",
                        str(execution_root / "central.sqlite"),
                        "--request",
                        str(request_file),
                        "--approved-sha256",
                        case["request_file_sha256"],
                        "--execute-approved",
                    ]
                )
                store = SQLiteHarnessStateStore(execution_root / "central.sqlite")
                platform = IntegratedHarnessPlatform.resume(store)
                assert cli_code == 0
                receipt = ManagedExecutionReceipt.model_validate_json(
                    (output / f"{current}.receipt.json").read_bytes()
                )
                assert platform.baseline_results((current,)) == (receipt.result,)
                result = receipt.result
                assert result.runtime.execution_started and result.runtime.termination_confirmed
                assert result.runtime.cleanup_verified and not result.runtime.cleanup_errors
                assert result.benchmark.functional_validation.status == "PASS"
                assert not platform.host.resource_snapshot().reservations
                saved = platform.store.load()
                outcomes.append(
                    {
                        "run_id": str(current),
                        "mode": mode,
                        "benchmark": result.benchmark.model_dump(mode="json"),
                        "receipt_sha256": saved.runs[-1].receipt_sha256,
                        "cleanup": "CONFIRMED",
                        "entrypoint": "LOCAL_CLI",
                    }
                )
                current = None
                continue
            queue_id = platform.submit(ticket)
            selected = platform.dispatch_next(
                expected_run_id=current,
                availability=sample_admission_pool(
                    configuration.capacity, platform.host.resource_snapshot().reservations
                ),
            )
            assert selected is not None, "Current available resources do not permit this run"
            assert selected.request.request_id == queue_id
            if mode == "forced":
                platform.cancel(current)
            while (receipt := platform.poll(current)) is None:
                assert time.monotonic() < deadline, "Reviewed overall deadline exceeded"
                time.sleep(0.1)
            result = receipt.result
            assert result.runtime.execution_started and result.runtime.termination_confirmed
            assert result.runtime.cleanup_verified and not result.runtime.cleanup_errors
            assert result.runtime.limits_verified.value is True
            if mode in ("normal", "policy"):
                assert result.runtime.exit_code.value == 0
                if mode == "normal":
                    assert result.benchmark.functional_validation.status == "PASS"
                    assert result.runtime.cpu_seconds_observed is not None
                    assert result.runtime.memory_bytes_samples
                else:
                    assert json.loads(result.runtime.stdout)["policy"] == "checked"
                    assert result.benchmark.functional_validation.status == "UNKNOWN"
            else:
                assert result.runtime.exit_code.value in (
                    (7,) if mode == "nonzero" else (137, 143) if mode == "forced" else (137,)
                )
                assert (
                    result.runtime.error_code
                    == {
                        "nonzero": "NONZERO_EXIT",
                        "timeout": "TIMEOUT",
                        "oom": "OOM",
                        "forced": "NONZERO_EXIT",
                    }[mode]
                )
                assert result.benchmark.functional_validation.status == "FAIL"
                if mode == "oom":
                    assert result.runtime.oom_killed.value is True
                if mode == "timeout":
                    assert result.runtime.timed_out
            if mode == "normal":
                assert result.runtime.host_pid is not None and result.runtime.host_pid > 0
            elif result.runtime.host_pid is not None:
                assert result.runtime.host_pid > 0
            assert not platform.host.resource_snapshot().reservations
            assert platform.baseline_results((current,)) == (result,)
            assert platform.execution_context(current).verification_level == "CONTAINER_VERIFIED"
            saved = platform.store.load()
            assert saved.runs[-1].approval_consumed and saved.runs[-1].receipt_sha256
            outcomes.append(
                {
                    "run_id": str(current),
                    "mode": mode,
                    "benchmark": result.benchmark.model_dump(mode="json"),
                    "receipt_sha256": saved.runs[-1].receipt_sha256,
                    "cleanup": "CONFIRMED",
                }
            )
            current = None
        assert [o["benchmark"]["conditions"]["warmup"] for o in outcomes[:4]] == [
            True,
            False,
            False,
            False,
        ]
        assert len({o["run_id"] for o in outcomes}) == 9
    finally:
        if current is not None and platform.host.resource_snapshot().reservations.get(current):
            platform.cancel(current)
        platform.close()
        store.close()
    with SQLiteHarnessStateStore(execution_root / "central.sqlite", read_only=True) as read_only:
        state = read_only.load()  # Hash/audit/transaction verification, no recovery or migration.
        assert len(state.runs) == 9 and not state.host.reservations
        assert state.reports.audit
    for name, expected in review["protected_files"].items():
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == expected
    with (execution_root / "outcome.json").open("x") as stream:
        json.dump(
            {
                "scope": "NINE_REAL_CONTAINER_BASELINE_AND_FAILURE_TRIALS",
                "review_sha256": digest,
                "outcomes": outcomes,
                "optimization": "NOT_TESTED",
                "soc": "BLOCKED/INCONCLUSIVE",
                "server": "NOT_TESTED",
            },
            stream,
            indent=2,
        )
