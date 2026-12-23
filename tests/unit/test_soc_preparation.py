import hashlib
import json

import pytest

from adaptive_agent_harness.contracts import AgentProfile
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.harness import ContainerHarnessBuilder
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.soc import dependency_audit, prepare_soc


@pytest.fixture
def soc_source(tmp_path):
    root = tmp_path / "soc"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname="autonomous-soc-agent"\nrequires-python=">=3.12"\n'
        'dependencies=["pydantic>=2.13.5"]\n'
        '[build-system]\nrequires=["uv_build>=0.12.8,<0.13.0"]\nbuild-backend="uv_build"\n'
    )
    (root / "uv.lock").write_text('[[package]]\nname="pydantic"\nversion="2.13.5"\n')
    (root / "README.md").write_text("Synthetic source for preparation tests only")
    for name in ("__main__", "command_center", "scenarios", "composition", "tools"):
        path = root / f"src/soc_agent/demo/{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        # If any preparation path imports this module, the test must fail.
        path.write_text('raise RuntimeError("Agent must never run during analysis")\n')
    css = root / "src/soc_agent/api/dashboard/style.css"
    css.parent.mkdir(parents=True)
    css.write_text("body {}")
    (root / ".env").write_text("SECRET_SHOULD_NOT_BE_READ=sentinel")
    return root


def test_review_package_round_trip_and_policies(soc_source, tmp_path, host):
    before = {
        p.relative_to(soc_source): p.read_bytes() for p in soc_source.rglob("*") if p.is_file()
    }
    path = prepare_soc(soc_source, tmp_path / "review", host)
    report = json.loads(path.read_bytes())
    package = path.parent / report["package"]
    manifest = ContainerHarnessBuilder().verify(package)
    spec = ContainerHarnessSpecification.model_validate_json(
        (package / "harness.yaml").read_bytes()
    )
    profile = AgentProfile.model_validate_json((path.parent / "agent.json").read_bytes())
    assert report["agent_source_sha256"] == profile.source.content_sha256
    assert report["source_bundle_sha256"] == manifest.source_bundle_sha256
    assert (
        report["manifest_sha256"]
        == hashlib.sha256((package / "manifest.json").read_bytes()).hexdigest()
    )
    assert spec.network.effective_network_mode == "none"
    assert spec.security.user_id > 0
    assert spec.security.cap_drop == ("ALL",)
    assert spec.security.no_new_privileges and not spec.security.privileged
    assert spec.mounts == () and spec.environment_references == {}
    assert spec.resource_limits.cpu_cores == 2
    assert spec.resource_limits.ram_bytes == 2**30
    assert spec.source_complete.value is None
    assert "src/soc_agent/api/dashboard/style.css" in spec.source_files
    assert ".env" not in spec.source_files
    assert not report["execution_authorized"] and not report["execution_verified"]
    assert report["baseline"]["runs"] == []
    assert report["baseline"]["wall_clock_seconds"] is None
    assert report["candidate_experiments"] == []
    assert report["functional_validation"] == "UNKNOWN"
    assert before == {
        p.relative_to(soc_source): p.read_bytes() for p in soc_source.rglob("*") if p.is_file()
    }
    with pytest.raises(FileExistsError):
        prepare_soc(soc_source, path.parent, host)
    (package / "agent/src/soc_agent/demo/scenarios.py").write_text("changed")
    with pytest.raises(ValueError):
        ContainerHarnessBuilder().verify(package)


def test_source_output_overlap_rejected(soc_source, host):
    with pytest.raises(ValueError, match="OUTPUT_MUST_BE_SEPARATE"):
        prepare_soc(soc_source, soc_source / "output", host)
    assert not (soc_source / "output").exists()


def test_missing_runtime_asset_rejected(soc_source, tmp_path, host):
    (soc_source / "src/soc_agent/api/dashboard/style.css").unlink()
    with pytest.raises(ValueError):
        prepare_soc(soc_source, tmp_path / "review", host)
    assert not (tmp_path / "review").exists()


def test_lock_metadata_is_not_installation_evidence(soc_source):
    (finding,) = dependency_audit(soc_source)
    assert finding["satisfies_declaration"] is True
    assert finding["installation_verified"] is False
    (soc_source / "uv.lock").write_text('[[package]]\nname="pydantic"\nversion="1.0"\n')
    (finding,) = dependency_audit(soc_source)
    assert finding["satisfies_declaration"] is False


def test_symlink_source_asset_rejected(soc_source, tmp_path, host):
    asset = soc_source / "src/soc_agent/api/dashboard/style.css"
    asset.unlink()
    asset.symlink_to(soc_source / "README.md")
    with pytest.raises(ValueError):
        prepare_soc(soc_source, tmp_path / "review", host)


def test_concurrent_source_change_never_publishes_success(soc_source, tmp_path, host, monkeypatch):
    original = PortingManager.prepare_harness

    def changed(manager, *args, **kwargs):
        package = original(manager, *args, **kwargs)
        (soc_source / "src/soc_agent/demo/scenarios.py").write_text("# concurrent edit\n")
        return package

    monkeypatch.setattr(PortingManager, "prepare_harness", changed)
    output = tmp_path / "review"
    with pytest.raises(ValueError, match="SOC_SOURCE_CHANGED"):
        prepare_soc(soc_source, output, host)
    assert not (output / "inconclusive.json").exists()


def test_output_parent_symlink_cannot_write_into_source(soc_source, tmp_path, host):
    alias = tmp_path / "alias"
    alias.symlink_to(soc_source, target_is_directory=True)
    with pytest.raises(ValueError, match="OUTPUT_MUST_BE_SEPARATE"):
        prepare_soc(soc_source, alias / "review", host)
    assert not (soc_source / "review").exists()
