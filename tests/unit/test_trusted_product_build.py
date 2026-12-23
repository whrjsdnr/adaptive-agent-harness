"""Offline policy boundaries; no backend or Docker execution."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.secure_build import SecureSourceBuildPlan
from adaptive_agent_harness.contracts.wheel_build import SourceBuildApproval
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.porting.trusted_product import (
    POLICY_HASH,
    validate_authority,
    validate_product,
    validate_staged_source,
)

BASE = Path("artifacts/phase8f-r4-product-20261019/secure-build-plan.json")


@pytest.fixture
def product():
    if not BASE.exists():
        pytest.skip("Reviewed local product evidence not distributed with tests")
    old = SecureSourceBuildPlan.model_validate(json.loads(BASE.read_text()))
    return SecureSourceBuildExecutor().prepare_product(old.build, old.sandbox)


def approval(plan):
    return SourceBuildApproval(
        approved_by="offline-test",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )


def test_reviewed_product_and_separate_legacy_policy(product):
    validate_authority(product, approval(product))
    assert product.product_policy_sha256 == POLICY_HASH
    legacy = SecureSourceBuildExecutor().prepare(product.build, product.sandbox)
    assert legacy.product_policy_sha256 is None
    assert "product_policy_sha256" not in legacy.model_dump(mode="json")
    validate_staged_source(product, Path(product.build.request.source.root))


@pytest.mark.parametrize(
    "change", ["source", "backend", "external", "cpu", "ram", "pid", "python", "timeout"]
)
def test_reject_scope_changes(product, change):
    r = product.build.request
    s = product.sandbox
    if change == "source":
        r = r.model_copy(
            update={
                "source": r.source.model_copy(
                    update={"files": {**r.source.files, "evil.py": "0" * 64}}
                )
            }
        )
    elif change == "backend":
        r = r.model_copy(update={"backend": r.backend.model_copy(update={"sha256": "0" * 64})})
    elif change == "external":
        r = r.model_copy(update={"source": r.source.model_copy(update={"name": "external-agent"})})
    else:
        field, value = {
            "cpu": ("cpu_cores", 2),
            "ram": ("ram_bytes", 1073741824),
            "pid": ("pids", 32),
            "python": ("python_version", "3.12.14"),
            "timeout": ("timeout_seconds", 181),
        }[change]
        s = s.model_copy(update={field: value})
    with pytest.raises(ValueError):
        validate_product(product.build.model_copy(update={"request": r}), s)


@pytest.mark.parametrize("change", ["policy", "implementation", "expiry", "missing", "plan"])
def test_approval_binding(product, change):
    a = approval(product)
    if change in ("policy", "implementation"):
        product = product.model_copy(
            update={
                (
                    "product_policy_sha256"
                    if change == "policy"
                    else "runtime_implementation_sha256"
                ): "0" * 64
            }
        )
    elif change == "expiry":
        a = a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    elif change == "missing":
        a = None
    else:
        a = a.model_copy(update={"plan_sha256": "0" * 64})
    with pytest.raises(ValueError):
        validate_authority(product, a)


def test_staging_inventory_rejected(product, tmp_path):
    (tmp_path / "external.py").write_text("raise RuntimeError()")
    with pytest.raises(ValueError, match="INVENTORY"):
        validate_staged_source(product, tmp_path)


def test_runtime_does_not_accept_policy_without_scope(product, tmp_path):
    from adaptive_agent_harness.runtime.build_sandbox import DockerBuildSandbox

    sandbox = DockerBuildSandbox()
    with pytest.raises(ValueError, match="PRODUCT_PLAN_REQUIRED"):
        sandbox.run(tmp_path, product.sandbox, "hatchling", product_approval=approval(product))
    with pytest.raises(ValueError, match="PRODUCT_SANDBOX_SCOPE_MISMATCH"):
        sandbox.run(
            tmp_path,
            product.sandbox,
            "build",
            product_plan=product,
            product_approval=approval(product),
        )
    with pytest.raises(ValueError, match="PRODUCT_STAGING_INVENTORY"):
        sandbox.run(
            tmp_path,
            product.sandbox,
            "hatchling",
            product_plan=product,
            product_approval=approval(product),
        )


def test_driver_retains_non_namespace_enforcement():
    from adaptive_agent_harness.runtime.build_sandbox import DRIVER

    # Compile only; never execute this driver or backend in an offline test.
    compile(DRIVER, "<sandbox-driver>", "exec")
    assert "separate_user_namespace_observed" in DRIVER


@pytest.mark.parametrize("case", ["timeout", "oom", "namespace", "network"])
def test_trusted_failure_cleanup_and_single_attempt(product, tmp_path, case):
    from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder

    tmp_path.chmod(0o700)
    request = product.build.request.model_copy(update={"output_root": str(tmp_path)})
    build = SourceWheelBuilder().plan(request)

    class FixtureSandbox:
        def run(self, root, spec, mode, *, product_plan, product_approval):
            validate_authority(product_plan, product_approval)
            validate_staged_source(product_plan, root / "source")
            assert mode == "hatchling"
            assert spec.cpu_cores == 1 and spec.ram_bytes == 536870912 and spec.pids == 16
            assert spec.network == "none"
            return {
                "cleanup_verified": True,
                "timeout": case == "timeout",
                "oom_killed": case == "oom",
                "probe_passed": False,
                "probe": {
                    "product_user_namespace_policy": case != "namespace",
                    "network_connect": case != "network",
                },
                "separate_user_namespace_observed": False,
            }

    executor = SecureSourceBuildExecutor(runtime=FixtureSandbox())
    plan = executor.prepare_product(build, product.sandbox)
    consent = approval(plan)
    result = executor.execute(plan, consent)
    assert result.result.state == "FAILED"
    assert result.result.original_integrity_verified
    assert result.separate_user_namespace_observed is False
    assert not list(tmp_path.glob("secure-*/source"))
    assert not list(tmp_path.glob("secure-*/backend"))
    with pytest.raises(FileExistsError):
        executor.execute(plan, consent)
