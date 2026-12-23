"""Offline evidence validation; never import or install candidate packages."""

from pathlib import Path

import pytest

from adaptive_agent_harness.orchestration.readiness import deployment_audit
from adaptive_agent_harness.porting.cli_installation_checks import (
    cli_check_plan,
    validate_cli_observations,
)


def observations(plan):
    rows = [
        dict(argv=a, exit_code=0, timeout=False, truncated=False, state_files_unchanged=True)
        for a in plan["commands"]
    ]
    rows[0]["metadata"] = dict(
        name="adaptive-agent-harness",
        version="0.1.0.dev0",
        prefix=plan["venv"],
        module=plan["venv"] + "/lib/package.py",
        entrypoints=[
            dict(name="aah", value="adaptive_agent_harness.cli:main", group="console_scripts")
        ],
    )
    return rows


def test_fixed_help_and_metadata_contract():
    plan = cli_check_plan("/private/output/venv")
    assert not plan["execution_authorized"]
    assert [a[1:] for a in plan["commands"][1:]] == [
        ["--help"],
        ["chat", "--help"],
        ["doctor", "--help"],
    ]
    validate_cli_observations(plan, observations(plan))


@pytest.mark.parametrize(
    "change", ["argv", "exit", "timeout", "missing", "state", "metadata", "plan"]
)
def test_fail_closed(change):
    plan = cli_check_plan("/private/output/venv")
    rows = observations(plan)
    if change == "argv":
        rows[1]["argv"] = ["docker", "run"]
    if change == "exit":
        rows[1]["exit_code"] = 1
    if change == "timeout":
        rows[1]["timeout"] = True
    if change == "missing":
        rows.pop()
    if change == "state":
        rows[1]["state_files_unchanged"] = False
    if change == "metadata":
        rows[0]["metadata"]["module"] = "/outside/pkg.py"
    if change == "plan":
        plan["commands"][1].append("run")
    with pytest.raises(ValueError):
        validate_cli_observations(plan, rows)


@pytest.mark.parametrize(
    "path", ["relative/venv", "/output/../venv", "/output//venv", "/output/env"]
)
def test_unsafe_prefix(path):
    with pytest.raises(ValueError):
        cli_check_plan(path)


def test_historical_build_path_is_visible_and_exact(monkeypatch):
    import adaptive_agent_harness.orchestration.readiness as readiness

    root = Path(__file__).resolve().parents[2]
    result = deployment_audit(root)
    assert result["historical_build_scope_locations"]
    assert "DEVELOPER_ABSOLUTE_PATH" not in result["errors"]
    original = readiness._read

    def changed(root, relative):
        raw = original(root, relative)
        if relative.endswith("/trusted_product.py"):
            raw += b"\n# changed\n"
        return raw

    monkeypatch.setattr(readiness, "_read", changed)
    assert "DEVELOPER_ABSOLUTE_PATH" in deployment_audit(root)["errors"]
