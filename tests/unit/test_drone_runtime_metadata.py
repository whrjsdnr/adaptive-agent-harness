"""Offline metadata-only scope, legacy runner reuse and CP312 candidate parsing."""

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from scripts import drone_runtime_metadata as drone
from scripts import vision_dependency_metadata as runner

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval

PINS = """ultralytics==8.4.178
opencv-python==4.11.0.86
yt-dlp==2026.8.19
matplotlib==3.10.9
numpy==1.26.4
torch==2.14.0
torchvision==0.29.0
PySide6==6.11.2
pymavlink==2.4.50
"""


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    source = root / "agent"
    source.mkdir()
    (source / "requirements-macos-tested.txt").write_text(PINS)
    (source / "requirements.txt").write_text("torch\nnumpy<2\n")
    (root / "scripts").mkdir()
    (root / "scripts/vision_dependency_metadata.py").write_text("inert fixture")
    a = root / "src/adaptive_agent_harness/advisor"
    a.mkdir(parents=True)
    (a / "acquisition.py").write_text("inert fixture")
    monkeypatch.chdir(root)
    summary = drone.prepare(root / "artifacts/review", source)
    path = root / "artifacts/review/execution-approval-request.json"
    review = json.loads(path.read_text())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    grants = [
        IntegrationApproval.model_validate(g)
        .model_copy(
            update={"status": "APPROVED", "approved_by": "unit fixture", "review_sha256": digest}
        )
        .model_dump(mode="json")
        for g in review["approvals"]
    ]
    return path, review, digest, grants, summary


def test_fixed_nine_roots_and_original_runner_validation(prepared):
    path, review, digest, grants, summary = prepared
    assert runner.validate(path, digest, grants) == review
    assert summary["status"] == "REQUESTED_NOT_AUTHORIZED"
    assert review["scope"]["maximum_requests"] == 9
    assert len(review["scope"]["commands"]) == 9
    assert not (path.parent / "execution").exists()
    for command in review["scope"]["commands"]:
        assert "--insecure" not in command and "--retry" in command
        assert command[command.index("--retry") + 1] == "0"


@pytest.mark.parametrize(
    "field,value",
    [
        ("maximum_requests", 10),
        ("maximum_seconds", 601),
        ("body_limit_bytes", 99999999),
        ("maximum_response_bytes", 999999999),
        ("execution_root", "/tmp/elsewhere"),
    ],
)
def test_scope_changes_fail_even_with_new_review_hash(prepared, field, value):
    path, review, _, _, _ = prepared
    review = copy.deepcopy(review)
    review["scope"][field] = value
    review["scope_sha256"] = content_hash(review["scope"])
    path.write_text(json.dumps(review))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="REQUEST_CONTRACT"):
        runner.validate(path, digest, [])


def test_no_grant_never_requests_network(prepared):
    path, _, digest, _, _ = prepared
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        runner.execute(path, digest, [], transport=lambda *_: pytest.fail("network"))


def test_exact_expiry_and_bound_input(prepared):
    path, review, digest, grants, _ = prepared
    source = __import__("pathlib").Path(review["scope"]["source_root"])
    (source / "requirements.txt").write_text("changed")
    with pytest.raises(ValueError, match="BOUND_FILE_CHANGED"):
        runner.validate(path, digest, grants)


def metadata(filename="torch-2.14.0-cp312-cp312-manylinux_2_28_x86_64.whl", **changes):
    row = {
        "filename": filename,
        "url": "https://files.pythonhosted.org/packages/aa/" + filename,
        "packagetype": "bdist_wheel",
        "yanked": False,
        "size": 900000000,
        "digests": {"sha256": "a" * 64},
        "requires_python": ">=3.10",
    }
    row.update(changes)
    return json.dumps(
        {
            "info": {
                "name": "torch",
                "version": "2.14.0",
                "requires_python": ">=3.10",
                "requires_dist": ["filelock", "typing-extensions>=4.10"],
            },
            "urls": [row],
        }
    ).encode()


def test_large_ml_wheel_metadata_is_not_a_download_grant():
    result = drone.select(metadata(), "torch", "2.14.0")
    assert result["wheel_candidates"][0]["size_bytes"] == 900000000
    assert (
        not result["artifact_verified"]
        and not result["dependency_lock_verified"]
        and not result["runtime_verified"]
    )


@pytest.mark.parametrize(
    "filename",
    [
        "torch-2.14.0-cp312-cp312-manylinux_2_28_aarch64.whl",
        "torch-2.14.0-cp310-cp310-manylinux_2_28_x86_64.whl",
        "torch-2.14.0-cp312-cp312-macosx_11_0_arm64.whl",
    ],
)
def test_wrong_abi_architecture_and_os_are_not_candidates(filename):
    assert drone.select(metadata(filename), "torch", "2.14.0")["wheel_candidates"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"url": "http://files.pythonhosted.org/packages/a.whl"},
        {"url": "https://evil.invalid/packages/a.whl"},
        {"url": "https://files.pythonhosted.org/packages/../a.whl"},
        {"size": True},
        {"digests": {"sha256": "wrong"}},
    ],
)
def test_bad_publisher_fields_fail_closed(change):
    with pytest.raises(ValueError):
        drone.select(metadata(**change), "torch", "2.14.0")


def test_legacy_root_parser_is_not_expanded():
    from adaptive_agent_harness.advisor.acquisition import select_vision_pypi_wheel

    with pytest.raises(ValueError, match="ROOT_NOT_APPROVED"):
        select_vision_pypi_wheel(metadata(), "torch", "2.14.0")


def test_expired_metadata_scope_is_not_reactivated(prepared):
    path, review, _, _, _ = prepared
    review["scope"]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    review["scope_sha256"] = content_hash(review["scope"])
    path.write_text(json.dumps(review))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="EXPIRY"):
        runner.validate(path, digest, [])


@pytest.mark.parametrize("fail_first", [False, True])
def test_nine_request_runner_budget_audit_restore_and_no_retry(prepared, monkeypatch, fail_first):
    from pathlib import Path
    from types import SimpleNamespace

    path, review, digest, grants, _ = prepared
    calls = []

    def transport(url, target, timeout):
        calls.append(url)
        assert (target.parent / f"reservation-{len(calls) - 1}.json").exists()
        row = review["scope"]["requests"][len(calls) - 1]
        target.write_text(
            json.dumps(
                {
                    "info": {"name": row["name"], "version": row["version"], "requires_dist": []},
                    "urls": [],
                }
            )
        )
        return {
            "exit_code": 60 if fail_first else 0,
            "http_status": "200",
            "effective_url": url,
            "TLS_verification": "OFFLINE_FIXTURE",
        }

    def restore_fixture(argv, **kwargs):
        return SimpleNamespace(stdout=json.dumps(runner.restore(Path(argv[-1]))).encode())

    monkeypatch.setattr(runner.subprocess, "run", restore_fixture)
    result = runner.execute(path, digest, grants, transport=transport)
    assert len(calls) == result["requests_used"] == (1 if fail_first else 9)
    assert result["status"] == ("HALTED" if fail_first else "COMPLETED_METADATA_ONLY")
    assert result["restore"]["verified"] and not result["dependency_lock_verified"]
    with pytest.raises(FileExistsError):
        runner.execute(path, digest, grants, transport=transport)
    ledger = path.parent / "execution/ledger.json"
    ledger.write_text(ledger.read_text() + " ")
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        runner.restore(ledger.parent)
