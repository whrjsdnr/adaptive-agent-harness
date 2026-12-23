"""Dual-mode offline composition. Agent fixture raises if accidentally executed."""

import hashlib
import json
from pathlib import Path

import pytest

from adaptive_agent_harness.cli import main
from adaptive_agent_harness.contracts.operating import AgentPreparation, OperatingProfile
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.orchestration import bootstrap
from adaptive_agent_harness.orchestration.personal_incubation import execute_review, prepare_review


@pytest.fixture
def initialized(tmp_path):
    root = tmp_path / "state"
    bootstrap.initialize(root, "PERSONAL", ResourceLimits(cpu_cores=2, ram_bytes=2**30))
    return root


@pytest.mark.parametrize("mode", ["PERSONAL", "SERVER"])
def test_modes_same_core(tmp_path, mode):
    root = tmp_path / "state"
    profile = bootstrap.initialize(root, mode, ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2))
    assert profile.core.require_separate_user_namespace
    assert not profile.core.automatic_execution
    assert bootstrap.load_profile(root) == profile
    before = (root / "state.sqlite").read_bytes()
    assert main(["status", "--db", str(root / "state.sqlite"), "--json"]) == 0
    assert before == (root / "state.sqlite").read_bytes()


def test_init_collision(initialized):
    before = (initialized / "profile.json").read_bytes()
    with pytest.raises(FileExistsError):
        bootstrap.initialize(
            initialized, "SERVER", ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2)
        )
    assert (initialized / "profile.json").read_bytes() == before


def test_symlink_root(tmp_path, initialized):
    alias = tmp_path / "alias"
    alias.symlink_to(initialized, target_is_directory=True)
    with pytest.raises(OSError):
        bootstrap.load_profile(alias)


def test_mode_change_changes_fingerprint(initialized):
    p = bootstrap.load_profile(initialized)
    changed = p.model_copy(update={"mode": "SERVER"})
    assert changed.digest != p.digest


def test_config_db_mismatch(initialized):
    p = json.loads((initialized / "profile.json").read_text())
    p["core"]["max_concurrent"] = 2
    (initialized / "profile.json").write_text(json.dumps(p))
    with pytest.raises(ValueError, match="PROFILE_DATABASE_MISMATCH"):
        bootstrap.load_profile(initialized)


def test_doctor_readonly_no_daemon(initialized, monkeypatch):
    monkeypatch.setattr(
        bootstrap.LocalHostProbe, "_docker_query", lambda *a: pytest.fail("daemon query")
    )
    before = {p.name: p.read_bytes() for p in initialized.iterdir() if p.is_file()}
    result = bootstrap.doctor(initialized)
    assert "USER_NAMESPACE_UNVERIFIED" in result["blockers"]
    assert result["gpu_runtime"] == "UNKNOWN"
    assert before == {p.name: p.read_bytes() for p in initialized.iterdir() if p.is_file()}


def test_static_analyze_never_executes(container_inputs):
    agent, *_ = container_inputs
    analyzed = bootstrap.analyze(Path(agent.source.root))
    assert analyzed.requirement_analysis.execution_verified is False


def test_generate_portable_and_blocked_review(initialized, container_inputs, monkeypatch):
    agent, target, host, _, request = container_inputs
    monkeypatch.setattr(bootstrap, "local_profile", lambda **kw: host)
    record, portable = bootstrap.generate(
        initialized,
        Path(agent.source.root),
        AgentPreparation(request=request, requirements=agent.requirements),
    )
    assert portable.execution_authority is False
    assert "source.root" not in portable.model_dump_json()
    output = bootstrap.revalidate_portable(
        portable, record.agent, target, bootstrap.load_profile(initialized)
    )
    assert output["execution_authority"] is False and output["rebuild"]
    path, review = prepare_review(
        initialized,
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
    assert review["status"] == "BLOCKED"
    assert not Path(review["output"]).exists()
    with pytest.raises(ValueError, match="REVIEW_BLOCKED"):
        execute_review(initialized, path, hashlib.sha256(path.read_bytes()).hexdigest())


def test_cli_defaults_fail_closed(initialized, capsys):
    assert main(["incubate", "--root", str(initialized), "--agent", "missing"]) == 2
    assert "OPERATION_BLOCKED" in capsys.readouterr().err
    assert main(["incubate", "--root", str(initialized), "--execute-approved"]) == 2


def test_missing_db_no_create(tmp_path):
    with pytest.raises(OSError):
        bootstrap.load_profile(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


def test_schema_no_credentials(initialized):
    p = bootstrap.load_profile(initialized).model_dump()
    p["api_key"] = "forbidden"
    with pytest.raises(ValueError):
        OperatingProfile.model_validate(p)


def test_review_mode_binding_and_once_claim(tmp_path, container_inputs, monkeypatch):
    from adaptive_agent_harness.contracts.integration import PlatformConfiguration
    from adaptive_agent_harness.orchestration import personal_incubation as incubation

    agent, _, host, _, request = container_inputs
    root = tmp_path / "trial"
    capacity = ResourceLimits(cpu_cores=2, ram_bytes=2**30)
    bootstrap.initialize(
        root,
        "PERSONAL",
        capacity,
        configuration=PlatformConfiguration(
            capacity=capacity, require_separate_user_namespace=False
        ),
    )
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
            input_sha256="a" * 64, timeout_seconds=2, repetitions=3, expected_stdout="ok\n"
        ),
        docker_sha256="b" * 64,
        image_id="sha256:" + "c" * 64,
    )
    assert review["status"] == "REQUESTED"
    _, insufficient = prepare_review(
        root,
        record,
        BaselinePlan(input_sha256="a" * 64, timeout_seconds=2, repetitions=1),
        docker_sha256="b" * 64,
        image_id="sha256:" + "c" * 64,
    )
    assert insufficient["status"] == "BLOCKED"
    assert "MINIMUM_MEASUREMENTS_REQUIRED" in insufficient["blockers"]
    assert "FUNCTIONAL_EVALUATION_REQUIRED" in insufficient["blockers"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="REVIEW_HASH_MISMATCH"):
        execute_review(root, path, "0" * 64)
    assert not Path(review["output"]).exists()
    old = (root / "profile.json").read_bytes()
    value = json.loads(old)
    value["mode"] = "SERVER"
    (root / "profile.json").write_text(json.dumps(value))
    with pytest.raises(ValueError, match="MODE_OR_IMPLEMENTATION_CHANGED"):
        execute_review(root, path, digest)
    (root / "profile.json").write_bytes(old)

    class NoExecution:
        def __init__(self, *args, **kwargs):
            assert kwargs["stop_on_failed_run"] is True

        def run(self, *args, **kwargs):
            assert len(list(Path(review["output"]).glob("run-*"))) == 3
            raise RuntimeError("OFFLINE_BOUNDARY_STOP")

    monkeypatch.setattr(incubation, "HostBaselineRunner", NoExecution)
    with pytest.raises(RuntimeError, match="OFFLINE_BOUNDARY_STOP"):
        execute_review(root, path, digest)
    with pytest.raises(FileExistsError):
        execute_review(root, path, digest)


