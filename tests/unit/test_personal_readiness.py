"""Deployment/namespace inspection never creates execution authority."""

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.cli import main
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.readiness import RuntimeCapability
from adaptive_agent_harness.orchestration.bootstrap import initialize
from adaptive_agent_harness.orchestration.readiness import (
    capability_from_info,
    deployment_audit,
    personal_preflight,
    runtime_capability,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def project(tmp_path):
    out = tmp_path / "project"
    out.mkdir()
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(ROOT / name, out / name)
    shutil.copytree(ROOT / "src", out / "src", ignore=shutil.ignore_patterns("__pycache__"))
    return out


def test_deployment_current_source(project):
    result = deployment_audit(project)
    assert result["status"] == "STATIC_VERIFIED"
    assert result["wheel_build"] == "NOT_TESTED"
    assert result["build_backend_lock"] == "UNKNOWN"
    assert result["package_files"]


@pytest.mark.parametrize(
    "before,after,code",
    [
        ("pydantic>=2.13.5,<3", "pydantic>=2.14,<3", "LOCK_DEPENDENCIES_MISMATCH"),
        ("pytest>=9.1.1,<10", "pytest>=9.2,<10", "LOCK_DEV_DEPENDENCIES_MISMATCH"),
        (">=3.12,<3.13", ">=3.13,<3.14", "LOCK_PYTHON_MISMATCH"),
        ("adaptive_agent_harness.cli:main", "wrong.module:main", "CLI_ENTRY_POINT_MISSING"),
    ],
)
def test_metadata_drift(project, before, after, code):
    p = project / "pyproject.toml"
    p.write_text(p.read_text().replace(before, after))
    assert code in deployment_audit(project)["errors"]


def test_missing_package_module(project):
    (project / "src/adaptive_agent_harness/dual_cli.py").unlink()
    assert any("MODULE_MISSING" in e for e in deployment_audit(project)["errors"])


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_linked_distribution_rejected(project, kind):
    p = project / "src/adaptive_agent_harness/cli.py"
    original = p.with_name("original.txt")
    p.rename(original)
    if kind == "symlink":
        p.symlink_to(original)
    else:
        p.hardlink_to(original)
    with pytest.raises((ValueError, OSError)):
        deployment_audit(project)


def test_developer_path_not_exposed(project):
    p = project / "src/adaptive_agent_harness/example.py"
    p.write_text('PATH = "/home/private-person/private-data"\n')
    result = deployment_audit(project)
    assert "DEVELOPER_ABSOLUTE_PATH" in result["errors"]
    assert "private-person" not in json.dumps(result)


@pytest.mark.parametrize(
    "options", [[], ["name=rootless"], ["name=userns"], ["name=seccomp,profile=builtin"]]
)
def test_configuration_not_isolation(options):
    capability = capability_from_info(
        {"ServerVersion": "29.1.3", "SecurityOptions": options, "CgroupVersion": "2"}
    )
    assert capability.separate_user_namespace == "NOT_TESTED"
    assert capability.execution_authority is False
    assert (capability.rootless_configured == "SUPPORTED") == ("name=rootless" in options)


def test_capability_cannot_claim_isolation():
    with pytest.raises(ValidationError):
        RuntimeCapability(separate_user_namespace="SUPPORTED")


def test_default_probe_no_subprocess(monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("unexpected process"))
    assert runtime_capability().evidence_kind == "STATIC"


def test_preflight_readonly_missing_approval(project, tmp_path):
    root = tmp_path / "state"
    initialize(root, "PERSONAL", ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2))
    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    result = personal_preflight(root, project)
    assert result.status == "BLOCKED"
    assert any(c.code == "EXACT_REVIEW_REQUIRED" for c in result.checks)
    assert not result.execution_authority
    assert before == {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
    assert main(["preflight", "--root", str(root), "--project", str(project), "--json"]) == 2


def test_doctor_package_drift_blocks(project, tmp_path, capsys):
    root = tmp_path / "state"
    initialize(root, "PERSONAL", ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2))
    p = project / "uv.lock"
    p.write_text(p.read_text().replace(">=2.13.5,<3", ">=2.14,<3"))
    assert main(["doctor", "--root", str(root), "--project", str(project), "--json"]) == 2
    assert "LOCK_DEPENDENCIES_MISMATCH" in capsys.readouterr().out


def test_preflight_review_binding(tmp_path, project, container_inputs, monkeypatch):
    import hashlib

    from adaptive_agent_harness.contracts.operating import AgentPreparation
    from adaptive_agent_harness.contracts.runtime import BaselinePlan
    from adaptive_agent_harness.orchestration import bootstrap
    from adaptive_agent_harness.orchestration.personal_incubation import prepare_review

    agent, _, host, _, request = container_inputs
    root = tmp_path / "trial"
    initialize(root, "PERSONAL", ResourceLimits(cpu_cores=2, ram_bytes=2**30))
    monkeypatch.setattr(bootstrap, "local_profile", lambda **kw: host)
    record, _ = bootstrap.generate(
        root,
        Path(agent.source.root),
        AgentPreparation(request=request, requirements=agent.requirements),
    )
    path, review = prepare_review(
        root,
        record,
        BaselinePlan(
            input_sha256="a" * 64,
            expected_stdout="ok\n",
            repetitions=3,
            warmups=1,
            timeout_seconds=30,
        ),
        docker_sha256="b" * 64,
        image_id="sha256:" + "c" * 64,
    )
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    result = personal_preflight(root, project, path, digest)
    assert next(c for c in result.checks if c.name == "approval_hash").status == "PASS"
    assert result.status == "BLOCKED"  # Exact hash does not override namespace policy.
    assert not Path(review["output"]).exists()
    review["profile_sha256"] = "0" * 64
    path.write_text(json.dumps(review))
    result = personal_preflight(root, project, path, digest)
    assert next(c for c in result.checks if c.name == "approval_hash").status == "BLOCKED"
    assert next(c for c in result.checks if c.name == "implementation").status == "BLOCKED"


def test_lock_missing_transitive_and_bad_version(project):
    p = project / "uv.lock"
    text = p.read_text().replace('name = "annotated-types"', 'name = "absent-types"', 1)
    p.write_text(text)
    assert "LOCK_TRANSITIVE_PACKAGE_MISSING" in deployment_audit(project)["errors"]


def test_entrypoint_function_absent(project):
    (project / "src/adaptive_agent_harness/cli.py").write_text("pass\n")
    assert "CLI_FUNCTION_MISSING" in deployment_audit(project)["errors"]


def test_docker_query_timeout_unknown(monkeypatch):
    import subprocess

    def timeout(argv, **kwargs):
        assert argv[:3] == ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
        assert kwargs["timeout"] == 5
        raise subprocess.TimeoutExpired(argv, 5)

    monkeypatch.setattr(Path, "is_file", lambda _: True)
    monkeypatch.setattr(subprocess, "run", timeout)
    assert runtime_capability(query_daemon=True).remapping_configured == "UNKNOWN"
