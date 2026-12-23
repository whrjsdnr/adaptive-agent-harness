"""Opt-in actual Docker isolation, minimal fixtures only; no installs or SOC builds."""

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.fixtures.secure_build_case import fixture_plan

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.wheel_build import SourceBuildApproval
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.runtime.build_sandbox import DockerBuildSandbox

pytestmark = pytest.mark.build_sandbox


@pytest.fixture(autouse=True)
def restrictive_caller_umask():
    previous = os.umask(0o077)
    try:
        yield
    finally:
        current = os.umask(previous)
        assert current == 0o077


@pytest.mark.parametrize(
    "mode", ["success", "boundary", "pids", "fail", "timeout", "oom", "cpu", "tamper", "credential"]
)
def test_actual_fixture_sandbox(tmp_path, mode):
    plan = fixture_plan(
        tmp_path,
        mode,
        timeout=3 if mode == "timeout" else 20,
        cpu_seconds=1 if mode == "cpu" else 5,
    )
    approval = SourceBuildApproval(
        approved_by="user-authorized minimal sandbox fixture only",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )
    result = SecureSourceBuildExecutor().execute(plan, approval)
    assert result.cleanup_verified is True
    assert result.result.original_integrity_verified
    if mode in ("success", "boundary", "pids", "credential"):
        assert result.result.state == "VERIFIED_ARTIFACT", result.model_dump()
        assert all(result.probe_checks.values()) and result.probe_checks
        assert Path(result.artifact_path).is_file()
        if mode == "credential":
            assert "SENSITIVE_BUILD_OUTPUT_WITHHELD" in result.stdout
        if mode == "pids":
            assert "PID_LIMIT_OBSERVED" in result.stdout
        if mode == "boundary":
            assert "SOURCE_AND_NETWORK_DENIED" in result.stdout
    else:
        assert result.result.state == "FAILED", result.model_dump()
        assert result.artifact_path is None
        if mode == "timeout":
            assert result.timeout
        if mode == "oom":
            assert result.oom_killed
        if mode == "fail":
            assert result.backend_exit_code == 7 and "fixture build failed" in result.stderr
        if mode == "cpu":
            assert result.backend_exit_code in (-9, -24)
        if mode == "tamper":
            assert result.result.error_code == "BUILT_WHEEL_SOURCE_MISMATCH"


def test_actual_approved_fixture_pth_trial(tmp_path):
    from tests.fixtures.secure_build_case import fixture_pth_plan

    from adaptive_agent_harness.contracts.secure_build import PthTrialApproval
    from adaptive_agent_harness.porting.secure_build import PthStartupValidator

    wheels, output, plan = fixture_pth_plan(tmp_path)
    approval = PthTrialApproval(
        approved_by="user-authorized minimal fixture startup only",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )
    result = PthStartupValidator().execute(plan, approval, wheel_root=wheels, output_root=output)
    assert result.status == "PASS", Path(result.evidence_reference).read_text()
    assert result.runtime_sha256 == plan.exception.runtime_sha256
    report = __import__("json").loads(Path(result.evidence_reference).read_bytes())
    assert report["cleanup_verified"] and report["probe_passed"]
    assert report["meta_path_added"] == ["fixture_hook.Finder"]


def test_actual_failed_probe_never_starts_backend(tmp_path):
    base = fixture_plan(tmp_path)
    sandbox = base.sandbox.model_copy(update={"python_version": "3.12.14"})
    executor = SecureSourceBuildExecutor()
    plan = executor.prepare(base.build, sandbox)
    approval = SourceBuildApproval(
        approved_by="deliberate fixture probe rejection",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )
    result = executor.execute(plan, approval)
    assert result.result.state == "FAILED" and result.backend_exit_code is None
    assert result.cleanup_verified and not result.probe_checks.get("python", True)
    assert result.artifact_path is None


def test_actual_private_staging_readable_at_real_build_resource_limits(tmp_path):
    base = fixture_plan(tmp_path, timeout=120)
    sandbox = base.sandbox.model_copy(update={"ram_bytes": 512 * 1024**2})
    observed = {}

    class ObserveSandbox(DockerBuildSandbox):
        def run(self, root, spec, mode):
            report = super().run(root, spec, mode)
            observed.update(
                {str(p.relative_to(root)): stat.S_IMODE(p.stat().st_mode) for p in root.rglob("*")}
            )
            assert stat.S_IMODE(root.stat().st_mode) == 0o700
            assert stat.S_IMODE(root.parent.stat().st_mode) == 0o700
            return report

    executor = SecureSourceBuildExecutor(runtime=ObserveSandbox())
    plan = executor.prepare(base.build, sandbox)
    approval = SourceBuildApproval(
        approved_by="user-authorized restrictive umask minimal fixture only",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )
    result = executor.execute(plan, approval)
    assert result.result.state == "VERIFIED_ARTIFACT", result.model_dump()
    assert result.backend_exit_code == result.container_exit_code == 0
    assert result.cleanup_verified and all(result.probe_checks.values())
    for name in ("source", "source/src", "source/src/demo", "backend", "driver"):
        assert observed[name] == 0o755
    assert observed["source/src/demo/__init__.py"] == observed["driver/runner.py"] == 0o444
    assert observed["backend/uv-build"] == 0o555
    assert result.result.original_integrity_verified
    assert not list(Path(plan.build.request.output_root).rglob("runner.py"))
