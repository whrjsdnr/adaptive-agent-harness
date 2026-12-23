"""Product packaging inputs are static; no backend or Agent execution."""

import pytest
from examples.prepare_personal_cli_package import product_inventory

from adaptive_agent_harness.orchestration.readiness import deployment_audit


@pytest.fixture
def product(tmp_path):
    for name in (".gitignore", "README.md", "pyproject.toml", "requirements-build.lock", "uv.lock"):
        (tmp_path / name).write_text("fixture")
    p = tmp_path / "src/adaptive_agent_harness"
    p.mkdir(parents=True)
    (p / "cli.py").write_text('raise RuntimeError("Must never execute")')
    return tmp_path


def test_inventory_hashes_and_exclusions(product):
    p = product / "src/adaptive_agent_harness"
    (p / "__pycache__").mkdir()
    (p / "__pycache__/cli.pyc").write_bytes(b"not source")
    (p / ".gitkeep").write_text("")
    files, attrs = product_inventory(product)
    assert len(files) == 6
    assert attrs["src/adaptive_agent_harness/cli.py"]["hardlinks"] == 1
    old = files["src/adaptive_agent_harness/cli.py"]
    (p / "cli.py").write_text("changed")
    assert product_inventory(product)[0]["src/adaptive_agent_harness/cli.py"] != old


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory_symlink", "writable", "data"])
def test_inventory_rejects_unsafe_inputs(product, kind):
    p = product / "src/adaptive_agent_harness"
    if kind == "symlink":
        (p / "other.py").symlink_to(p / "cli.py")
    elif kind == "hardlink":
        (p / "other.py").hardlink_to(p / "cli.py")
    elif kind == "directory_symlink":
        (p / "external").symlink_to(product, target_is_directory=True)
    elif kind == "writable":
        (p / "cli.py").chmod(0o666)
    else:
        (p / "credential.txt").write_text("must not silently package data")
    with pytest.raises(ValueError):
        product_inventory(product)


def test_current_entrypoint_lock_and_all_interactive_modules():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    audit = deployment_audit(root)
    assert audit["errors"] == []
    files, _ = product_inventory(root)
    for name in (
        "interactive_cli.py",
        "contracts/preparation.py",
        "llm/natural_preparation.py",
        "llm/providers.py",
        "llm/orchestrator.py",
        "llm/session.py",
        "__main__.py",
    ):
        assert "src/adaptive_agent_harness/" + name in files
