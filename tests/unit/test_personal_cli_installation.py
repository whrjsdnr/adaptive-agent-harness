"""Personal installation simulation never launches uv, CLI or Agent processes."""

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from tests.unit.test_cli_installation_checks import observations
from tests.unit.test_hatchling_secure_build import archive

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.offline_execution import OfflineInstallationApproval
from adaptive_agent_harness.contracts.personal_cli_installation import (
    PersonalInstallRequest,
    PersonalInstallReview,
)
from adaptive_agent_harness.porting import personal_cli_installation as personal


@pytest.fixture
def case(tmp_path, monkeypatch):
    wheels = []
    pins = {}
    for name in personal.PRODUCT_INSTALL_PINS:
        w = archive(
            tmp_path,
            name,
            "0.1.0.dev0" if name == "adaptive-agent-harness" else "1.0",
            {name.replace("-", "_") + ".py": b'raise RuntimeError("never execute")'},
            scripts="[console_scripts]\naah = adaptive_agent_harness.cli:main\n"
            if name == "adaptive-agent-harness"
            else None,
        )
        wheels.append(
            dict(path=str(tmp_path / w.filename), sha256=w.sha256, size_bytes=w.size_bytes)
        )
        pins[name] = w.sha256
    monkeypatch.setattr(personal, "PRODUCT_INSTALL_PINS", pins)
    python = tmp_path / "python"
    python.write_bytes(b"inert runtime")
    uv = tmp_path / "uv"
    uv.write_bytes(b"inert installer")
    rh = hashlib.sha256(python.read_bytes()).hexdigest()
    uh = hashlib.sha256(uv.read_bytes()).hexdigest()
    monkeypatch.setattr(personal, "PINNED_RUNTIME", rh)
    monkeypatch.setattr(personal, "PINNED_INSTALLER", uh)
    r = PersonalInstallRequest(
        wheels=tuple(wheels),
        interpreter=str(python),
        interpreter_sha256=rh,
        installer=str(uv),
        installer_sha256=uh,
        target=str(tmp_path / "venv"),
        requirements_path=str(tmp_path / "requirements.lock"),
    )
    return r


def approve(plan):
    return PersonalInstallReview(
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        decision="APPROVE",
        acknowledges_user_process_execution=True,
        acknowledges_no_security_sandbox=True,
        acknowledges_content_findings=True,
    )


def test_mock_e2e_and_no_runtime_authority(case):
    plan = personal.prepare_personal_install(case)
    result = personal.simulate_personal_install(
        plan, approve(plan), install_exit_code=0, cli_observations=observations(plan.cli_checks)
    )
    assert result.state == "SIMULATED_SUCCESS" and not result.executed
    assert not result.verification.installed_cli_verified and not plan.sandbox
    assert not Path(case.target).exists()
    assert "--offline" in plan.commands[1] and "--require-hashes" in plan.commands[1]
    with pytest.raises(ValidationError):
        OfflineInstallationApproval.model_validate(approve(plan).model_dump())


@pytest.mark.parametrize(
    "attack", ["wheel", "missing", "runtime", "tool", "symlink", "hardlink", "collision", "lock"]
)
def test_inputs_fail_closed(case, attack):
    wheel = Path(case.wheels[0].path)
    if attack == "wheel":
        wheel.write_bytes(b"changed")
    if attack == "missing":
        wheel.unlink()
    if attack == "runtime":
        Path(case.interpreter).write_bytes(b"changed")
    if attack == "tool":
        Path(case.installer).write_bytes(b"changed")
    if attack == "symlink":
        Path(case.target).symlink_to(wheel.parent, target_is_directory=True)
    if attack == "hardlink":
        os.link(wheel, wheel.parent / "alias")
    if attack == "collision":
        Path(case.target).mkdir()
    if attack == "lock":
        Path(case.requirements_path).write_text("changed")
    with pytest.raises((ValueError, OSError)):
        personal.prepare_personal_install(case)


@pytest.mark.parametrize(
    "failure", ["exit", "timeout", "help", "import", "entrypoint", "approval", "expiry"]
)
def test_failure_and_approval(case, failure):
    plan = personal.prepare_personal_install(case)
    review = approve(plan)
    rows = observations(plan.cli_checks)
    if failure == "help":
        rows[1]["exit_code"] = 1
    if failure == "import":
        rows[0]["exit_code"] = 1
    if failure == "entrypoint":
        rows[0]["metadata"]["entrypoints"] = []
    if failure in ("approval", "expiry"):
        review = review.model_copy(
            update={"plan_sha256": "0" * 64}
            if failure == "approval"
            else {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
        with pytest.raises(ValueError):
            personal.simulate_personal_install(
                plan, review, install_exit_code=0, cli_observations=rows
            )
    else:
        result = personal.simulate_personal_install(
            plan,
            review,
            install_exit_code=1 if failure == "exit" else 0,
            cli_observations=rows,
            timeout=failure == "timeout",
        )
        assert result.state == "SIMULATED_FAILED" and not result.executed
    assert not Path(case.target).exists()


def test_wrong_python_and_missing_wheel(case):
    with pytest.raises(ValidationError):
        PersonalInstallRequest.model_validate(case.model_dump() | {"python_version": "3.13.0"})
    with pytest.raises(ValidationError):
        PersonalInstallRequest.model_validate(case.model_dump() | {"wheels": case.wheels[:-1]})


def test_content_notice_requires_separate_personal_ack(case, monkeypatch):
    original = personal.review_wheels

    def audit(*args, **kwargs):
        result = original(*args, **kwargs)
        result["blockers"] = ["pydantic:CONTENT_POLICY_REJECTED:pydantic/networks.py"]
        return result

    monkeypatch.setattr(personal, "review_wheels", audit)
    plan = personal.prepare_personal_install(case)
    review = approve(plan).model_copy(update={"acknowledges_content_findings": False})
    with pytest.raises(ValueError, match="APPROVAL"):
        personal.validate_personal_approval(plan, review)
    assert plan.content_findings and not plan.managed_install_verified


def test_managed_cli_scope_is_unchanged():
    from adaptive_agent_harness.porting.cli_installation_checks import cli_check_plan

    managed = cli_check_plan("/output/venv")
    personal_plan = cli_check_plan("/output/venv", personal=True)
    assert "NETWORK_NONE_NONROOT_READONLY_INPUTS_RESOURCE_LIMITS" in managed["required_conditions"]
    assert "USER_PROCESS_NOT_SECURITY_SANDBOX" in personal_plan["required_conditions"]
    assert "scope" not in managed
