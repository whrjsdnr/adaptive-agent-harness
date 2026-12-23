"""Authority, tampering, fail-closed cleanup; no commands or installation occur here."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.fixtures.offline_installation_case import write_fixture_wheel
from tests.unit.test_environment_provisioning import environment_case as environment_case
from tests.unit.test_final_installation_policy import install_case as install_case
from tests.unit.test_final_installation_policy import plan as historical_plan

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.offline_execution import OfflineInstallationApproval
from adaptive_agent_harness.porting.offline_installation import SecureOfflineInstallationExecutor


class FakeSandbox:
    """Control-flow evidence only, not actual Docker/uv enforcement."""

    def __init__(self, **updates):
        self.calls = []
        self.updates = updates

    def run(self, root, plan):
        self.calls.append(plan)
        assert (root / "readonly/uv").stat().st_mode & 0o777 == 0o555
        assert (root / "driver/install.py").stat().st_mode & 0o777 == 0o444
        return (
            dict(
                host_policy_verified=True,
                probe_passed=True,
                installation_passed=True,
                container_exit_code=0,
                cleanup_verified=True,
            )
            | self.updates
        )


@pytest.fixture
def execution_case(install_case):
    managed, inputs, spec, runtime, libraries, sandbox = install_case
    spec = write_fixture_wheel(inputs, spec)
    old = historical_plan(
        (managed, inputs, spec, runtime, libraries, sandbox), require_distinct_user_namespace=False
    )
    fake = FakeSandbox()
    executor = SecureOfflineInstallationExecutor(fake)
    plan = executor.prepare(old)
    assert not plan.blockers
    approval = approve(plan)
    roots = {w.filename: inputs for w in spec.dependencies.wheels}
    return executor, plan, approval, roots, fake


def approve(plan, **updates):
    values = dict(
        approved_by="explicit inert fixture approval",
        decision="APPROVE",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
    )
    values.update(updates)
    return OfflineInstallationApproval(**values)


def test_one_exact_approval_and_receipt_no_publication(execution_case):
    e, p, a, roots, fake = execution_case
    r = e.execute(p, a, wheel_roots=roots)
    assert r.state == "VALIDATED_EPHEMERAL"
    assert r.cleanup_verified and r.staging_removed and r.input_integrity_verified
    assert not r.environment_published
    assert not Path(p.installation.candidate_root).exists()
    saved = next(Path(p.installation.managed_root).glob("*.result.json"))
    assert json.loads(saved.read_text())["plan_sha256"] == a.plan_sha256
    with pytest.raises(FileExistsError):
        e.execute(p, a, wheel_roots=roots)
    assert len(fake.calls) == 1


@pytest.mark.parametrize("failure", ["missing", "expired", "reject", "plan", "implementation"])
def test_approval_failure_never_stages_or_runs(execution_case, failure):
    e, p, a, roots, fake = execution_case
    if failure == "missing":
        a = None
    elif failure == "expired":
        a = approve(p, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    elif failure == "reject":
        a = approve(p, decision="REJECT")
    elif failure == "plan":
        a = approve(p, plan_sha256="a" * 64)
    else:
        p = p.model_copy(update={"executor_sha256": "a" * 64})
        a = approve(p)
    with pytest.raises(ValueError):
        e.execute(p, a, wheel_roots=roots)
    assert not fake.calls and not list(Path(p.installation.managed_root).iterdir())


@pytest.mark.parametrize("input_kind", ["wheel", "runtime", "uv", "manifest", "source"])
def test_changed_inputs_block_before_execution(execution_case, input_kind):
    e, p, a, roots, fake = execution_case
    s = p.installation.specification
    paths = {
        "wheel": next(iter(roots.values())) / s.dependencies.wheels[0].filename,
        "runtime": Path(s.interpreter),
        "uv": Path(s.installer),
        "manifest": Path(p.installation.runtime_manifest),
        "source": Path(s.source_root) / "app.py",
    }
    paths[input_kind].write_bytes(b"tampered")
    with pytest.raises((ValueError, json.JSONDecodeError)):
        e.execute(p, a, wheel_roots=roots)
    assert not fake.calls


@pytest.mark.parametrize("change", ["output", "mount", "hook", "userns", "disk"])
def test_scope_or_resource_tampering_rejected(execution_case, change):
    e, p, a, roots, fake = execution_case
    raw = p.model_dump(mode="json")
    if change == "output":
        raw["installation"]["candidate_root"] += "/escape"
    elif change == "mount":
        raw["mounts"][0]["source"] = "/etc"
    elif change == "hook":
        raw["uv_hook_sha256"] = "f" * 64
    elif change == "userns":
        raw["installation"]["require_distinct_user_namespace"] = True
    else:
        raw["output_bytes"] = 1024**3
    with pytest.raises((ValueError, ValidationError)):
        p = type(p).model_validate(raw)
        e.execute(p, approve(p), wheel_roots=roots)
    assert not fake.calls


@pytest.mark.parametrize("status", ["failure", "timeout", "oom", "cleanup"])
def test_failed_installation_cleanup_and_unknown(execution_case, status):
    e, p, a, roots, fake = execution_case
    fake.updates = {"installation_passed": False}
    if status == "timeout":
        fake.updates["timeout"] = True
    elif status == "oom":
        fake.updates["oom_killed"] = True
    elif status == "cleanup":
        fake.updates["cleanup_verified"] = False
    r = e.execute(p, a, wheel_roots=roots)
    assert r.state == ("UNKNOWN" if status == "cleanup" else "FAILED")
    assert Path(p.installation.candidate_root).exists() == (status == "cleanup")
    assert not r.environment_published


def test_prepare_failure_preserves_prior_results(execution_case, monkeypatch):
    e, p, a, roots, fake = execution_case
    original = Path(p.installation.managed_root) / "prior.json"
    original.write_text("unchanged")
    monkeypatch.setattr(
        e, "_stage", lambda *args: (_ for _ in ()).throw(ValueError("STAGE_FAILED"))
    )
    r = e.execute(p, a, wheel_roots=roots)
    assert r.state == "FAILED" and r.staging_removed and not fake.calls
    assert original.read_text() == "unchanged"


def test_default_userns_and_no_pth_policy_grant(install_case):
    e = SecureOfflineInstallationExecutor()
    p = e.prepare(historical_plan(install_case))
    assert "DISTINCT_USER_NAMESPACE_NOT_VERIFIED" in p.blockers
    assert not p.installation.execute_authorized


def test_sitecustomize_is_never_started(install_case):
    managed, inputs, spec, *_ = install_case
    with pytest.raises(ValueError, match="STARTUP_HOOK"):
        write_fixture_wheel(
            inputs,
            spec,
            extra={"sitecustomize.py": b'raise RuntimeError("MUST NOT EXECUTE STARTUP CODE")\n'},
        )
    assert not list(managed.iterdir())


def test_unapproved_pth_and_credential_rejected_before_runtime(install_case):
    _, inputs, spec, *_ = install_case
    for extra in (
        {"unexpected.pth": b"import forbidden\n"},
        {"fixture_dependency/private.py": ("token = 'sk-" + "x" * 32 + "'\n").encode()},
    ):
        with pytest.raises(ValueError):
            write_fixture_wheel(inputs, spec, extra=extra)


def test_symlink_candidate_cannot_replace_existing_directory(execution_case, tmp_path):
    e, p, a, roots, fake = execution_case
    protected = tmp_path / "protected"
    protected.mkdir()
    (protected / "keep").write_text("untouched")
    Path(p.installation.candidate_root).symlink_to(protected, target_is_directory=True)
    with pytest.raises(ValueError):
        e.execute(p, a, wheel_roots=roots)
    assert not fake.calls and (protected / "keep").read_text() == "untouched"


def test_crashed_start_marker_is_not_retried(execution_case):
    e, p, a, roots, fake = execution_case
    marker = Path(p.installation.managed_root) / (
        "installation-" + str(p.installation.specification.environment_id) + ".started.json"
    )
    marker.write_text('{"state":"UNKNOWN"}')
    with pytest.raises(FileExistsError):
        e.execute(p, a, wheel_roots=roots)
    assert not fake.calls and marker.read_text() == '{"state":"UNKNOWN"}'


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "python_link"])
def test_installed_file_inventory_rejects_links_outside_manifest(tmp_path, monkeypatch, attack):
    from adaptive_agent_harness.runtime import installation_driver as driver

    root = tmp_path / "output"
    root.mkdir()
    protected = tmp_path / "protected"
    protected.write_text("untouched")
    monkeypatch.setattr(
        driver, "params", {"interpreter": "/approved/python", "output_bytes": 4096}, raising=False
    )
    if attack == "hardlink":
        import os

        os.link(protected, root / "injected.py")
    elif attack == "python_link":
        (root / "bin").mkdir()
        (root / "bin/python").symlink_to(protected)
    else:
        (root / "site").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="LINK"):
        driver.inventory(root)
    assert protected.read_text() == "untouched"
