# Phase 9F-D-R5 — Personal CLI installation executor

The source entrypoint `examples/execute_personal_cli_install.py` uses
`execute_personal_install` with fixed plan/approval paths and an operator-supplied
approval SHA-256. It never infers consent from a plan. REQUESTED, expired, changed
or unacknowledged reviews fail before submission. The whole plan binds the executor
implementation, Wheel set, Python/uv, argv, target and findings. R4 plans are invalid
after this implementation change and are preserved.

After full read-only revalidation, an exclusive retained marker reserves one attempt.
The parent is opened with O_DIRECTORY/O_NOFOLLOW, the target is created by mkdirat,
and parent/target identities are checked before each command. Existing environments
are not overwritten. Receipt is exclusively created in the approved parent. Failed
owned venvs remain quarantined by FAILED Receipt; no automatic retry/deletion occurs.
Pre-authority failure raises a safe error without writing into an unapproved path.

The fixed process adapter starts a new process group, bounds captured output and wall
time, kills its owned group on timeout/overflow, waits for termination and records
codes/output hashes rather than raw uv errors. The ordinary personal process is not
an OS sandbox: no CPU/RAM/PID cgroup guarantee or network isolation is claimed. uv is
forced offline/no-index/no-build/no-deps/require-hashes with no config/downloads and
copy link mode. Minimal environment is explicit; no user environment is inherited.
Same-UID hostile changes cannot be fully excluded by venv or inode checks.

After installation, original Wheel payloads, rewritten installed RECORD, pyvenv.cfg,
script shebang, startup-file bounds, import metadata/path and three help-only CLI
checks are validated. Expected uv `_virtualenv.pth` is installer-generated; it is
not a managed Credential or .pth exception. CLI-time output-tree mutation fails the
run. Source Wheels and Runtime/tool/lock inputs are rehashed after checks. Existing
SQLite/Audit databases are not opened; a separate local JSON receipt/audit is written.
Successful ordinary installation retains its venv, not an Agent execution approval.

Mock process injection copies inert synthetic Wheel bytes only and never launches
uv, candidate Python, CLI, Docker or Agent code. Receipts enforce SIMULATED versus
USER_PROCESS and cannot mark a simulated installation verified. Tests cover normal
flow, one-attempt behavior, input/approval/path tampering, partial installation,
import/help failure, timeout, output overflow, entrypoint and state mutation.

New review: `artifacts/phase9f-d-r5-executor-20261019/final/execution-approval-request.json`.
It embeds the exact proposed approval bytes/hash, but does **not** create approval.json.
Only after explicit approval of the review SHA may those bytes be materialized once
and the exact listed entrypoint run. Do not refresh expiry without a new review.
The current product Wheel is the unchanged frozen 135-file build, not a rebuild of
the latest executor. No actual installation was performed during development.
PERSONAL_INSTALL_VERIFIED and MANAGED_INSTALL_VERIFIED are not claimed.
Phase 6A remains BLOCKED / INCONCLUSIVE.
