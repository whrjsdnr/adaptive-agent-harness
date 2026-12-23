"""Offline publisher selection and fresh two-request authority, never network."""

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from scripts import vision_dependency_metadata as controller

from adaptive_agent_harness.advisor.acquisition import select_vision_pypi_wheel


def document(name="pandas", version="2.2.2", tag="cp312-cp312-manylinux_2_17_x86_64"):
    filename = f"{name}-{version}-{tag}.whl"
    return {
        "info": {
            "name": name,
            "version": version,
            "requires_python": ">=3.9",
            "requires_dist": ["numpy>=1.26.0; python_version >= '3.12'"],
        },
        "urls": [
            {
                "filename": filename,
                "url": "https://files.pythonhosted.org/packages/aa/" + filename,
                "packagetype": "bdist_wheel",
                "yanked": False,
                "size": 123,
                "digests": {"sha256": "a" * 64},
                "requires_python": ">=3.9",
            }
        ],
    }


@pytest.mark.parametrize(
    "change",
    ["CP310", "arm64", "yanked", "mirror", "hash", "size", "python", "version", "duplicate"],
)
def test_wrong_or_ambiguous_publisher_file_cannot_become_candidate(change):
    data = document()
    if change == "CP310":
        data = document(tag="cp310-cp310-manylinux_2_17_x86_64")
    if change == "arm64":
        data = document(tag="cp312-cp312-manylinux_2_17_aarch64")
    if change == "yanked":
        data["urls"][0]["yanked"] = True
    if change == "mirror":
        data["urls"][0]["url"] = data["urls"][0]["url"].replace(
            "files.pythonhosted.org", "mirror.invalid"
        )
    if change == "hash":
        data["urls"][0]["digests"]["sha256"] = "bad"
    if change == "size":
        data["urls"][0]["size"] = 129 * 1024**2
    if change == "python":
        data["info"]["requires_python"] = "<3.12"
    if change == "version":
        data["info"]["version"] = "3.0.6"
    if change == "duplicate":
        data["urls"] *= 2
    with pytest.raises(ValueError):
        select_vision_pypi_wheel(json.dumps(data).encode(), "pandas", "2.2.2")


def test_fixed_cp312_metadata_is_not_wheel_content_or_abi_verification():
    result = select_vision_pypi_wheel(json.dumps(document()).encode(), "pandas", "2.2.2")
    assert result["sha256"] == "a" * 64 and result["size_bytes"] == 123
    assert (
        not result["original_Wheel_RECORD_content_ABI_verified"]
        and not result["execution_authority"]
    )


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
    for relative in [
        "src/adaptive_agent_harness/advisor/acquisition.py",
        "artifacts/phase16-k-vision-standalone-20261028/dependency-gap.json",
        "artifacts/phase16-k-vision-standalone-20261028/prepared-r2/standalone-plan.json",
    ]:
        p = tmp_path / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("offline fixture")
    root = tmp_path / "artifacts/review"
    prepared = controller.prepare(root)
    path = Path(prepared["review"])
    raw = json.loads(path.read_bytes())
    grants = []
    for template in raw["approvals"]:
        grants.append(
            {
                **template,
                "approval_id": str(uuid4()),
                "status": "APPROVED",
                "approved_by": "offline fixture only",
                "review_sha256": prepared["sha256"],
            }
        )
    return path, prepared["sha256"], grants


def test_missing_authority_blocks_before_claim_or_transport(review):
    path, digest, _ = review
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        controller.execute(path, digest, [], transport=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


@pytest.mark.parametrize("change", ["requested", "wrong-sha", "bound-input", "url"])
def test_review_and_scope_mismatch_never_dispatch(review, change):
    path, digest, grants = review
    if change == "requested":
        grants[0]["status"] = "REQUESTED"
    elif change == "wrong-sha":
        digest = "0" * 64
    elif change == "bound-input":
        scope = json.loads(path.read_bytes())["scope"]
        local = next(Path(n) for n in scope["bound_files"] if "dependency-gap" in n)
        local.write_text("changed fixture")
    else:
        value = json.loads(path.read_bytes())
        value["scope"]["requests"][0]["url"] = "https://unapproved.invalid"
        path.write_text(json.dumps(value))
        digest = controller.sha(path)
    with pytest.raises(ValueError):
        controller.execute(path, digest, grants, transport=lambda *a: pytest.fail("No network"))
    assert not (path.parent / "execution").exists()


@pytest.mark.parametrize("fail_first", [False, True])
def test_reserved_budget_no_retry_and_read_only_restore(review, monkeypatch, fail_first):
    path, digest, grants = review
    requests = []

    def transport(url, target, timeout):
        requests.append(url)
        assert (target.parent / f"reservation-{len(requests) - 1}.json").exists()
        n, v = controller.ROOTS[len(requests) - 1]
        target.write_bytes(json.dumps(document(n, v)).encode())
        return {
            "exit_code": 60 if fail_first else 0,
            "http_status": "200",
            "effective_url": url,
            "TLS_verification": "OFFLINE_FIXTURE_NO_TLS_CONNECTION",
        }

    def restore_fixture(argv, **kwargs):
        return SimpleNamespace(stdout=json.dumps(controller.restore(Path(argv[-1]))).encode())

    monkeypatch.setattr(controller.subprocess, "run", restore_fixture)
    result = controller.execute(path, digest, grants, transport=transport)
    assert len(requests) == result["requests_used"] == (1 if fail_first else 2)
    assert result["status"] == ("HALTED" if fail_first else "COMPLETED_METADATA_ONLY")
    assert not result["dependency_lock_verified"] and result["Agent_runs"] == 0
    controller.restore(path.parent / "execution")
    with pytest.raises(FileExistsError):
        controller.execute(path, digest, grants, transport=transport)
    ledger = path.parent / "execution/ledger.json"
    ledger.write_text(ledger.read_text() + " ")
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        controller.restore(ledger.parent)


def test_bound_input_lost_after_dispatch_keeps_halt_receipt(review, monkeypatch):
    path, digest, grants = review
    bound = next(
        Path(n)
        for n in json.loads(path.read_bytes())["scope"]["bound_files"]
        if "dependency-gap" in n
    )
    calls = []

    def transport(url, target, timeout):
        calls.append(url)
        target.write_bytes(json.dumps(document()).encode())
        bound.unlink()  # Only disposable fixture input, never a real project artifact.
        return {"exit_code": 0, "http_status": "200", "effective_url": url}

    monkeypatch.setattr(
        controller.subprocess,
        "run",
        lambda argv, **kwargs: SimpleNamespace(
            stdout=json.dumps(controller.restore(Path(argv[-1]))).encode()
        ),
    )
    result = controller.execute(path, digest, grants, transport=transport)
    assert result["status"] == "HALTED" and len(calls) == 1
    assert any(x["stage"] == "PRESERVATION" for x in result["secondary_errors"])
    assert (path.parent / "execution/receipt.json").is_file()
