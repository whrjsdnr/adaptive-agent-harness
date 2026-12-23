#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$PROJECT_ROOT"

if [[ ! -f .env ]]; then
    echo "ERROR: .env not found"
    exit 1
fi

set -a
source .env
set +a

if [[ -z "${OPENAI_API_KEY:-}" ]]; then
    echo "ERROR: OPENAI_API_KEY missing"
    exit 1
fi

exec .venv/bin/python -m adaptive_agent_harness "$@"
