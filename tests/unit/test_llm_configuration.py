"""Shared selection and local-only status; no real Provider calls."""

import json

import pytest

from adaptive_agent_harness import provider_cli
from adaptive_agent_harness.contracts.llm import LLMConfiguration
from adaptive_agent_harness.llm.configuration import load_configuration


@pytest.fixture(autouse=True)
def clean_selection(monkeypatch):
    monkeypatch.delenv("AAH_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("AAH_LLM_MODEL", raising=False)


def test_defaults_and_openai_environment(monkeypatch, capsys):
    assert load_configuration().provider == "openrouter"
    monkeypatch.setenv("AAH_LLM_PROVIDER", "openai")
    assert load_configuration().model == "gpt-5.4-mini"
    monkeypatch.setenv("AAH_LLM_MODEL", "gpt-5.4-mini")
    assert provider_cli.main(["status"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["provider"], result["model"]) == ("openai", "gpt-5.4-mini")
    assert result["credential_read"] is False
    assert result["network_requests"] == 0
    assert load_configuration().network_enabled is False


def test_explicit_config_precedes_even_invalid_environment(tmp_path, monkeypatch, capsys):
    path = tmp_path / "configuration.json"
    path.write_text(LLMConfiguration(provider="openai", model="gpt-5.4-mini").model_dump_json())
    monkeypatch.setenv("AAH_LLM_PROVIDER", "not-a-provider")
    monkeypatch.setenv("AAH_LLM_MODEL", "invalid model")
    assert load_configuration(str(path)).provider == "openai"
    assert provider_cli.main(["status", "--configuration", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "gpt-5.4-mini"
    path.write_text("{}")
    assert provider_cli.main(["status", "--configuration", str(path)]) == 1


def test_status_does_not_read_credentials_or_query(monkeypatch, capsys):
    from adaptive_agent_harness.llm import account_readiness, configuration

    original = configuration.os.environ.get

    def get(name, *args):
        assert not name.endswith("API_KEY")
        return original(name, *args)

    monkeypatch.setattr(configuration.os.environ, "get", get)
    monkeypatch.setattr(account_readiness, "query_files", lambda *a: pytest.fail("remote query"))
    monkeypatch.setenv("AAH_LLM_PROVIDER", "openai")
    assert provider_cli.main(["status"]) == 0
    capsys.readouterr()
    assert (
        provider_cli.main(
            [
                "status",
                "--remote",
                "--plan",
                "unused",
                "--approval",
                "unused",
                "--approval-sha256",
                "a" * 64,
            ]
        )
        == 1
    )


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_configuration_link_rejected(tmp_path, link_kind):
    path = tmp_path / "config.json"
    path.write_text(LLMConfiguration(provider="openai", model="gpt-5.4-mini").model_dump_json())
    link = tmp_path / "link.json"
    if link_kind == "symlink":
        link.symlink_to(path)
    else:
        link.hardlink_to(path)
    with pytest.raises(ValueError):
        load_configuration(str(link))
