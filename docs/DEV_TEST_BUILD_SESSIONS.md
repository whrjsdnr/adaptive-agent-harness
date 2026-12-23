# Personal DEV_TEST build sessions

## Authority and budgets

`BuildSessionAuthority` is an explicit DEV_TEST service over existing
`IntegrationApproval`, `SessionAudit` and `SQLiteHarnessStateStore`.
It does not change the existing `DockerDevTestAuthority`, Managed approvals,
runtime isolation, physical hardware authority or old ledgers.

One operator-approved `SESSION_OPEN` binds a structured scope: project, objective,
command family, private output root, immutable base and payload, Balanced
Watchdog, expiry and cumulative budget. Merely constructing a proposal or a
REQUESTED approval grants nothing. Old individual BUILD approvals cannot open a
session. The default constructor mode is PRODUCTION and rejects activation.

Initial proposal limits are five builds, 600s per build, 3600s per session,
one pending build at a time and no external network, API requests, package
installation, containers or physical-hardware control. Each attempt retains the
existing 900s operation cap, clipped to remaining session time; reservation
requires enough time for the 600s build and bounded cancellation/cleanup.
Time is bounded by persisted monotonic start, boot ID, wall-clock elapsed and
approval/scope expiry. A reboot, monotonic reset or unknown pending attempt
blocks execution. The Ledger is never reset on reopen.

Every reservation also persists an absolute monotonic operation deadline. The
Runner port receives that deadline and must apply it to build, collection and
bounded cleanup. A completion arriving after either the operation deadline or
session lifetime is preserved but cannot be accepted, even if its Receipt says
success. Remaining time is not reset by a retry or by a relative timeout.

The session scope does not pin a global implementation hash. A normal code fix
is recorded under a fresh implementation fingerprint on the next attempt. Each
attempt still receives a source/request-bound BUILD approval derived from the
approved session. This reuses `IntegrationApproval.require`, rather than bypassing
it. A changed objective, authority, base/payload identity or increased resource
ceiling needs a new session scope and explicit permission.

## Immutable inputs and editable recipes

The session binds the payload inventory excluding `Dockerfile.runtime`. Every
attempt rechecks the payload bytes, links and modes with the existing runtime
inventory verifier. A recipe correction may use only the fixed local base
digest and restricted COPY/metadata instructions. RUN, ADD, additional FROM,
remote COPY stages, source path escape and arbitrary commands are rejected.
The resulting recipe and complete context hashes are recorded per attempt.

An existing local tag may accompany the same pinned base digest. This changes
the lookup name, not the trusted base. `pinned_local_base_reference` only selects
from inspected existing tags; it never creates tags, pulls, builds or changes
the existing image. It is not a replacement for full base qualification.

## Retry lifecycle and evidence

`run_build_session` calls an injected preflight, preparation and existing Runner
port. Reservation is persisted before execution. The executor must return a
typed completion and a Receipt in the exact attempt output directory. Settlement
checks the Receipt hash and records completion in the SQLite checkpoint and
hash chain. Original failure receipts are kept, and are rehashed before a retry.

Only explicit CMake, build-script, local-path, test, local-base-resolution and
BuildKit-session error codes are repairable. Cleanup, termination, safety,
ownership, integrity and evidence preservation must all be verified first.
Resource violations, unknown errors, external work, incomplete cleanup and
tampering stop the session. A repeated normalized error fingerprint stops after
its second occurrence, including a nonconsecutive repeat. The executor must
derive that fingerprint from the stable primary error, excluding unique run IDs;
it must not invent a fresh fingerprint to evade repeated-error detection.

Unexpected executor exceptions leave a durable unsettled reservation. Resume
cannot auto-rerun that attempt. Settlement may record evidence after expiry but
cannot grant further execution. Every attempt has a new UUID, output and exact
approval. No source edits, warm retries or process restart refund consumed runs.

The shared SQLite store still enforces private directories, one writer, path
identity and hash-chain checks. The sole schema integration is an additional
`DEV_BUILD_SESSION_V1` decoder; existing payloads and Managed policies retain
their behavior.

## BuildKit investigation and remaining transport boundary

The failed request supplied an Engine BuildKit-v2 tar body and owned build ID,
but no BuildKit session provider. The terminal response reported `no active
sessions` while resolving the pinned base. The transfer thread completed; the
Watchdog had no fault and did not cancel the build. This does not establish
premature session closure: a session was never implemented by this transport.

The inspected image has an existing UUID tag and digest reference, but no
`:latest` tag. Reference BuildKit resolver code maps a tagless name to `:latest`
for local-store lookup and checks the supplied digest. A local lookup mismatch
therefore explains how inspect-by-digest can succeed while builder lookup fails.
The exact resolver version and mode linked into the running daemon are not
proven, so this remains a supported hypothesis, not a confirmed complete cause.
[BuildKit resolver source](https://github.com/moby/buildkit/blob/v0.26.2/util/resolver/pool.go)

The reference session manager emits the observed error when its session group
has no usable IDs. Official Buildx uses BuildKit session attachables; manually
adding an arbitrary session ID does not supply their protocol or lifecycle.
[Session source](https://github.com/moby/buildkit/blob/v0.26.2/session/group.go),
[Buildx source](https://github.com/docker/buildx/blob/v0.30.1/build/build.go)

The request's `networkmode=none` is insufficient evidence of registry denial:
Docker describes that option as networking for RUN instructions. The local-only
admission gate requires an active session-capable backend, verified local-base
resolution and enforced registry denial before any budget reservation. The
current raw transport cannot pass it. Current local checks find no Buildx
command and no `buildctl` in PATH. No client is installed automatically.
[Docker CLI source](https://github.com/docker/cli/blob/v29.1.3/cli/command/image/build.go)

Next implementation work must integrate a validated session-capable client,
maintain the session through terminal response, and establish local-only source
resolution before Live. Evaluate the existing-tag-plus-digest fix with that
backend. Do not send the known failing raw request repeatedly or weaken base
hash, registry, Watchdog, cancellation or image-qualification checks.

## Verification status

Unit fixtures use private real SQLite databases and injected model-free
executors. They cover scoped approval, finite budgets, resume, code/recipe
correction, repeated failure, all safety gates, expiry, clock change, concurrent
writers, Receipt tampering and preflight refusal. The Mock E2E repairs one error,
then completes with two separate preserved receipts. These are not image builds.

The new proposal is under `artifacts/phase13-dev-session-reform-20261022/`.
No session grant, Docker build, image generation, download, SITL, Gazebo, DDS or
hardware control is performed while implementing this policy.

`DEV_TEST_SESSION_POLICY_VERIFIED`, `MANAGED_POLICY_UNCHANGED` and
`BUILD_RETRY_WORKFLOW_READY` describe offline contracts and fixtures. Actual
BuildKit transport readiness and `RUNTIME_OCI_IMAGE_VERIFIED` remain BLOCKED.
Phase 6A remains **BLOCKED / INCONCLUSIVE**.

## BuildKit session integration

The bounded local Buildx client and OCI source-provider path is described in
[Phase 13 session integration](PHASE13_BUILDKIT_SESSION_INTEGRATION.md).
It requires a new scoped client pin and session activation; the older REQUESTED
proposal is not execution authority. Ordinary code corrections retain the same
approved scope; base/payload/permissions/budget changes do not.
