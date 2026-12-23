# Phase 13: local BuildKit session integration

This change reuses the Personal DEV_TEST session authority, Balanced host observer,
queued Audit writer and existing PX4 image qualification. Managed execution, Core,
user maps and historical approvals/receipts remain unchanged.

## Diagnosis and selected transport

The previous Engine `/v1.52/build?version=2` upload did not provide a BuildKit session.
The preserved failure says `failed to resolve source metadata ... no active sessions`.
This proves failed source resolution; it does not prove that Watchdog closed a
previously established session. The old request never established a gRPC session.
The tag-less local reference also differs from the base's existing explicit tag.
Changing only that spelling does not supply the missing session provider.

The selected client is official Buildx v0.30.1, using the existing Engine's local
`docker` driver. No new daemon, docker-container builder, Go installation or manual
HTTP/2 implementation is introduced. Buildx owns the long-lived BuildKit session,
context upload and content provider. The executable is project-local and pinned by
SHA-256, size, ELF architecture, ownership and mode. It is currently absent.
Buildctl could also provide sessions, but is absent and is not implemented alongside
Buildx. The daemon is Ubuntu Docker 29.1.3; its exact embedded BuildKit commit and
this client/daemon combination remain unverified until authorized qualification.

Primary implementation references:

- [BuildKit session lifecycle](https://github.com/moby/buildkit/blob/v0.26.2/session/session.go)
- [Buildx OCI content stores and solve options](https://github.com/docker/buildx/blob/v0.30.1/build/opt.go)
- [Buildx source-policy loading](https://github.com/docker/buildx/blob/v0.30.1/build/build.go)
- [BuildKit source-policy actions and matching](https://github.com/moby/buildkit/blob/v0.26.2/sourcepolicy/engine.go)
- [Buildx owned history inspection](https://github.com/docker/buildx/blob/v0.30.1/commands/history/inspect.go)

These are pinned source references, not proof that the local daemon embeds that
particular BuildKit revision.

## Resolver and network boundary

An already preserved OCI base archive is reused without a new `docker save`, pull,
image import, install or build. `local_oci.py` copies only OCI metadata and blobs to
a fresh owned layout, verifies the pinned manifest/config/layer digests and rejects
links, path escape, duplicate names, changed files and exceeded bounds.

The exact tagged+digest `FROM` is overridden with a named `oci-layout://` context.
A deny-first BuildKit source policy allows only the two local build sources and
that immutable OCI digest. Registry, HTTP and Git sources have no allowed fallback.
`--network=none` alone is insufficient to prevent base resolution; both the OCI
content provider and source policy are necessary. No user Docker credentials,
SSH agent, registry mirror or remote builder are passed. Actual enforcement and
local resolution must still be observed in Live; Mock does not establish either.

## Execution and acceptance

`BuildSessionAuthority.reserve` persists each attempt and issues a per-attempt
BUILD approval under a separately approved SESSION_OPEN scope. The scoped Buildx
pin and OCI layout are immutable. Ordinary implementation and COPY-only recipe
corrections are recorded per attempt without changing the session scope. Other
payload, base, goal, network and resource changes require a new scope.

`RuntimeBuildSessionExecutor` connects the client to `BuildObservation` and
`observe_owned_build`. SQLite writes and Docker/history queries stay outside the
sampling thread. Existing queue overflow/stall/drain failure behavior is retained.
Image inspection, read-only archive export and byte/link/mode/lineage qualification
reuse the previous validators. A durable Receipt hash is settled into the session
SQLite Audit before a retry or successful session completion.

Cancellation signals only the owned client. Successful cleanup requires client
exit/reaping, no residual client process-group members and a matching terminal
Buildx daemon-history record with this run's name and labels. A stopped CLI alone
is not daemon cancellation proof. Missing history, surviving descendants or Audit
failure blocks acceptance/retry. No global prune or daemon-wide cancellation occurs.
Partial images are quarantined and not reused; only identity-qualified successful
images are retained. Unknown cleanup is not reported as success.

The invocation script runs one attempt at a time under the same persisted session.
After a repairable, safely settled error, Codex may correct code and invoke it again
without another session approval. Attempt budget is five including failures, one
concurrent pending attempt, build timeout 600 seconds, operation 900 seconds and
session 3600 seconds. Repeated normalized errors, resource/integrity/ownership,
Audit or cleanup failures halt the session. A crash leaves a pending reservation
that blocks automatic resume. No Ledger reset is provided.

## Current evidence boundary

The review under `artifacts/phase13-buildkit-session-integration-20261022/` proposes
one official client acquisition plus activation of a new bounded session. No client
binary is downloaded or executed, no session is activated and no Docker build is
performed by this work. The current request forbids external downloads and requires
valid session approval before Live, so both missing conditions are explicit blockers.
No old exact single-run approval or REQUESTED proposal is reused.

Host observations are whole-host values, not per-build CPU/RAM accounting. Balanced
DEV_TEST thresholds remain unchanged. BuildKit daemon CPU/RAM/PID hard caps are not
enforced; no such claim is made. The installed base still contains development
packages. No purge or package installation is attempted. SITL/Gazebo/DDS readiness
cannot be inferred from an OCI build, much less from these offline tests.

Phase 6A remains BLOCKED / INCONCLUSIVE.

## Approved acquisition and first Live build (2026-10-22)

The earlier client-absent statement describes the sealed offline readiness snapshot.
The user subsequently approved that review. Official Buildx v0.30.1 was acquired
in the project-only tools path, matched the pinned size/hash and the published GNU
binary-mode checksum, and reported commit `9e66234aa13328a5e75b75aa5574e1ca6d6d9c01`.
The actual local default Docker driver reports BuildKit v0.26.2.

One COPY-only build completed and created manifest/image ID
`sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4`.
Owned daemon history confirms the OCI named context, `Network=none`, local image
resolution and completion. No second build was attempted.

The collector failed to obtain its terminal evidence: this client does not support
`inspect --format` or the `history ls` startedAt filter. Additionally, list JSON
uses lower-case keys and qualified refs, while inspection takes the bare ref and
returns upper-case fields. The preflight issue was fixed before build dispatch.
The post-build issue caused the original Receipt to remain BLOCKED and the durable
session Ledger to halt on unconfirmed cleanup. Exit 0 and a subsequently visible
completed daemon record do not rewrite that Receipt or clear the halt.

The corrected collector now validates the pinned CLI's actual schema, namespace,
run labels, start/completion timestamps and ref identity; it retains control stderr
and records client PID/starttime/group/descendant evidence for future attempts.
Read-only lookup of the existing completed build and image-metadata qualification
passed. These diagnostics do not re-enable the session, accept the quarantined
image or establish its internal file/link/mode verification. Internal archive
verification did not run. The image is retained QUARANTINED without a simulator or
container execution grant. The evidence is under
`artifacts/phase13-buildkit-session-integration-20261022/live-20261022T050904Z/`.

## Independent read-only image acceptance, 2026-10-22

The subsequent user-authorized inspection exported the existing image once,
without rebuilding, creating a container or running PX4/Gazebo/DDS. Its new
acceptance record is under `artifacts/phase13-oci-image-acceptance-20261022/`.
The original failed Receipt, Audit, marker and HALTED session remain unchanged.

Image ID and manifest digest both equal
`sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4`
in this Docker Engine image store; the distinct config digest is
`sha256:296935893fd67da53180b3772409f89b51d6ead03eb21e94e1267c81cd9dcffe`.
The archive verifies all 14 layer blobs and uncompressed Diff IDs, including the
eight pinned inherited layers. The 5,895 original payload files, 89 symlinks and
six launcher/agent/probe helper files match their expected hashes, modes,
ownership and link targets. Missing and unexpected copied files are zero.
The source Bundle Manifest hash is
`fa7cdd042788144e79eb027855cdb4b5527a73b16864af0b2c8c47c8d858890a`.

Inspection exposed two verifier defects rather than changed image bytes:
Docker's `.tar.gzip` media type needs decompression just as OCI's `.tar+gzip`
does, and the fixed recipe creates an empty `/work` directory with mode 0755
and owner 65532:65532 after USER. The verifier now recognizes the explicit
supported media types, rejects unsupported encodings, and accepts only that
exact work-directory contract. Compressed-layer tampering and invalid work
ownership, permissions, type and contents remain blocked by regression tests.
COPY destination roots are created as 0755, while their source roots are 0555;
descendant directory modes and regular-file modes are preserved and compared.

`final-acceptance-receipt.json` and its separate SQLite Audit establish
`RUNTIME_OCI_IMAGE_VERIFIED` for static image contents. This new result allows
the image to be referenced as verified evidence; it does not amend the original
execution failure or grant runtime execution. Buildx's corrected history query
confirms the same completed owned build and image attachment. Original Audit
64/64 drain and the 65-event chain are verified; historical original-client
descendant cleanup evidence remains UNKNOWN.

The old session remains HALTED at 1/5, and its one-hour window has elapsed.
There is no HALTED-to-ACTIVE recovery transition. `session-recovery-review.json`
records new-session approval conditions with at most four additional builds,
the predecessor Ledger hash, unchanged Balanced resource policy, no network
and no paid API calls. It is BLOCKED_NOT_EXECUTABLE and issues no approval.
Another image build is unnecessary. SITL/telemetry requires its own integrated
execution review and explicit approval. Phase 6A remains BLOCKED / INCONCLUSIVE.
