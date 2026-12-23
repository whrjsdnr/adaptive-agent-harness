"""Release inventory and namespace evidence never grant execution permission."""

import pytest

from adaptive_agent_harness.orchestration.readiness import assess_namespace_probe, release_inventory


def test_release_categories_and_no_credential_read(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/code.py").write_text("print(1)\n")
    result = release_inventory(
        tmp_path, ["src/code.py", ".env", "artifacts/receipt.json", ".venv/file"]
    )
    assert result["counts"]["REQUIRED_SOURCE"] == 1
    assert result["auto_stage"] is False
    assert all(e["sha256"] is None for e in result["entries"] if e["path"] != "src/code.py")


def test_release_keeps_runtime_configuration_excludes_placeholders(tmp_path):
    for name in (".dockerignore", ".python-version"):
        (tmp_path / name).write_text("3.12\n")
    result = release_inventory(tmp_path, [".dockerignore", ".python-version", "src/.gitkeep"])
    assert result["counts"]["CONFIGURATION_OR_TOOLING"] == 2
    assert result["entries"][-1]["decision"] == "EXCLUDE_OR_REVIEW"


def test_namespace_unreadable_proc_fields_remain_unknown():
    result = assess_namespace_probe({}, {"status": None, "namespaces": None})
    assert result["checks"]["Seccomp"] == "UNKNOWN"
    assert result["checks"]["user_namespace"] == "UNKNOWN"
    assert result["status"] == "BLOCKED"


@pytest.mark.parametrize("path", ["/etc/passwd", "../outside", "src/../code.py", "a\\b"])
def test_release_escape(tmp_path, path):
    with pytest.raises(ValueError):
        release_inventory(tmp_path, [path])


@pytest.mark.parametrize("link", ["soft", "hard"])
def test_release_link(tmp_path, link):
    source = tmp_path / "README.md"
    other = tmp_path / "other"
    other.write_text("test")
    if link == "soft":
        source.symlink_to(other)
    else:
        source.hardlink_to(other)
    with pytest.raises(ValueError):
        release_inventory(tmp_path, ["README.md"])


def test_credential_finding_not_exempted(tmp_path):
    p = tmp_path / "test.py"
    (tmp_path / "tests").mkdir()
    p = tmp_path / "tests/test_example.py"
    p.write_text('token = "' + "A" * 32 + '"\n')
    entry = release_inventory(tmp_path, ["tests/test_example.py"])["entries"][0]
    assert entry["decision"] == "REVIEW_REQUIRED"
    assert "A" * 32 not in str(entry)


def probe():
    return {
        "uid": 10001,
        "gid": 10001,
        "pids_max": "16",
        "memory_max": "134217728",
        "cpu_max": "100000 100000",
        "root_write_errno": 30,
        "namespaces": {n: n + "-container" for n in ("user", "pid", "net", "mnt", "ipc")},
        "uid_map": "0 100000 65536",
        "gid_map": "0 100000 65536",
        "status": "NoNewPrivs:\t1\nSeccomp:\t2\nCapEff:\t0000000000000000\nCapBnd:\t0000000000000000",
        "interfaces": "lo: 0 0 0",
    }


def test_namespace_observation_not_authority():
    host = {n: n + "-host" for n in ("user", "pid", "net", "mnt", "ipc")}
    result = assess_namespace_probe(host, probe())
    assert result["status"] == "OBSERVATION_PASS"
    assert not result["execution_authority"]


@pytest.mark.parametrize(
    "key,value",
    [
        ("uid", 0),
        ("pids_max", "max"),
        ("cpu_max", "max 100000"),
        ("uid_map", "0 0 4294967295"),
        ("interfaces", "eth0: 0"),
        ("root_write_errno", None),
    ],
)
def test_bad_isolation(key, value):
    p = probe()
    p[key] = value
    result = assess_namespace_probe({n: n + "-host" for n in p["namespaces"]}, p)
    assert result["status"] == "BLOCKED"


def test_shared_or_missing_namespace():
    p = probe()
    assert assess_namespace_probe(p["namespaces"], p)["checks"]["user_namespace"] == "UNSUPPORTED"
    assert assess_namespace_probe({}, p)["checks"]["user_namespace"] == "UNKNOWN"


def _driver():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "examples/acquire_reviewed_backend.py"
    spec = importlib.util.spec_from_file_location("backend_acquisition_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backend_original_metadata_binding():
    import io
    import zipfile

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(
            "sample-1.0.dist-info/METADATA",
            "Name: sample\nVersion: 1.0\nRequires-Python: >=3.8\nRequires-Dist: packaging>=24\n",
        )
        archive.writestr("sample-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
    record = {
        "filename": "sample-1.0-py3-none-any.whl",
        "requires_python": ">=3.8",
        "requires_dist": ["packaging>=24"],
    }
    assert _driver().verify_metadata(data.getvalue(), record)["name"] == "sample"
    record["requires_dist"] = []
    with pytest.raises(ValueError, match="ORIGINAL_METADATA_CHANGED"):
        _driver().verify_metadata(data.getvalue(), record)


def test_backend_requires_exact_review(tmp_path):
    p = tmp_path / "review.json"
    p.write_text("{}")
    with pytest.raises(ValueError, match="APPROVAL_HASH_MISMATCH"):
        _driver().main(p, "0" * 64)
    assert list(tmp_path.iterdir()) == [p]


def test_build_lock_mismatch(tmp_path):
    import shutil
    from pathlib import Path

    from adaptive_agent_harness.orchestration.readiness import deployment_audit

    root = Path(__file__).resolve().parents[2]
    for name in ("pyproject.toml", "uv.lock", "requirements-build.lock"):
        shutil.copyfile(root / name, tmp_path / name)
    shutil.copytree(root / "src", tmp_path / "src", ignore=shutil.ignore_patterns("__pycache__"))
    assert deployment_audit(tmp_path)["build_backend_lock"] == "CANDIDATE_HASH_LOCKED_NOT_ACQUIRED"
    p = tmp_path / "requirements-build.lock"
    p.write_text(p.read_text().replace("hatchling==1.27.0", "hatchling==1.26.0"))
    assert "BUILD_HASH_LOCK_MISMATCH" in deployment_audit(tmp_path)["errors"]
