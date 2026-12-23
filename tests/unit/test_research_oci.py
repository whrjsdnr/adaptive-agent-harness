"""Offline sealing and isolation contracts; no user Agent code or Docker execution."""

import base64
import csv
import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.contracts.research_session import ResearchSessionRequest
from adaptive_agent_harness.porting.research_oci import (
    seal_installed_runtime,
    verify_sealed_runtime,
)
from adaptive_agent_harness.runtime.research_entrypoint import BoundedOutput, save


def installation(tmp_path, *, extra=None):
    site = tmp_path / "site"
    site.mkdir()
    files = {
        "sample/__init__.py": b"raise RuntimeError('must never import while sealing')\n",
        "sample-1.0.dist-info/METADATA": b"Name: sample\nVersion: 1.0\n",
        **(extra or {}),
    }
    rows = []
    for name, raw in files.items():
        path = site / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
        rows.append([name, "sha256=" + digest, str(len(raw))])
    record = site / "sample-1.0.dist-info/RECORD"
    with record.open("w") as stream:
        writer = csv.writer(stream)
        writer.writerows([*rows, [str(record.relative_to(site)), "", ""]])
    return site


def test_seal_without_import_and_copy_independently(tmp_path):
    site = installation(tmp_path)
    files, manifest = seal_installed_runtime(site, {"sample": "1.0"})
    output = tmp_path / "sealed"
    for name, data in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        assert path.stat().st_nlink == 1
    verify_sealed_runtime(output, manifest)
    assert manifest["authority"] is False
    assert manifest["oci_import_verified"] is False
    copied = output / "python-env/sample/__init__.py"
    copied.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="SEALED_BYTES_CHANGED"):
        verify_sealed_runtime(output, manifest)


@pytest.mark.parametrize("mode", ["missing", "version", "tamper", "symlink", "directory-link"])
def test_installed_failure_boundaries(tmp_path, mode):
    site = installation(tmp_path)
    path = site / "sample/__init__.py"
    required = {"sample": "1.0"}
    if mode == "missing":
        required["absent"] = "2"
    elif mode == "version":
        required["sample"] = "2"
    elif mode == "tamper":
        path.write_bytes(b"modified")
    elif mode == "symlink":
        path.unlink()
        path.symlink_to("/etc/passwd")
    else:
        path.unlink()
        path.parent.rmdir()
        path.parent.symlink_to("/etc", target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        seal_installed_runtime(site, required)


def test_pth_not_copied_or_executed(tmp_path):
    site = installation(tmp_path, extra={"editable.pth": b"import raise_sentinel\n"})
    files, manifest = seal_installed_runtime(site, {"sample": "1.0"})
    assert "python-env/editable.pth" not in files
    assert manifest["skipped"] == [{"path": "editable.pth", "reason": "NO_EDITABLE_PATH_EXECUTION"}]


@pytest.mark.parametrize(
    "bad", ["/etc/passwd", "../escape", "sample/../../escape", "sample/./file"]
)
def test_record_traversal_rejected(tmp_path, bad):
    site = installation(tmp_path)
    with (site / "sample-1.0.dist-info/RECORD").open("a") as stream:
        csv.writer(stream).writerow([bad, "sha256=bad", "1"])
    with pytest.raises(ValueError, match="UNSAFE_PATH"):
        seal_installed_runtime(site, {"sample": "1.0"})


def test_unhashed_runtime_rejected(tmp_path):
    site = installation(tmp_path)
    with (site / "sample-1.0.dist-info/RECORD").open("a") as stream:
        csv.writer(stream).writerow(["sample/__init__.py", "", ""])
    with pytest.raises(ValueError, match="UNHASHED_RUNTIME"):
        seal_installed_runtime(site, {"sample": "1.0"})


def test_unknown_files_and_directory_links_rejected(tmp_path):
    site = installation(tmp_path)
    _, manifest = seal_installed_runtime(site, {"sample": "1.0"})
    with pytest.raises(ValueError, match="FILESET_CHANGED"):
        verify_sealed_runtime(site, manifest)
    (site / "extra").symlink_to("/tmp", target_is_directory=True)
    with pytest.raises(ValueError, match="LINK_REJECTED"):
        verify_sealed_runtime(site, manifest)


def test_no_receipt_overwrite_and_output_limit(tmp_path):
    path = tmp_path / "receipt.json"
    save(path, {"success": False})
    with pytest.raises(FileExistsError):
        save(path, {"success": True})
    assert b"false" in path.read_bytes()
    output = BoundedOutput()
    with pytest.raises(ValueError, match="STDOUT_LIMIT"):
        output.write("a" * (1024**2 + 1))


@pytest.mark.parametrize(
    "failure", ["python", "architecture", "dependency", "source", "console", "versions"]
)
def test_namespace_probe_rejects_drift_before_agent_import(tmp_path, monkeypatch, failure):
    import sys

    from adaptive_agent_harness.runtime.research_entrypoint import verify_environment

    root, source = tmp_path / "harness", tmp_path / "agent"
    root.mkdir()
    source.mkdir()
    (root / "research-console.py").write_bytes(b"unexecuted console")
    (root / "dependency.py").write_bytes(b"unexecuted dependency")
    (source / "app.py").write_bytes(b"unexecuted Agent")

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    manifest = {
        "files": {"dependency.py": sha(root / "dependency.py")},
        "source_files": {"app.py": sha(source / "app.py")},
        "console_sha256": sha(root / "research-console.py"),
        "required": {"missing-package": "1"},
    }
    monkeypatch.setattr(sys, "path", sys.path.copy())
    if failure == "python":
        monkeypatch.setattr(sys, "version_info", (3, 11))
    elif failure == "architecture":
        monkeypatch.setattr("platform.machine", lambda: "aarch64")
    elif failure in {"dependency", "source", "console"}:
        path = {
            "dependency": root / "dependency.py",
            "source": source / "app.py",
            "console": root / "research-console.py",
        }[failure]
        path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="RESEARCH_"):
        verify_environment(root, source, manifest)


