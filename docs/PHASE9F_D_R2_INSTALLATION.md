# Phase 9F-D-R2 — Personal installation final integration

The existing SecureOfflineInstallationExecutor now accepts optional
`cli_validation=True`. Default false is omitted from legacy JSON. The option is
part of the approval-bound plan. Enabling it requires exactly the seven reviewed
product/dependency digests, CPU 1, RAM 512MiB, PID 16, 180 seconds, and the existing
separate User Namespace requirement. No shared-namespace install exception exists.
External Agent/build/runtime defaults are unchanged.

The host stages an immutable stdlib CLI helper, includes its hash in both executor
identity and guest input verification, and dispatches through the existing sandbox.
After RECORD/layout, .pth quarantine, venv and sys.path validation, the guest runs
fixed metadata/import plus `aah --help`, `aah chat --help`, `aah doctor --help` checks.
It checks shebang, exit code, timeout, bounded output, entrypoint, version, import
location and complete output inventory stability. No caller command or code can be
injected. Only validated metadata and output hashes/sizes are recorded. CLI failure
cannot yield installation success. Existing executor handles confirmed-stop cleanup,
OOM, receipts and original-integrity verification. No environment is published.

This path requires new exact execution approval. The optional flag alone is not
permission. Runtime and Wheel preflight, credential approvals, source/output path
checks and namespace checks still precede sandbox submission. A venv is not a
sandbox. Guest stdout is bounded by tmpfs/file limits and the per-check limit;
metadata is retained only after successful validation. Timeout causes failure and
existing container lifecycle cleanup. SQLite/Audit changes under output are rejected;
existing state/home/SOC directories are not mounted writable.

## Credential review

All 11 pydantic/networks.py findings retain exact Wheel/member/scanner/match hashes.
AST owner names and locations are recorded without raw credential-shaped values.
They occur in documentation, not executable credential expressions. Static analysis
cannot establish authenticity or exclude reflective docstring consumption. No new
basis to change previous UNKNOWN exists; no exception or approval was issued.

## Verification and remaining gates

Offline subprocess injection covers success, import/help failure, timeout, missing
entrypoint, state mutation and real venv link layout. Existing installer tests cover
approval expiry, hashes, resources, OOM and cleanup. This is offline control-flow
evidence, not real CLI installation.

The review in `artifacts/phase9f-d-r2-integration-20261019/` remains
BLOCKED_NOT_EXECUTABLE: credential authorization, distinct namespace evidence,
actual output/sandbox preflight and new approval are absent. Runtime file/library
hashes and seven Wheel hashes were checked read-only. No installation, Docker,
Agent, external API, rebuild, commit or push occurred. Phase 6A stays
BLOCKED / INCONCLUSIVE.
