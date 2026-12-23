# Phase 9F-D — Personal CLI installation readiness

This stage performs static local Wheel inspection only. Installation, Docker,
package imports from the candidate Wheels, and external requests are not performed.
Phase 6A remains BLOCKED / INCONCLUSIVE.

`examples.prepare_personal_installation.review_wheels` reuses the existing archive,
RECORD, credential and dependency validators. Seven pinned Wheels form a satisfiable
Linux x86_64 CPython 3.12 closure with no extras: adaptive-agent-harness 0.1.0.dev0,
packaging 26.3, pydantic 2.13.5, pydantic-core 2.46.5, annotated-types 0.8.0,
typing-extensions 4.16.0 and typing-inspection 0.4.4. No download is needed for this
candidate set. Email/timezone extras and development/build dependencies are excluded.
This is a new hash-pinned candidate closure, not reproduction of uv.lock:
pydantic/core there are 2.14.1/2.50.1. The original lock is unchanged.

The candidate runtime is the existing pinned Python 3.12.14 and uv binary. The
product was built on 3.12.15; its py3-none-any tag and Requires-Python admit 3.12.14,
but this is static compatibility, not an installed import result. pydantic-core
requires a compatible CPython ABI and glibc; actual loading remains untested.

## Blocking conditions

- Existing content policy rejects pydantic/networks.py. No credential exception is
  granted and no matching value is logged. Existing uncertainty is retained.
- The installation contract requires separate User Namespace by default. Existing
  shared-namespace product build authority cannot be transferred to installation.
- The current installation driver intentionally never imports installed packages.
  Exact approved `aah --help`, `aah chat --help`, `aah doctor --help`, metadata/import
  checks require an installation-specific bounded extension, not arbitrary commands.
- Full runtime, shared-library, output path and sandbox preflight plus a new exact
  installation approval remain necessary. Existing historical approval is not authority.

The new review fixes proposed uv offline/no-index/no-build/no-deps/require-hashes
commands, input hashes, CPU 1, RAM 512MiB, PID 16, 180 seconds and 64MiB output tmpfs.
It is BLOCKED_NOT_EXECUTABLE; no installation approval scope is issued. Runtime
inputs would be read-only; only the private output is writable, with no home or
Docker socket mount. A venv is not a sandbox. Installed CLI help must not create or
migrate SQLite or initialize a Manager. No environment is published; failure cleanup
is confined to an owned candidate after confirmed termination.

Evidence: `artifacts/phase9f-d-installation-20261019/` contains dependency review,
requirements.lock, separate blocked installation review, tests and completion report.

Offline checks use `.venv/bin/python -m pytest` (module invocation includes the
repository namespace needed by existing examples-based tests), Ruff and diff checks.
No INSTALLED_CLI_VERIFIED claim is made.
