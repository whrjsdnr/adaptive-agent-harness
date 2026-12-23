"""Consumes a separately approved immutable review; never prepares/reapproves at execution."""

import hashlib
import json
import time
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts import (
    AgentProfile,
    HostProfile,
    ResourceLimits,
    TargetProfile,
    known,
)
from adaptive_agent_harness.contracts.managed_execution import (
    ManagedExecutionApproval,
    ManagedExecutionReceipt,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.real_execution import ManagedBaselineHandle
from adaptive_agent_harness.runtime.managed import ManagedDockerCLI, implementation_hash
from adaptive_agent_harness.storage.baseline import JsonResultStore

pytestmark = pytest.mark.real_runtime


@pytest.fixture(scope="module")
def review(request):
    if not request.config.getoption("--run-real-runtime"):
        pytest.skip("Exact review approval required before real Docker execution")
    path = request.config.getoption("--real-runtime-review")
    digest = request.config.getoption("--real-runtime-review-sha256")
    assert path and digest, "Explicit approval file and SHA-256 required"
    raw = Path(path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest, "Approved review changed"
    data = json.loads(raw)
    assert data["implementation_sha256"] == implementation_hash()
    assert set(data["cases"]) == {"normal", "nonzero", "timeout", "oom", "forced", "policy"}
    for name, expected in data["protected_files"].items():
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == expected
    return data


@pytest.mark.parametrize("mode", ["normal", "nonzero", "timeout", "oom", "forced", "policy"])
def test_real_process_host_lifecycle(review, mode):
    case = review["cases"][mode]
    permit = ManagedExecutionApproval.model_validate(case["approval"])
    output = Path(case["output"])
    # No overwrite/retry: every case has its own pre-reviewed UUID and private intent.
    output.mkdir(mode=0o700, exist_ok=False)
    limits = ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2)
    manager = HostHarnessManager(
        limits,
        availability=HostResourceAvailability(
            cpu_cores=known(1.0, "approved local pool"),
            ram_bytes=known(128 * 1024**2, "approved local pool"),
        ),
    )
    runtime = ManagedDockerCLI(permit, binary=review["docker_binary"])
    handle = ManagedBaselineHandle(
        package=Path(case["package"]),
        approval=permit,
        plan=BaselinePlan.model_validate(case["plan"]),
        agent=AgentProfile.model_validate(review["agent"]),
        host=HostProfile.model_validate(review["host"]),
        target=TargetProfile.model_validate(review["target"]),
        runtime=runtime,
        store=JsonResultStore(output),
        manager=manager,
    )
    before = {
        p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in review["protected_files"]
    }
    manager.submit(handle.request, handle)
    try:
        manager.dispatch_next()
        assert manager.resource_snapshot().reserved_cpu_cores == 1
        if mode == "forced":
            runtime.command(["kill", "--signal", "KILL", f"aah-{permit.run_id}"], cwd=Path("/"))
        deadline = time.monotonic() + 80
        while not handle._done.wait(0.1):
            assert time.monotonic() < deadline, "reviewed fixture exceeded deadline"
        receipt = handle.reconcile(manager)
        assert receipt is not None
        result = receipt.result
        assert result.runtime.cleanup_verified, result.runtime.cleanup_errors
        assert result.runtime.termination_confirmed
        assert manager.resource_snapshot().reserved_cpu_cores == 0
        assert result.runtime.limits_verified.value is True
        assert (
            ManagedExecutionReceipt.model_validate_json(
                (output / f"{permit.run_id}.receipt.json").read_bytes()
            )
            == receipt
        )
        if mode == "normal":
            assert result.runtime.exit_code.value == 0
            assert result.runtime.host_pid > 0
            assert result.runtime.cpu_seconds_observed is not None
            assert result.runtime.memory_bytes_samples
            assert result.benchmark.functional_validation.status == "PASS"
        elif mode == "policy":
            assert result.runtime.exit_code.value == 0, result.runtime.stderr
            assert json.loads(result.runtime.stdout)["policy"] == "checked"
        else:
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
    finally:
        if manager.resource_snapshot().reservations:
            manager.cancel(handle.request.request_id)
    assert {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in before} == before
