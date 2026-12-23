# Phase 13 BuildKit resource watchdog

The previous COPY-only review lacked in-flight host pressure protection. Its
approved preflight was BLOCKED before dispatch. The original review, runner,
Receipt, Ledger and runtime inputs remain unchanged. This implementation needs
new exact user consent: the previous SHA does not authorize changed code.

## Policy and observation

`BuildKitWatchdogPolicy` binds these proposed values into the next review:

| Condition | Value |
| --- | --- |
| RUNNING observation interval | 250 ms |
| Minimum MemAvailable before and during build | 4 GiB |
| Memory PSI some / full avg10 maximum | 10% / 5% |
| CPU PSI some avg10 maximum | 80% |
| Minimum free disk, project and Docker storage | 8 GiB each |
| Swap increase from preflight maximum | 256 MiB |
| Allowed observation errors | 0 |
| Maximum sample gap | 1 second |
| Build / cancellation / cleanup | 300 / 5 / 5 seconds |
| Existing overall operation ceiling | 900 seconds |

The 4 GiB floor retains the earlier preflight condition rather than relaxing
it during a build. The disk floor is twice the existing 4 GiB archive ceiling;
the COPY context is about 204 MiB. PSI and Swap values are conservative review
proposals, not measurements proving that every workload is safe. They are not
automatically adjusted to current load.

The sampler reads Linux meminfo, memory/CPU PSI, aggregate CPU counters,
per-device diskstats, and statvfs for both explicit storage roots. It records
the observer PID/starttime and owned HTTP thread state. Busy CPU alone never
causes an abort or an OOM claim. Disk I/O counters and memory/CPU observations
are host-wide, not individual BuildKit usage. Per-device counters must not be
summed across whole devices and their partitions as independent traffic.

The runner binds filesystem identities and checks Docker's hostname, kernel,
storage root and cgroup-v2 identity against the observed WSL host. A different
resource domain blocks execution. These are local operational identity checks,
not remote attestation. No cgroup, daemon setting or system privilege changes
are made. BuildKit daemon CPU/RAM/PID hard caps remain **not enforced**.

## Owned cancellation and termination

One fresh UUID identifies the POST /build request via `buildid`. Only that ID
is sent to POST /build/cancel. The daemon and unrelated processes/builds are
never signalled. COPY-only assembly has no RUN container child. The local build
client is an HTTP thread in the runner; image-save is a separately owned
subprocess, terminated and waited for on its own failure boundary.

The [Docker API](https://docs.docker.com/reference/api/engine/version/v1.52/)
and [Moby cancellation client](https://github.com/moby/moby/blob/v28.5.1/client/build_cancel.go)
describe connection cancellation and the build-ID cancel request. In the
[reviewed Moby implementation](https://github.com/moby/moby/blob/v28.5.1/builder/builder-next/builder.go),
cancel requests cancellation without waiting for job completion. That source
explains the design; it is not a runtime proof for the installed Engine 29.1.3.

A successful cancel response alone is insufficient. Cleanup requires that the
owned build response completes with a terminal Engine success/error record and
that the local thread exits. Cancellation is a bounded five-second request;
the already-blocked decision remains latched during this window. If necessary,
the runner closes only its own socket and waits within the cleanup deadline.
A socket close or local thread exit alone does not establish daemon termination.
Unconfirmed cancellation remains BLOCKED with cleanup unverified. Resource
inspection shares the remaining cancellation/cleanup budget instead of silently
extending it. Cancellation failure never replaces the original pressure error.

After the build, image export and archive verification also check host pressure.
The existing archive verifier has an optional observation callback and checks
its deadline while hashing blobs; callers without a callback retain their API.
All copied files, links, permissions, blob hashes, diff IDs and lineage still
need to pass the existing image qualifier. Source export validation is repeated
before dispatch; no APT, compilation, type generation or downloads are added.

## Evidence, ownership and approval

The new isolated area is
`artifacts/phase13-buildkit-watchdog-20261022/`. Its prepared runner requires an
unexpired exact review SHA, implementation/input/policy hashes, original bundle,
fresh output, unique tag and exclusive marker before any build. One reservation
and its actual dispatch count are recorded separately. A stopped or failed run
is not retried with its old marker.

Partial tags are inspected read-only. Only a new image with this run's label,
different from the protected base, can be described as owned. Failed or
unqualified images remain QUARANTINED and cannot feed SITL. The review explicitly
retains qualified images and quarantined partial evidence; it does not prune
shared caches or delete foreign images. Retention is not successful cleanup of
an unknown job. Final resource-inspection failures keep the operation BLOCKED.

SQLite Audit records observations, outcome and the first error. Receipt storage
failure records a distinct Audit event/fallback when storage permits. Existing
Receipts are never overwritten. Managed Runtime, AAH Core, maps and the Runtime
Bundle are unchanged; the installed base still retains development packages.

Offline tests cover pressure, observation and logging faults, timeouts,
cancellation failure, transport loss, duplicate reservation and receipt failure.
Existing image tests reject incomplete or altered image metadata and contents.
An explicitly selected Unix-socket fixture tests real local HTTP success and
cancellation without Docker or external network access. Real host samples are
separate from those simulated Engine responses. Actual Docker cancellation and
RUNTIME_OCI_IMAGE_VERIFIED remain unverified until a new approved Live run.

Phase 6A remains BLOCKED / INCONCLUSIVE.