def request():
    return dict(
        project_root="/repo/aah",
        source_root="/repo/Agent",
        package_sha256="a" * 64,
        lock_sha256="b" * 64,
        implementation_sha256="c" * 64,
        environment_manifest_sha256="d" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def test_request_has_no_authority():
    value = ResearchSessionRequest(**request())
    assert value.execution_authority is False
    assert value.max_live_runs == 5
    assert value.session_seconds == 2700


@pytest.mark.parametrize(
    "change",
    [
        {"execution_authority": True},
        {"status": "APPROVED"},
        {"max_live_runs": 6},
        {"network": "bridge"},
        {"source_root": "/repo/aah/agent"},
        {"expires_at": datetime.now(UTC) + timedelta(days=2)},
        {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
    ],
)
def test_proposed_session_cannot_expand_or_grant(change):
    with pytest.raises(ValueError):
        ResearchSessionRequest(**{**request(), **change})


def test_runtime_bundle_preserves_public_ca_without_relaxing_source_paths(
    tmp_path, container_inputs
):
    from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest
    from adaptive_agent_harness.harness import (
        ContainerHarnessBuilder,
        HarnessSpecificationGenerator,
    )
    from adaptive_agent_harness.porting.research_oci import prepare_research_runtime_context

    profile, target, host, report, request = container_inputs
    with pytest.raises(ValueError):
        ContainerHarnessRequest.model_validate(
            {**request.model_dump(), "support_files": {"certifi/cacert.pem": "a" * 64}}
        )
    spec = HarnessSpecificationGenerator().generate(profile, target, host, report, request)
    package = ContainerHarnessBuilder().build(spec, profile, target, host, output_root=tmp_path)
    site = installation(tmp_path, extra={"certifi/cacert.pem": b"public CA test data"})
    files, manifest = seal_installed_runtime(site, {"sample": "1.0"})
    context = tmp_path / "context"
    inventory = prepare_research_runtime_context(package.directory, context, files, manifest)
    assert inventory["python-env/certifi/cacert.pem"]["kind"] == "regular"
    assert (context / "python-env/certifi/cacert.pem").stat().st_nlink == 1
    assert not any(
        line.startswith("RUN ") for line in (context / "Dockerfile").read_text().splitlines()
    )
    ContainerHarnessBuilder().verify(package.directory)
    files["python-env/certifi/cacert.pem"] = b"changed"
    with pytest.raises(ValueError, match="CONTEXT_BYTES_CHANGED"):
        prepare_research_runtime_context(package.directory, tmp_path / "altered", files, manifest)


def test_build_plan_uses_pinned_client_local_base_and_owned_tag(tmp_path, monkeypatch):
    from uuid import uuid4

    from adaptive_agent_harness.porting.research_oci import research_build_arguments
    from adaptive_agent_harness.runtime import buildx_session

    binary = (
        tmp_path
        / "artifacts/phase13-buildkit-session-integration-20261022/tools/buildx-v0.30.1.linux-amd64"
    )
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"inert unit-test executable bytes")
    binary.chmod(0o700)
    monkeypatch.setattr(buildx_session, "BUILDX_BYTES", binary.stat().st_size)
    monkeypatch.setattr(
        buildx_session, "BUILDX_SHA256", hashlib.sha256(binary.read_bytes()).hexdigest()
    )
    session = uuid4()
    plan = research_build_arguments(
        project=tmp_path,
        output=tmp_path / "output",
        context=tmp_path / "context",
        session_id=session,
    )
    assert "aah-research-runtime:" + str(session) in plan["argv"]
    assert "--network=none" in plan["argv"] and "--pull=false" in plan["argv"]
    assert any("=oci-layout://" in value for value in plan["argv"])
    assert "EXPERIMENTAL_BUILDKIT_SOURCE_POLICY" in plan["environment"]
    assert plan["executed"] is False
    assert not (tmp_path / "output").exists()
    second = research_build_arguments(
        project=tmp_path,
        output=tmp_path / "attempts/build-02",
        context=tmp_path / "context",
        session_id=session,
        attempt_number=2,
    )
    assert "aah-research-runtime:" + str(session) + "-02" in second["argv"]
    assert second["local_base_export"]["archive"] != plan["local_base_export"]["archive"]
    with pytest.raises(ValueError, match="ATTEMPT_NUMBER_INVALID"):
        research_build_arguments(
            project=tmp_path,
            output=tmp_path / "bad",
            context=tmp_path / "context",
            session_id=session,
            attempt_number=4,
        )
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError, match="BUILDX_BINARY_CHANGED"):
        research_build_arguments(
            project=tmp_path,
            output=tmp_path / "output",
            context=tmp_path / "context",
            session_id=session,
        )
