"""Offline exact release authority; never execute Docker or a backend."""

from pathlib import Path

import pytest
from tests.unit.test_trusted_product_build import approval

from adaptive_agent_harness.contracts.secure_build import SecureSourceBuildPlan
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.porting.trusted_product import (
    POLICY_HASH,
    RELEASE_OUTPUT,
    RELEASE_POLICY_HASH,
    validate_authority,
    validate_product,
)
from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder


@pytest.fixture(scope="module")
def release():
    path = Path("artifacts/phase9f-a-packaging-20261019/review-ready/secure-build-plan.json")
    if not path.exists():
        pytest.skip("Reviewed local snapshot not distributed")
    old = SecureSourceBuildPlan.model_validate_json(path.read_bytes())
    request = old.build.request.model_copy(update={"output_root": RELEASE_OUTPUT})
    return SecureSourceBuildExecutor().prepare_product(
        SourceWheelBuilder().plan(request), old.sandbox
    )


def test_new_exact_release_separate_legacy_authority(release):
    assert release.product_policy_sha256 == RELEASE_POLICY_HASH
    assert release.product_policy_sha256 != POLICY_HASH
    validate_authority(release, approval(release))
    assert len(release.build.request.source.files) == 135


@pytest.mark.parametrize(
    "field",
    ["source", "external", "backend", "output", "cpu", "ram", "pids", "timeout", "image", "python"],
)
def test_changed_input_cannot_register_as_trusted(release, field):
    r, s = release.build.request, release.sandbox
    if field == "source":
        r = r.model_copy(
            update={
                "source": r.source.model_copy(
                    update={"files": {**r.source.files, "agent.py": "0" * 64}}
                )
            }
        )
    elif field == "external":
        r = r.model_copy(update={"source": r.source.model_copy(update={"name": "external-agent"})})
    elif field == "backend":
        r = r.model_copy(update={"backend": r.backend.model_copy(update={"sha256": "0" * 64})})
    elif field == "output":
        r = r.model_copy(update={"output_root": RELEASE_OUTPUT + "-other"})
    else:
        name, value = {
            "cpu": ("cpu_cores", 2),
            "ram": ("ram_bytes", 1073741824),
            "pids": ("pids", 32),
            "timeout": ("timeout_seconds", 179),
            "image": ("image_id", "sha256:" + "0" * 64),
            "python": ("python_version", "3.12.14"),
        }[field]
        s = s.model_copy(update={name: value})
    with pytest.raises(ValueError):
        validate_product(release.build.model_copy(update={"request": r}), s)


@pytest.mark.parametrize("field", ["product_policy_sha256", "runtime_implementation_sha256"])
def test_release_policy_implementation_tamper(release, field):
    with pytest.raises(ValueError):
        validate_authority(release.model_copy(update={field: "0" * 64}), approval(release))


def test_approval_not_reusable(release):
    with pytest.raises(ValueError):
        validate_authority(release, approval(release).model_copy(update={"plan_sha256": "0" * 64}))