def test_initialization_failure_preserves_claim(tmp_path, monkeypatch):
    root = tmp_path / "failed"

    def fail(*args, **kwargs):
        raise RuntimeError("SQLITE_FAILED")

    monkeypatch.setattr(bootstrap, "SQLiteHarnessStateStore", fail)
    with pytest.raises(RuntimeError):
        bootstrap.initialize(root, "PERSONAL", ResourceLimits(cpu_cores=1, ram_bytes=2**27))
    assert root.exists() and not (root / "profile.json").exists()
    with pytest.raises(FileExistsError):
        bootstrap.initialize(root, "PERSONAL", ResourceLimits(cpu_cores=1, ram_bytes=2**27))


def test_bootstrap_bad_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap.platform, "python_version_tuple", lambda: ("3", "11", "0"))
    with pytest.raises(ValueError, match="LINUX_PYTHON_312_REQUIRED"):
        bootstrap.initialize(
            tmp_path / "state", "PERSONAL", ResourceLimits(cpu_cores=1, ram_bytes=2**27)
        )
    assert not (tmp_path / "state").exists()


def test_cli_root_queries(initialized):
    assert main(["runtime", "status", "--root", str(initialized), "--json"]) == 0
    assert main(["results", "--root", str(initialized), "--json"]) == 0


def test_installer_planning_delegates_without_install(initialized, monkeypatch):
    seen = {}

    def prepare(self, *args, **kwargs):
        seen.update(kwargs)
        return "STATIC_PLAN"

    monkeypatch.setattr(bootstrap.PortingManager, "prepare_offline_installation", prepare)
    assert (
        bootstrap.prepare_environment(
            initialized,
            None,
            {},
            sandbox=None,
            runtime_manifest=Path("runtime.json"),
            libraries_manifest=Path("libs.json"),
        )
        == "STATIC_PLAN"
    )
    assert seen["require_distinct_user_namespace"] is True
    assert seen["managed_root"] == initialized / "artifacts"


def test_doctor_blocked_exit_and_missing_candidates(initialized):
    assert main(["doctor", "--root", str(initialized), "--json"]) == 2
    assert main(["incubation", "candidates", "--root", str(initialized)]) == 2


def test_portable_target_and_source_revalidation(initialized, container_inputs, monkeypatch):
    from adaptive_agent_harness.contracts.base import known

    agent, target, host, _, request = container_inputs
    monkeypatch.setattr(bootstrap, "local_profile", lambda **kw: host)
    record, manifest = bootstrap.generate(
        initialized,
        Path(agent.source.root),
        AgentPreparation(request=request, requirements=agent.requirements),
    )
    reduced = target.model_copy(
        update={
            "hardware": target.hardware.model_copy(
                update={
                    "resources": target.hardware.resources.model_copy(
                        update={"ram_bytes": known(1, "offline constraint")}
                    )
                }
            )
        }
    )
    result = bootstrap.revalidate_portable(
        manifest, record.agent, reduced, bootstrap.load_profile(initialized)
    )
    assert "TARGET_CAPACITY_INSUFFICIENT" in result["blockers"]
    altered = manifest.model_copy(update={"source_sha256": "0" * 64})
    with pytest.raises(ValueError, match="PORTABLE_SOURCE_MISMATCH"):
        bootstrap.revalidate_portable(
            altered, record.agent, target, bootstrap.load_profile(initialized)
        )


def test_public_cli_init_analyze_generate(tmp_path, container_inputs, monkeypatch, capsys):
    agent, _, host, _, request = container_inputs
    root = tmp_path / "cli-state"
    assert (
        main(["init", "--mode", "server", "--root", str(root), "--cpu", "2", "--ram-mib", "1024"])
        == 0
    )
    assert main(["agent", "analyze", agent.source.root, "--json"]) == 0
    preparation = tmp_path / "preparation.json"
    preparation.write_text(
        AgentPreparation(request=request, requirements=agent.requirements).model_dump_json()
    )
    monkeypatch.setattr(bootstrap, "local_profile", lambda **kw: host)
    assert (
        main(
            [
                "harness",
                "generate",
                "--agent",
                agent.source.root,
                "--input",
                str(preparation),
                "--root",
                str(root),
            ]
        )
        == 0
    )
    assert main(["harness", "list", "--root", str(root), "--json"]) == 0
    assert "STATIC_VERIFIED" in capsys.readouterr().out
