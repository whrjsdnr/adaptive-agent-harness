"""Explicit Docker installation-only fixture. Never use SOC/SDK/data/model wheels."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.fixtures.offline_installation_case import (
    fixture_batches,
    sha,
    write_batch_wheels,
    write_fixture_wheel,
)
from tests.fixtures.secure_build_case import IMAGE
from tests.unit.test_environment_provisioning import environment_case as environment_case

from adaptive_agent_harness.contracts import ResourceLimits
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.offline_execution import OfflineInstallationApproval
from adaptive_agent_harness.contracts.secure_build import BuildSandbox
from adaptive_agent_harness.porting.offline_installation import SecureOfflineInstallationExecutor
from adaptive_agent_harness.porting.provisioning import EnvironmentBuilder

pytestmark = pytest.mark.installation_fixture
BASE = Path(__file__).resolve().parents[2]
RUNTIME = BASE / "artifacts/phase6a-docker-setuptools-plan-20261015"


def fixture_execution(
    environment_case, *, invalid_record=False, timeout=60, exhaust=False, batch_count=0
):
    managed, inputs, spec, _ = environment_case
    spec = (
        write_batch_wheels(inputs, spec, count=batch_count, invalid_last=invalid_record)
        if batch_count
        else write_fixture_wheel(inputs, spec, invalid_record=invalid_record)
    )
    runtime = json.loads((RUNTIME / "runtime-31214-manifest.v2.json").read_text())
    python = Path(runtime["base_prefix"]) / "bin/python3.12"
    uv = Path.home() / ".local/bin/uv"
    spec = spec.model_copy(
        update=dict(
            interpreter=str(python),
            interpreter_sha256=sha(python),
            installer=str(uv),
            installer_sha256=sha(uv),
            resource_limits=ResourceLimits(cpu_cores=1.0, ram_bytes=512 * 1024**2),
        )
    )
    docker = Path("/usr/bin/docker")
    sandbox = BuildSandbox(
        image_id=IMAGE,
        docker_binary=str(docker),
        docker_sha256=sha(docker),
        python_version="3.12.14",
        timeout_seconds=timeout,
        cpu_seconds=30,
        output_bytes=32 * 1024**2,
    )
    roots = {w.filename: inputs for w in spec.dependencies.wheels}
    old = EnvironmentBuilder(managed).prepare_offline_installation(
        spec,
        roots,
        sandbox=sandbox,
        runtime_manifest=RUNTIME / "runtime-31214-manifest.v2.json",
        libraries_manifest=RUNTIME / "system-libraries-manifest.json",
        require_distinct_user_namespace=False,
        disk_budget_bytes=256 * 1024**2,
    )
    executor = SecureOfflineInstallationExecutor()
    plan = executor.prepare(
        old,
        output_bytes=32 * 1024**2,
        verify_disk_exhaustion=exhaust,
        wheel_roots=roots,
        batches=fixture_batches(old, split=35 if batch_count == 39 else 1) if batch_count else (),
    )
    approval = OfflineInstallationApproval(
        approved_by="User-authorized inert offline installation fixture only",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        decision="APPROVE",
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )
    (managed / "execution-plan.json").write_text(plan.model_dump_json(indent=2))
    (managed / "fixture-approval.json").write_text(approval.model_dump_json(indent=2))
    result = executor.execute(plan, approval, wheel_roots=roots)
    assert not result.environment_published
    assert result.input_integrity_verified
    return result


def test_actual_uv_fixture_installation_and_disk_quota(environment_case):
    r = fixture_execution(environment_case, exhaust=True)
    assert r.state == "VALIDATED_EPHEMERAL", r.model_dump_json(indent=2)
    assert r.cleanup_verified and r.staging_removed
    assert r.report["runtime"]["version"] == "3.12.14"
    assert r.report["uid"] == r.report["gid"] == 10001
    assert all(r.report["probe"].values()) and r.report["disk_exhaustion_verified"]
    assert r.report["user_namespace"] in ("SHARED", "DISTINCT")
    assert len(r.report["commands"]) == 2
    assert all(c["exit_code"] == 0 for c in r.report["commands"])
    assert any(i["origin"] == "WHEEL" for i in r.report["inventory"].values())
    assert not any(n.endswith(".pth") for n in r.report["inventory"])
    assert not r.report["persistent_environment_created"]


def test_actual_invalid_wheel_installation_rolls_back(environment_case):
    r = fixture_execution(environment_case, invalid_record=True)
    assert r.state == "FAILED", r.model_dump_json(indent=2)
    assert r.cleanup_verified and r.staging_removed
    assert not r.report.get("installation_passed")


def test_actual_timeout_stops_container_and_removes_staging(environment_case):
    r = fixture_execution(environment_case, timeout=1)
    assert r.state == "FAILED", r.model_dump_json(indent=2)
    assert r.timeout and r.cleanup_verified and r.staging_removed


def test_actual_35_plus_4_batches_data_and_console_without_execution(environment_case):
    r = fixture_execution(environment_case, batch_count=39)
    assert r.state == "VALIDATED_EPHEMERAL", r.model_dump_json(indent=2)
    assert [len(b["names"]) for b in r.report["batches"]] == [35, 4]
    assert all(b["status"] == "VERIFIED" and b["manifest_sha256"] for b in r.report["batches"])
    assert r.cleanup_verified and r.staging_removed
    assert "share/fixture.txt" in r.report["inventory"]
    assert (
        r.report["inventory"]["bin/fixture-command"]["origin"]
        == "UV_CONSOLE_SCRIPT_STATICALLY_VERIFIED_NOT_EXECUTED"
    )
    assert r.report["inventory"]["bin/fixture-script"]["origin"] == "WHEEL_SHEBANG_REWRITTEN"
    assert r.report["attestation"]["version"] == "3.12.14"


def test_actual_second_batch_failure_discards_first_batch(environment_case):
    r = fixture_execution(environment_case, batch_count=2, invalid_record=True)
    assert r.state == "FAILED", r.model_dump_json(indent=2)
    assert r.report["batches"][0]["status"] == "VERIFIED"
    assert r.report["batches"][1]["status"] == "FAILED"
    assert r.cleanup_verified and r.staging_removed and not r.environment_published
