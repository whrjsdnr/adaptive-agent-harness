"""Durable personal authority budgets, crash recovery and stop boundaries."""

import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.runtime.px4_simulation import validate_px4_tmp_mount
from adaptive_agent_harness.runtime.simulation_development import (
    SimulationDevelopmentAuthority,
    SimulationDevelopmentPolicy,
)


@pytest.fixture
def development(tmp_path):
    policy = SimulationDevelopmentPolicy(
        authority="EXPLICIT_USER_AUTONOMOUS_SIMULATION",
        project_root=str(tmp_path),
        expires_at=datetime.now(UTC) + timedelta(minutes=89),
        max_runs=2,
    )
    path = tmp_path / "authority.sqlite"
    authority = SimulationDevelopmentAuthority(path, policy, create=True)
    scope = SimpleNamespace(
        project_root=str(tmp_path),
        profile=SimpleNamespace(
            local_runtime=SimpleNamespace(image_id=policy.image_id),
            timeout_seconds=150,
            ram_bytes=3 * 1024**3,
            pids=128,
        ),
        resource_policy=SimpleNamespace(container_cpu_cores=2),
        external_network=False,
        hardware_control=False,
        total_seconds=215,
        run_id=uuid4(),
        implementation_sha256="a" * 64,
        execution_root=str(tmp_path / "attempt"),
        specification=SimpleNamespace(agent_source_sha256="b" * 64),
        model_dump=lambda **kw: {"test_scope": str(scope.run_id)},
    )
    scope.profile.image_reference = "local@" + policy.image_id
    scope.profile.model_dump = lambda **kw: {"test_profile": True}
    yield authority, policy, scope, path
    authority.close()


def test_pending_crash_blocks_restart_and_budget_survives_reopen(development):
    a, policy, scope, path = development
    a.reserve(scope, rationale="CLI contract correction")
    b = SimulationDevelopmentAuthority(path, policy)
    try:
        with pytest.raises(ValueError, match="STOPPED"):
            b.reserve(scope, rationale="cannot overlap")
        b.settle(scope.run_id, receipt_sha256="c" * 64)
        scope.run_id = uuid4()
        b.reserve(scope, rationale="new discovery evidence")
        b.settle(scope.run_id, receipt_sha256="d" * 64)
        with pytest.raises(ValueError, match="EXHAUSTED"):
            a.reserve(scope, rationale="third run prohibited")
        assert a.snapshot()["used"] == 2
    finally:
        b.close()
    with pytest.raises(FileExistsError):
        SimulationDevelopmentAuthority(path, policy, create=True)


def test_safety_failure_latches_and_scope_changes_rejected(development):
    a, _, scope, _ = development
    scope.profile.ram_bytes = 4 * 1024**3
    with pytest.raises(ValueError, match="OUT_OF_SCOPE"):
        a.reserve(scope, rationale="RAM increase forbidden")
    scope.profile.ram_bytes = 3 * 1024**3
    a.reserve(scope, rationale="valid development")
    a.settle(scope.run_id, receipt_sha256="c" * 64, safety_failure="CLEANUP_FAILED")
    with pytest.raises(ValueError, match="STOPPED"):
        a.reserve(scope, rationale="must not resume")


def test_success_closes_unused_slots_without_reset(development):
    a, policy, scope, path = development
    a.reserve(scope, rationale="verified attempt")
    a.settle(scope.run_id, receipt_sha256="c" * 64)
    with pytest.raises(ValueError, match="RECEIPT_MISMATCH"):
        a.complete("d" * 64)
    a.complete("c" * 64)
    b = SimulationDevelopmentAuthority(path, policy)
    try:
        assert b.snapshot()["completed"] and b.snapshot()["used"] == 1
        with pytest.raises(ValueError, match="STOPPED"):
            b.reserve(scope, rationale="unused slot is closed")
    finally:
        b.close()


def test_expiry_and_audit_tampering_fail_closed(development):
    a, policy, scope, path = development
    with pytest.raises(ValueError, match="EXPIRED"):
        a.reserve(scope, rationale="expired", now=policy.expires_at)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE events SET payload='{}' WHERE seq=1")
    with pytest.raises(ValueError, match="INTEGRITY"):
        a.snapshot()


@pytest.mark.parametrize(
    "field,value",
    [("max_runs", 11), ("cpu_cores", 3), ("network", "host"), ("hardware_control", True)],
)
def test_user_ceilings_cannot_expand(development, field, value):
    _, policy, _, _ = development
    with pytest.raises(ValidationError):
        SimulationDevelopmentPolicy.model_validate({**policy.model_dump(mode="json"), field: value})


@pytest.mark.parametrize("fault", [None, "ro", "size", "uid", "missing", "exec"])
def test_px4_private_tmp_requires_actual_kernel_limits(fault):
    row = "590 580 0:102 / /tmp rw,nosuid,nodev,noexec,relatime - tmpfs tmpfs rw,size=1024k,mode=700,uid=65532,gid=65532"
    if fault == "ro":
        row = row.replace("rw,", "ro,")
    if fault == "size":
        row = row.replace("1024k", "2048k")
    if fault == "uid":
        row = row.replace("uid=65532", "uid=0")
    if fault == "exec":
        row = row.replace("noexec,", "")
    rows = [] if fault == "missing" else [row]
    if fault:
        with pytest.raises(ValueError, match="KERNEL_PROOF"):
            validate_px4_tmp_mount(rows)
    else:
        validate_px4_tmp_mount(rows)
