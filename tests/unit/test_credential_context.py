"""Context is evidence, never an automatic credential exception."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
)
from adaptive_agent_harness.porting.wheel_policy import (
    authorize_packaging_content,
    credential_matches,
    credential_scanner_hash,
)
from adaptive_agent_harness.porting.wheel_review import credential_match_context


def body():
    return b'def example():\n    """See http://user:password@example.invalid/path"""\n'


def test_docstring_context_does_not_clear_even_a_credential():
    result = credential_match_context(body())
    assert result["matches"][0]["context"] == "DOCSTRING_LITERAL"
    assert result["matches"][0]["owners"] == ["example"]
    assert result["classification"] == "UNKNOWN" and not result["installation_authorized"]
    assert "password" not in str(result)


def test_non_docstring_and_invalid_python_stay_unknown():
    assert (
        credential_match_context(b'x="http://u:p@example.invalid"')["matches"][0]["context"]
        == "OTHER_SOURCE"
    )
    result = credential_match_context(b"not valid python { http://user:pass@example.invalid")
    assert result["classification"] == "UNKNOWN"
    assert result["matches"][0]["context"] == "UNKNOWN_SYNTAX"


def test_utf8_ast_columns_do_not_change_scanner_spans():
    result = credential_match_context(
        'def x():\n    """한글 http://u:p@example.invalid"""\n'.encode()
    )
    assert result["matches"][0]["context"] == "DOCSTRING_LITERAL"


@pytest.mark.parametrize(
    "failure", ["no-approval", "environment", "expired", "file", "scanner", "matches"]
)
def test_exact_exception_contract_remains_required(failure):
    raw = body()
    review = CredentialContentReview(
        distribution="fixture",
        version="1",
        wheel_sha256="a" * 64,
        member="fixture.py",
        member_sha256=hashlib.sha256(raw).hexdigest(),
        scanner_sha256=credential_scanner_hash(),
        matches=credential_matches(raw),
        classification="FALSE_POSITIVE",
        rationale="Test-only explicit review",
        evidence_reference="fixture-context",
    )
    approval = CredentialContentApproval(
        approved_by="test-fixture-only",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        decision="APPROVE",
        review_sha256=content_hash(review.model_dump(mode="json")),
        environment_sha256="b" * 64,
        risk_acknowledgement="Fixture only, never a real install grant",
    )
    kwargs = dict(
        path="fixture.py",
        body=raw,
        name="fixture",
        version="1",
        wheel_sha256="a" * 64,
        runtime_sha256="b" * 64,
        reviews=(review,),
        approvals=(approval,),
    )
    authorize_packaging_content(**kwargs)
    if failure == "no-approval":
        kwargs["approvals"] = ()
    elif failure == "environment":
        kwargs["runtime_sha256"] = "c" * 64
    elif failure == "expired":
        kwargs["approvals"] = (
            approval.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}),
        )
    elif failure == "file":
        kwargs["body"] = raw + b"\n"
    elif failure == "scanner":
        kwargs["reviews"] = (review.model_copy(update={"scanner_sha256": "d" * 64}),)
    else:
        kwargs["reviews"] = (
            review.model_copy(update={"matches": review.matches + review.matches}),
        )
    with pytest.raises(ValueError):
        authorize_packaging_content(**kwargs)
