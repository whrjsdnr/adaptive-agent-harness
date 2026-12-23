"""Bounded additional metadata, inert transports only; no installs or Runtime."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import drone_closure_metadata as c

from adaptive_agent_harness.contracts.base import content_hash


def cpu_html(name="torch", tag="cp312-cp312-manylinux_2_28_x86_64", **changes):
    filename = f"{name}-{c.CPU[name]}-{tag}.whl"
    url = changes.get(
        "url",
        "https://download-r2.pytorch.org/whl/cpu/"
        + filename.replace("+", "%2B")
        + "#sha256="
        + "a" * 64,
    )
    return f'<a href="{url}">{filename}</a>'.encode()


def test_cpu_index_exact_hash_version_tag_only():
    out = c.cpu_candidate(cpu_html(), "torch")
    assert out["version"] == "2.14.0+cpu" and out["sha256"] == "a" * 64
    assert not out["url"].endswith(".metadata")


@pytest.mark.parametrize(
    "raw",
    [
        cpu_html(tag="cp310-cp310-manylinux_2_28_x86_64"),
        cpu_html(tag="cp312-cp312-manylinux_2_28_aarch64"),
        cpu_html(url="https://evil.invalid/whl/cpu/f.whl#sha256=" + "a" * 64),
        cpu_html(
            url="https://download-r2.pytorch.org/whl/cpu/torch-2.14.0%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl"
        ),
    ],
)
def test_bad_or_wrong_cpu_candidates_do_not_authorize_file_requests(raw):
    with pytest.raises(ValueError):
        c.cpu_candidate(raw, "torch")


def document(url=None):
    f = "cycler-0.12.1-py3-none-any.whl"
    return json.dumps(
        {
            "info": {
                "name": "cycler",
                "version": "0.12.1",
                "requires_python": ">=3.8",
                "requires_dist": [],
            },
            "urls": [
                {
                    "filename": f,
                    "url": url or "https://files.pythonhosted.org/packages/aa/" + f,
                    "yanked": False,
                    "size": 100,
                    "packagetype": "bdist_wheel",
                    "digests": {"sha256": "b" * 64},
                    "requires_python": ">=3.8",
                }
            ],
        }
    ).encode()


def test_exact_publisher_candidate_is_not_artifact_success():
    r = c.pypi_candidates(document(), "cycler", [">=0.10"])
    assert r["wheel_candidates"] and not r["wheel_candidates"][0]["artifact_verified"]
    assert c.pypi_candidates(document(), "cycler", [">=1"])["status"] == "VERSION_NOT_SELECTED"
    with pytest.raises(ValueError):
        c.pypi_candidates(document("https://evil.invalid/a.whl"), "cycler", [])


def test_frontier_propagates_requested_extras_and_linux_markers():
    selected = {
        "a": {"version": "1", "requires_dist": ["b[fast]>=2", 'wrong; sys_platform == "win32"']},
        "b": {
            "version": "2",
            "requires_dist": ['needed; extra == "fast"', 'not_needed; extra == "other"'],
        },
    }
    bounds, extras = c.frontier(selected, {"a"})
    assert set(bounds) == {"a", "b", "needed"} and extras["b"] == ["fast"]
    with pytest.raises(ValueError):
        c.requirements(["bad @ https://evil.invalid/file.whl"])


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = tmp_path / "artifacts/phase20c-real-runtime-20261102"
    files = c.inputs(tmp_path)
    for p in files:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}")
    candidates = []
    for n in sorted(c.ROOT_NAMES):
        v = "1.26.4" if n == "numpy" else "1.0"
        candidates.append(
            {
                "name": n,
                "version": v,
                "requires_python": ">=3.8",
                "requires_dist": [],
                "metadata_sha256": "b" * 64,
                "wheel_candidates": [
                    {
                        "filename": f"{n.replace('-', '_')}-{v}-py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/packages/f.whl",
                        "sha256": "b" * 64,
                        "size_bytes": 100,
                        "tags": ["py3-none-any"],
                    }
                ],
            }
        )
    files[0].write_text(json.dumps({"candidates": candidates}))
    files[1].write_text('{"items":[]}')
    files[2].write_text('{"found":{}}')
    helper = tmp_path / "scripts/vision_dependency_metadata.py"
    helper.parent.mkdir()
    helper.write_text("inert fixture")
    summary = c.prepare(base / "review-extension")
    path = Path(summary["review"])
    r = json.loads(path.read_bytes())
    digest = c.sha(path)
    grants = [
        {**g, "status": "APPROVED", "approved_by": "offline fixture", "review_sha256": digest}
        for g in r["approvals"]
    ]
    return path, digest, grants


def test_missing_approval_and_changed_inputs_stop_before_network(prepared):
    path, digest, grants = prepared
    with pytest.raises(ValueError, match="APPROVAL_COVERAGE"):
        c.execute(path, digest, [], get=lambda *a: pytest.fail("network"))
    r = json.loads(path.read_bytes())
    name = next(n for n in r["scope"]["bound_files"] if n.endswith("requirements.txt"))
    Path(name).write_text("changed")
    with pytest.raises(ValueError, match="BOUND_INPUT_CHANGED"):
        c.execute(path, digest, grants, get=lambda *a: pytest.fail("network"))
    assert not (path.parent / "execution").exists()


def test_expiry_and_budget_not_extended(prepared):
    path, _, grants = prepared
    r = json.loads(path.read_bytes())
    r["scope"]["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    r["scope_sha256"] = content_hash(r["scope"])
    path.write_text(json.dumps(r))
    with pytest.raises(ValueError, match="EXPIRY"):
        c.validate(path, c.sha(path), grants)


@pytest.mark.parametrize("fail_first", [False, True])
def test_reserved_transport_audit_restore_no_retry_or_reuse(prepared, monkeypatch, fail_first):
    path, digest, grants = prepared
    calls = []

    def transport(url, target, timeout, head=False):
        calls.append((url, head))
        assert (target.parent / f"reservation-{len(calls) - 1}.json").exists()
        if url.endswith("/"):
            name = url.rstrip("/").rsplit("/", 1)[1]
            raw = cpu_html(name)
        elif head:
            raw = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n"
        else:
            name = "torchvision" if "torchvision-" in url else "torch"
            raw = f"Name: {name}\nVersion: {c.CPU[name]}\nRequires-Python: >=3.10\n".encode()
        target.write_bytes(raw)
        return {
            "exit_code": 60 if fail_first else 0,
            "http_status": "200",
            "effective_url": url,
            "TLS_verification": "OFFLINE_FIXTURE",
        }

    def restore_fixture(argv, **kwargs):
        return SimpleNamespace(stdout=json.dumps(c.restore(Path(argv[-1]))).encode())

    monkeypatch.setattr(c.subprocess, "run", restore_fixture)
    monkeypatch.setattr(
        c, "host_sample", lambda: {"full_avg10": 0, "available": 4 * 1024**3, "oom": 0}
    )
    r = c.execute(path, digest, grants, get=transport, get_head=lambda *a: transport(*a, head=True))
    assert r["requests_used"] == len(calls) == (1 if fail_first else 6)
    assert r["status"] == ("HALTED" if fail_first else "COMPLETED_METADATA_ONLY")
    assert r["restore"]["verified"] and r["Wheel_downloads"] == 0
    assert all(head or not url.endswith(".whl") for url, head in calls)
    with pytest.raises(FileExistsError):
        c.execute(path, digest, grants, get=transport)
    ledger = path.parent / "execution/ledger.json"
    ledger.write_text(ledger.read_text() + " ")
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        c.restore(ledger.parent)


def test_exact_cpu_public_version_requirement_matches_cpu_local_version():
    from packaging.requirements import Requirement

    assert Requirement("torch==2.14.0").specifier.contains("2.14.0+cpu")
    assert not Requirement("torch==2.14.0").specifier.contains("2.14.1+cpu")


@pytest.mark.parametrize(
    "field,value",
    [("maximum_requests", 65), ("maximum_packages", 100), ("target", {"python": "3.10"})],
)
def test_scope_limits_cannot_expand(prepared, field, value):
    path, _, grants = prepared
    r = json.loads(path.read_bytes())
    r["scope"][field] = value
    r["scope_sha256"] = content_hash(r["scope"])
    path.write_text(json.dumps(r))
    with pytest.raises(ValueError, match="FIXED_CONTRACT"):
        c.validate(path, c.sha(path), grants)


def test_null_requires_dist_is_an_empty_publisher_graph_not_runtime_evidence():
    bounds, extras = c.frontier({"numpy": {"version": "1.26.4", "requires_dist": None}}, {"numpy"})
    assert set(bounds) == {"numpy"} and extras == {"numpy": []}


def test_recovery_budget_and_deadline_cannot_reset(tmp_path, monkeypatch):
    root = tmp_path / "artifacts/prior/execution"
    root.mkdir(parents=True)
    begun = datetime.now(UTC) - timedelta(seconds=90)
    (root.parent / "approved-preflight.json").write_text(json.dumps({"at": begun.isoformat()}))
    script = Path(c.__file__).absolute()
    (root.parent / "executed-runner-snapshot.py").write_bytes(script.read_bytes())
    review = {"scope": {"bound_files": {str(script): c.sha(script)}}}
    (root.parent / "execution-approval-request.json").write_text(json.dumps(review))
    (root / "ledger.json").write_text(
        json.dumps(
            {
                "response_bytes": 123,
                "review_sha256": c.sha(root.parent / "execution-approval-request.json"),
            }
        )
    )
    (root / "receipt.json").write_text('{"evidence_sha256":{}}')
    (root / "final-report.json").write_text(
        json.dumps(
            {"status": "HALTED", "first_failure": {"type": "TypeError"}, "secondary_errors": []}
        )
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(c, "restore", lambda root: {"requests_used": 6})
    used, body, deadline, files = c.recovery_contract(root)
    assert used == 6 and body == 123 and deadline == begun + timedelta(seconds=c.SECONDS)
    assert c.LIMIT - used == 58 and len(files) >= 5
    expired = datetime.now(UTC) - timedelta(seconds=c.SECONDS + 10)
    (root.parent / "approved-preflight.json").write_text(json.dumps({"at": expired.isoformat()}))
    with pytest.raises(ValueError, match="CUMULATIVE_GOAL_BUDGET"):
        c.recovery_contract(root)
    retained, _, deadline, _ = c.recovery_contract(root, allow_expired=True)
    assert retained == 6 and deadline == expired + timedelta(seconds=c.SECONDS)
    assert deadline < datetime.now(UTC)


def test_small_release_feed_selects_official_version_without_full_catalogue():
    raw = b"<rss><channel><item><title>6.0.2</title><link>https://pypi.org/project/lxml/6.0.2/</link></item><item><title>6.1.0rc1</title><link>https://pypi.org/project/lxml/6.1.0rc1/</link></item></channel></rss>"
    assert c.rss_version(raw, "lxml", [">=5"]) == "6.0.2"
    with pytest.raises(ValueError, match="RSS_IDENTITY"):
        c.rss_version(raw, "requests", [])
    with pytest.raises(ValueError, match="ENTITY"):
        c.rss_version(
            b'<!DOCTYPE rss [<!ENTITY secret SYSTEM "file:///etc/passwd">]><rss/>', "lxml", []
        )
