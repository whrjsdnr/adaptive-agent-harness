"""Conservative text filtering; not a proof that arbitrary personal data is absent."""

import os
import re

from adaptive_agent_harness.contracts.harness import reject_credentials

KEY_VARIABLES = ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY")


def redact(value: str, *, include_paths: bool = True) -> str:
    for name in KEY_VARIABLES:
        key = os.environ.get(name)
        if key:
            value = value.replace(key, "[REDACTED]")
    value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", value)
    value = re.sub(
        r"(?is)-----BEGIN .*?PRIVATE KEY-----.*?-----END .*?PRIVATE KEY-----", "[REDACTED]", value
    )
    value = re.sub(r"(?i)\b(?:sk-[\w-]{8,}|AIza[\w-]{15,}|gsk_[\w-]{8,})", "[REDACTED]", value)
    value = re.sub(r"(?i)([?&](?:key|api_key|access_token)=)[^&#\s]+", r"\1[REDACTED]", value)
    value = re.sub(
        r"(?i)\b(?:password|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*[^\s,;]+",
        "[REDACTED]",
        value,
    )
    if include_paths:
        value = re.sub(r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b", "[EMAIL]", value)
        value = re.sub(r'(?:/home/|/Users/)[^\s"\']+', "[LOCAL_PATH]", value)
    try:
        reject_credentials(value)
    except ValueError:
        return "[CONTENT_WITHHELD]"
    return value
