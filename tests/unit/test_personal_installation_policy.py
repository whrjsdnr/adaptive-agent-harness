"""Policy review cannot authorize shared namespace or generic packages."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.personal_installation import PersonalInstallationPolicy
from adaptive_agent_harness.porting.cli_installation_checks import PRODUCT_INSTALL_PINS
from adaptive_agent_harness.porting.personal_installation import (
    PINNED_INSTALLER,
    PINNED_LIBRARIES,
    PINNED_RUNTIME,
    PINNED_RUNTIME_MANIFEST,
    validate_personal_review,
)


def policy(**updates):
    return PersonalInstallationPolicy(
        **(
            dict(
                wheels=PRODUCT_INSTALL_PINS,
                runtime_sha256=PINNED_RUNTIME,
                installer_sha256=PINNED_INSTALLER,
                runtime_manifest_sha256=PINNED_RUNTIME_MANIFEST,
                libraries_manifest_sha256=PINNED_LIBRARIES,
                implementation_sha256="a" * 64,
                environment_sha256="b" * 64,
                image_id="sha256:" + "c" * 64,
                output_root="/private/install",
                cli_checks_sha256="d" * 64,
            )
            | updates
        )
    )


def validate(p, **updates):
    return validate_personal_review(
        p,
        **(
            dict(
                expected_policy_sha256=content_hash(p.model_dump(mode="json")),
                implementation_sha256="a" * 64,
                environment_sha256="b" * 64,
                output_root="/private/install",
                cli_checks_sha256="d" * 64,
            )
            | updates
        ),
    )


def test_exact_input_does_not_grant_authority():
    p = policy()
    assert not p.execution_authorized
    assert "CREDENTIAL_APPROVAL_REQUIRED" in validate(p)
    assert "DISTINCT_USER_NAMESPACE_EVIDENCE_REQUIRED" in validate(p)


@pytest.mark.parametrize(
    "field",
    [
        "runtime_sha256",
        "installer_sha256",
        "runtime_manifest_sha256",
        "libraries_manifest_sha256",
        "implementation_sha256",
        "environment_sha256",
        "cli_checks_sha256",
    ],
)
def test_tampering(field):
    with pytest.raises(ValueError):
        validate(policy(**{field: "e" * 64}))


def test_wheel_and_output_mutation():
    with pytest.raises(ValueError):
        validate(policy(wheels={"other": "e" * 64}))
    with pytest.raises(ValueError):
        validate(policy(output_root="/changed/install"))
    with pytest.raises(ValueError):
        validate(policy(), expected_policy_sha256="e" * 64)


@pytest.mark.parametrize(
    "values",
    [
        dict(cpu=2),
        dict(ram_bytes=1073741824),
        dict(pids=32),
        dict(timeout_seconds=181),
        dict(output_root="/tmp/../install"),
        dict(network="host"),
        dict(execution_authorized=True),
    ],
)
def test_policy_cannot_expand(values):
    with pytest.raises(ValidationError):
        policy(**values)


def test_risk_reference_is_not_namespace_authority():
    p = policy(
        namespace="SHARED_RISK_REVIEW_ONLY",
        risk_approval_id=uuid4(),
        risk_approval_sha256="e" * 64,
        risk_approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert "SHARED_INSTALL_POLICY_NOT_ACTIVATED" in validate(p)
    assert not p.agent_execution_authorized
    with pytest.raises(ValidationError):
        policy(risk_approval_id=uuid4())
    with pytest.raises(ValidationError):
        policy(
            risk_approval_id=uuid4(),
            risk_approval_sha256="e" * 64,
            risk_approval_expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
