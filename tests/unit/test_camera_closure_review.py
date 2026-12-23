"""Exact review hash, expiry and no-retry boundary without Docker operations."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from scripts import prepare_camera_closure_probe as prepare

from adaptive_agent_harness.contracts.base import content_hash


def test_review_requires_exact_hash_fresh_output_and_implementation(tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, "implementation_hash", lambda: "a" * 64)
    bound = tmp_path / "guest.py"
    bound.write_text("# inert fixture")
    scope = {
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "implementation_sha256": "a" * 64,
        "execution_root": str(tmp_path / "execution"),
    }
    data = {
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "bound_files": {str(bound): hashlib.sha256(bound.read_bytes()).hexdigest()},
    }
    review = tmp_path / "review.json"
    review.write_text(json.dumps(data))
    sha = hashlib.sha256(review.read_bytes()).hexdigest()
    assert prepare.validate_review(review, sha) == data
    with pytest.raises(ValueError, match="SHA_CHANGED"):
        prepare.validate_review(review, "f" * 64)
    bound.write_text("# modified")
    with pytest.raises(ValueError, match="FILE_CHANGED"):
        prepare.validate_review(review, sha)
    bound.write_text("# inert fixture")
    (tmp_path / "execution").mkdir()
    with pytest.raises(ValueError, match="ALREADY_CLAIMED"):
        prepare.validate_review(review, sha)


def test_expired_review_is_not_a_grant(tmp_path, monkeypatch):
    scope = {"expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}
    review = tmp_path / "review.json"
    review.write_text(json.dumps({"scope": scope}))
    with pytest.raises(ValueError, match="EXPIRED"):
        prepare.validate_review(review, hashlib.sha256(review.read_bytes()).hexdigest())
