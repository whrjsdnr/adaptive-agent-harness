"""Guest CLI path with injected subprocess only; no package installation."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.test_offline_installation_executor import (
    environment_case as environment_case,
)
from tests.unit.test_offline_installation_executor import (
    execution_case as execution_case,
)
from tests.unit.test_offline_installation_executor import (
    install_case as install_case,
)

from adaptive_agent_harness.porting import cli_installation_checks as checks
from adaptive_agent_harness.runtime import installation_driver as driver


@pytest.mark.parametrize("failure", [None, "exit", "timeout", "entrypoint", "state"])
def test_guest_cli_checks(tmp_path, monkeypatch, failure):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to("/runtime/bin/python")
    (venv / "lib").mkdir()
    (venv / "lib64").symlink_to("lib")
    (venv / "bin/aah").write_text("#!" + str(venv / "bin/python") + "\n")
    params = dict(
        output=str(tmp_path),
        output_bytes=67108864,
        environment={},
        runtime_prefix="/runtime",
        interpreter="/runtime/bin/python",
    )
    monkeypatch.setattr(driver, "params", params, raising=False)
    original = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda p: (
            original(Path(checks.__file__)) if str(p) == "/driver/cli_checks.py" else original(p)
        ),
    )
    calls = []

    def fake(argv, **kwargs):
        calls.append(argv)
        if failure == "timeout":
            raise driver.subprocess.TimeoutExpired(argv, 10)
        data = dict(
            name="adaptive-agent-harness",
            version="0.1.0.dev0",
            prefix=str(venv),
            base_prefix="/runtime",
            sys_path=["/runtime/lib", str(venv / "lib")],
            module=str(venv / "lib/pkg.py"),
            entrypoints=[
                dict(name="aah", value="adaptive_agent_harness.cli:main", group="console_scripts")
            ],
        )
        if failure == "entrypoint":
            data["entrypoints"] = []
        kwargs["stdout"].write(json.dumps(data).encode() if len(calls) == 1 else b"help")
        if failure == "state":
            (tmp_path / "state.sqlite").write_text("unexpected")
        return SimpleNamespace(returncode=1 if failure == "exit" else 0)

    monkeypatch.setattr(driver.subprocess, "run", fake)
    report = {}
    if failure:
        with pytest.raises((ValueError, driver.subprocess.TimeoutExpired)):
            driver.run_cli_checks(venv, report)
        assert not report.get("cli_validation_passed")
    else:
        driver.run_cli_checks(venv, report)
        assert report["cli_validation_passed"] and len(calls) == 4


def test_install_scope_is_exact():
    from adaptive_agent_harness.porting.cli_installation_checks import (
        PRODUCT_INSTALL_PINS,
        validate_product_install_scope,
    )

    p = SimpleNamespace(
        specification=SimpleNamespace(
            dependencies=SimpleNamespace(
                wheels=[SimpleNamespace(name=n, sha256=h) for n, h in PRODUCT_INSTALL_PINS.items()]
            )
        ),
        sandbox=SimpleNamespace(cpu_cores=1, ram_bytes=536870912, pids=16, timeout_seconds=180),
        require_distinct_user_namespace=True,
    )
    validate_product_install_scope(p)
    p.require_distinct_user_namespace = False
    with pytest.raises(ValueError, match="NAMESPACE"):
        validate_product_install_scope(p)
    p.require_distinct_user_namespace = True
    p.specification.dependencies.wheels[0].sha256 = "0" * 64
    with pytest.raises(ValueError, match="INPUTS"):
        validate_product_install_scope(p)


def test_opt_in_changes_approval_hash(execution_case):
    from adaptive_agent_harness.contracts.base import content_hash

    executor, plan, approval, roots, fake = execution_case
    changed = plan.model_copy(update={"cli_validation": True})
    assert content_hash(changed.model_dump(mode="json")) != approval.plan_sha256
    with pytest.raises(ValueError, match="APPROVAL"):
        executor.execute(changed, approval, wheel_roots=roots)
    assert not fake.calls
