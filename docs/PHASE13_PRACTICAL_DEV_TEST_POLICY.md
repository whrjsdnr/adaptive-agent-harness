# Personal DEV_TEST BuildKit resource policy

This policy is an explicit opt-in for synthetic personal COPY-only image builds.
It is not a global default, a Managed Runtime policy or a grant of execution.
`BuildKitWatchdogPolicy` keeps its strict constants. The separate
`DevTestBuildKitWatchdogPolicy` requires `execution_mode=DEV_TEST`; a strict
policy parser rejects the DEV_TEST document. The prepared runner selects this
contract explicitly, and a fresh exact approval binds its implementation,
policy, command, input, output and unique run ID.

| Protection | Existing strict default | Personal DEV_TEST proposal |
|---|---|---|
| MemAvailable | Below 4GiB: immediate stop | Below 2GiB: 3s sampled duration; below 1GiB: immediate stop |
| Sample interval / maximum gap | 250ms / 1s | 500ms / 3s |
| Memory PSI some/full avg10 | 10% / 5% | 20% / 10% |
| CPU PSI some avg10 | 80% | 80% |
| Swap increase from first sample | 256MiB | 512MiB |
| Disk free, each protected root | 8GiB | 8GiB |
| Build / whole operation | 300s / 900s | 600s / 900s |
| Cancel / cleanup | 5s / 5s | 5s / 5s |
| Transient observation errors | None | One eligible read error, with confirmed recovery |

The proposal is offline verified. Its adequacy during a successful real build
remains UNKNOWN until a separately approved Live run. A six-sample read-only
host snapshot is not a load test and does not establish per-build usage.

## Safety and duration semantics

The low-memory clock starts at the first valid sample below 2GiB and resets only
at a valid sample at or above 2GiB. A later low sample at least 3 monotonic
seconds after that start blocks. A read error does not reset the low-memory
clock. Duration is sampled evidence, not proof of uninterrupted memory state
between samples. The 3s heartbeat limit still independently blocks delayed or
stalled sampling. Preflight requires at least 2GiB before dispatch.

Critical memory, Memory/CPU PSI, disk shortage, Swap growth, PID/starttime or
filesystem identity change, counter reset, and a new host `oom_kill` increment
remain immediate blockers at observation. DEV_TEST requires the `/proc/vmstat`
OOM counter; missing evidence blocks. A host OOM increment conservatively stops
the build even when attribution to this build is UNKNOWN. An existing counter
value is a baseline, not a new OOM. CPU busy percentage alone is not OOM evidence.

Only `EAGAIN`, `EINTR`, `EIO` and `ETIMEDOUT` from sampling can use the single
transient-error allowance for the whole run. Access denial, malformed values,
identity violations, Audit failures and gaps receive no allowance. Each tolerated
error is durably queued as `TRANSIENT_OBSERVATION_ERROR`. It is not a memory
sample, does not advance the valid heartbeat, and must be followed by a valid
sample. Stopping before recovery blocks acceptance. A second eligible error
blocks. Schema, approval, ownership, source and image integrity checks have no
retry or tolerance added by this policy.

## Reused execution and cancellation

The independent sampler, bounded Queue (32), separate SQLite writer, memory-only
controller polling and result collector remain. Writer stall (5s), overflow,
record limit (64KiB), missing durable records or failure to drain block success.
Cancellation still targets only the unique owned Engine build ID. Success needs
the Engine terminal response, local transfer termination, observer/writer stop,
durable Audit chain/count and final Receipt hash verification. API acknowledgement
alone is insufficient. BuildKit daemon CPU/RAM/PID hard limits are NOT ENFORCED;
host sampling is observation and cancellation, not kernel isolation.

The new workspace is `artifacts/phase13-practical-dev-policy-20261022/`.
The prepared review grants nothing and remains `BLOCKED_NOT_EXECUTABLE` before
fresh user approval. The old consumed approval, marker, Receipt and Audit are
preserved. The Runtime Bundle, COPY context and base image are reused. No Docker
build, image generation, package installation, download or simulator execution
is performed while preparing this policy.

## Verification

Fixtures cover the prior 284KiB shortfall below 4GiB, transient recovery,
sustained low memory, critical memory, PSI, Swap, OOM evidence, identity change,
bounded error recovery, delayed observation, writer failure and owned-build
cancellation. Existing strict tests continue to exercise the strict policy.
Mock time values represent deterministic policy tests, not observed host pressure.
Real `/proc` sampling is read-only; no memory exhaustion or OOM is induced.

Phase 6A remains **BLOCKED / INCONCLUSIVE**. Managed Runtime, Core and user maps
are unchanged. Runtime image verification and SITL readiness remain separate Live
evidence requirements.
