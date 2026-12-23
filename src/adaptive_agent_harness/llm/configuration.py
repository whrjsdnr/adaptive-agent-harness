"""Shared local selection. Never reads credentials or enables network access implicitly."""

import os
from pathlib import Path

from adaptive_agent_harness.contracts.llm import LLMConfiguration
from adaptive_agent_harness.harness._utils import read_regular


def load_configuration(configuration: str | None = None) -> LLMConfiguration:
    """Explicit complete configuration > environment selection > safe defaults."""
    if configuration is not None:
        path = Path(configuration).absolute()
        raw, _ = read_regular(path.parent, path.name, 65536, reject_hardlinks=True)
        return LLMConfiguration.model_validate_json(raw)
    provider = os.environ.get("AAH_LLM_PROVIDER", "openrouter")
    default_model = {
        "openrouter": "openrouter/free",
        "openai": "gpt-5.4-mini",
    }.get(provider, "unconfigured")
    return LLMConfiguration(
        provider=provider,
        model=os.environ.get("AAH_LLM_MODEL", default_model),
    )
