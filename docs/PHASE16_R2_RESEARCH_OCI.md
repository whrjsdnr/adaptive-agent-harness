# Phase 16-R2 — Research CLI in a sealed OCI environment

Reuse the original Research Agent and its official `research run QUESTION
--search-provider mock` path. This executes the native CLI and LangGraph search
pipeline. Empty mock search results do not demonstrate actual retrieval or LLM
inference. No Gazebo/PX4/DDS/ROS processes are needed. Phase 6A remains
BLOCKED / INCONCLUSIVE.

## Preparation and environment boundary

`scripts/prepare_phase16_research_oci.py --output artifacts/NEW_DIRECTORY` is an
exclusive, offline preparation operation. It rechecks the R1 evidence index,
original source hashes, uv.lock, installed METADATA and RECORD. It reads the
locked Linux production closure without importing Agent modules or processing
`.pth` files. All copied files have independent inodes. Source and original
environment remain untouched; old artifacts and failed preparations are retained.

The existing PortingManager, Harness Generator and ContainerHarnessBuilder
produce and verify the new Harness. The dependency bundle is a separate verified
Runtime image context, using the existing runtime-context inventory. This avoids
weakening protected Harness SourcePath rules for certifi's public `cacert.pem`.
Editable `.pth`, external console script paths, unhashed bytecode and bundled
`.agents` documentation are excluded with explicit reasons. The native Research
console script is separately copied byte-for-byte and SHA-bound. RECORD checks
prove local consistency, not signed wheel provenance.

The additional image recipe contains COPY instructions only over the immutable
accepted base. No pip/APT installer, compiler, download or RUN instruction is
introduced. BuildKit must use a verified local OCI base layout and the existing
deny-by-default source policy; registry access is forbidden. The original image
and all existing tags/resources are preserved.

`python3 -I -S /opt/harness/research-entrypoint.py --probe` first checks Python
3.12/amd64, every copied dependency and source hash, installed versions and CLI /
LangGraph imports. Namespace ABI/import success is required before Agent dispatch.
Host metadata is never promoted to `image.dependencies_preinstalled=True`.
The normal BaselineRunner gates remain unchanged. A derived image's readiness
can only be asserted from its own approved qualification evidence.

The normal entrypoint adds only the sealed dependencies and copied source to
Python's import path. It invokes the unchanged native console script with runpy,
observes native CLI/service/search/finalize and LangGraph calls with a profiler,
and validates output with the original ResearchSearchResult model. It does not
replace graph nodes, providers or output. A fresh empty `/work` tmpfs is required;
original `.env`, workspace and host venv are never mounted. The profile observer
adds overhead: these measurements are functional observations, not a benchmark.

## Personal DEV_TEST authority

ResearchSessionRequest is always REQUESTED and has no execution authority.
The proposed review includes one COPY-only build, one import probe and up to five
Agent attempts, with one concurrent operation and a 2,700-second active session.
Review expiry is at most 24 hours; activation cannot extend it or any grant's
expiry. Agent containers use CPU2, affinity0,1, RAM3GiB, swap0, PID128, Network
none, read-only rootfs, UID/GID65532 and private 64MiB `/work`. Per-container
timeout is 150 seconds, cleanup budget 30 seconds, COPY-build budget 300 seconds.
BuildKit host observation is separate from Agent container cgroup enforcement;
do not claim a build daemon cgroup limit from the container settings.

Activation requires four normal IntegrationApprovals (SESSION_OPEN, BUILD_IMAGE,
EXECUTE_AGENT, TERMINATE_AGENT), each APPROVED, unexpired, bound to the exact
review SHA and content subject. The ResearchDevelopmentAuthority reuses the
existing append-only development Ledger's chain, pending, restart and completion
mechanics. It overrides simulation reservation semantics; it never fabricates a
PX4 scope or reuses Phase 15's completed authority. Build → import qualification
→ Agent order and matching new image identity are enforced. Every reservation,
including a failed attempt, consumes the relevant budget. Pending work blocks
concurrent/restarted dispatch. Qualification, Audit, integrity, ownership,
resource and cleanup failures halt the session. No such live authority is
created by offline preparation.

The authority delegates to trusted runtime adapters; a caller's `verified` flag
is not physical image or execution evidence. Before dispatch the controller must
verify the full context inventory and current implementation/commands/policy,
perform Balanced host admission and preserve owned-resource boundaries. Before
settling it must validate physical receipts, actual namespace limits, Audit and
cleanup. Preparing this contract does not itself execute a Docker controller.

## Evidence and verdicts

Export `/work/research-result.json`, `aah-execution.json` and the original Agent's
`workspace/strategies.sqlite3` before removing the owned container. Store the AAH
result, input/output hashes, Receipt and physical Audit; restore both stores in
separate processes. A preparation Audit and its independent restoration are
labelled STATIC_PREPARATION_ONLY, never Agent result recovery.

The wrapper records same-process monotonic elapsed time, CPU time after imports
and process-lifetime RSS. Container CPU/memory/swap and final cgroup peaks require
separate runtime observations. Missing values remain null/UNKNOWN. No queue loss,
minimum CPU/RAM, ARM64 device, sensors, real retrieval or inference is inferred.
Core remains UNKNOWN until supported by the actual runtime evidence; the
synthetic DEV_TEST target is not an edge hardware certification.

Offline sealing, tests and review preparation cannot award
REAL_AGENT_OCI_RUNTIME_VERIFIED or REAL_AGENT_STANDALONE_E2E_VERIFIED.

## 2026-10-27 independent recovery contract

The old session `dd9333bf-6b12-4b37-b779-efe11ffdbd35` stays HALTED with its
BUILD reservation 1/1. Its 157 physical Audit rows, 155 Writer acknowledgements,
pending record, Receipts, Ledger, run markers and quarantined archive are immutable.
The archive is inspected read-only with throttling and per-file cache advice.
No historical status or reuse marker is rewritten, even if new inspection succeeds.
A damaged archive is excluded from new execution inputs.

`ResearchRecoverySessionRequest` (`R2_RECOVERY_V1`) proposes a separate UUID,
output directory and authority.sqlite, at most 3 OCI preparation/build attempts,
2 import probes, 5 Agent attempts and 3,600 active seconds. Old literal budgets
remain unchanged. Container limits stay CPU2/affinity0,1/RAM3GiB/swap0/PID128,
network none, 150 seconds and 30-second cleanup. A preparation stage is capped at
900 seconds and actual COPY build at 300 seconds; the cumulative session deadline
always takes precedence. The counters are ceilings, not a promise that every
maximum attempt fits the remaining time.
The recovery observer has a 3,600-second lifetime with the same Balanced PSI,
available-memory, swap, disk, OOM, sampling and Audit stall thresholds. The
original Managed/DEV_TEST policy defaults are unchanged. Stage deadlines apply
independently within the session deadline.

Activation requires a new exact review SHA and four unexpired approvals. The
halted parent's bytes and chain plus independent offline recovery evidence are
verified before activation. Budget renewal in prose does not supply the hash of
a review generated after code/policy changes. No old Ledger is initialized again.
Each reserved BUILD ordinal selects its own approved directory, image tag,
client configuration, archive and metadata paths; retries never overwrite an
earlier failed attempt or reuse its unverified export.

Only ordinary import/CLI/schema/local-export failures with explicit integrity,
Audit-completion and cleanup evidence can permit another reserved attempt.
Each retry needs a new analysis rationale; current Build/Probe qualifications
must agree on the same image and stale Probe evidence cannot cover a newer image.
Safety, Audit, ownership, resource and cleanup failures still halt immediately.
Critical authority, Audit, Managed, Docker, resource and packaging code is pinned
for an activated recovery session. Research CLI wrapper/schema helper corrections
may use newly bound implementation/material/command/regression fingerprints;
Agent source and lock hashes remain fixed. The trusted controller must verify
the actual artifacts and command/resource scope, not treat hashes alone as proof.

Export I/O controls are opt-in: 2MiB/s, incremental sync every 16MiB and advisory
release of that file's already-synced pages. No global cache drop, sysctl, daemon
permission change, install or external access is used. Host/shared I/O pressure
and daemon memory are not attributed or declared solved by these settings.

Audit batching may coalesce accepted records for at most one second. After a
COMMIT returns, physical durability/count/event IDs are recorded before a deadline
exception is raised. Receipts separate `committed`, `acknowledged_within_budget`
and `committed_over_deadline`. The error stays latched. Opt-in termination drain
can persist already accepted queued records without replaying an uncertain
transaction; `delivery_complete` can become true while `drained`/execution
verification remain false. Failed/uncertain records are retained as explicit
unresolved evidence. If kernel fsync outlives the cleanup deadline, the writer is
not declared stopped or successful. Triggering and last host samples are also
carried directly in the observation Receipt, independent of SQLite delivery.

Offline deadline-injection tests and real SQLite fixtures demonstrate accounting
and drain semantics only. The historical 7.40-second COMMIT is measured; its
fsync/I/O/reclaim cause and the lost triggering PSI value remain UNKNOWN.
Fresh OCI export and Research Live validation require the new exact approval.

## Audit stall diagnostics and offline recovery candidate

The recovery Live session `e6376866-220a-4217-b319-d997c4f3b843` also remains
HALTED. Its physical/Writer count is 390/390: 387 timely rows, three late durable
rows, no pending rows and three rejected submissions. The first error is
AUDIT_WRITER_STALLED; cancellation/descendant cleanup succeeded. Do not interpret
an empty queue as successful Audit delivery or reuse unused HALTED budgets.

The measured historical 7.395s and 6.741s spans are COMMIT wall time, with BEGIN
lock acquisition in microseconds. The older 8.495s observation lacks comparable
SQLite substage/syscall spans. None establishes a kernel fsync, block-device,
ext4-journal or scheduler root cause. Memory PSI was zero in the latest attempt.
Rate limiting alone did not prevent that failure.

`PersistentAttemptAudit` is an opt-in sink for the existing QueuedBuildAudit;
Managed/default sinks are unchanged. It refuses an existing database or WAL/SHM
sidecar and opens one connection on the existing Writer thread. It uses WAL,
synchronous=FULL, busy_timeout=100ms and wal_autocheckpoint=0. The transaction and
health deadlines remain five seconds. The same hash-chain schema, atomic batch
limit of eight, duplicate keys, bounded Queue and failure latch remain enforced.
Its 64MiB WAL stop threshold is checked before each batch and after COMMIT; a
single transaction can cross it. Such durable rows are counted as committed
post-failure, not falsely classified as deadline overruns. Later accepted rows
that cannot be written remain explicit failed records, never replayed silently.

Pass both `batch_sink=sink` and `finish_storage=sink.finish_storage` to the Queue
or BuildObservation. Queue finalization runs checkpoint/TRUNCATE and connection
close on the same Writer thread after draining accepted records. A busy reader,
checkpoint deadline, close delay, writer death or receipt failure blocks success.
The finalizer is independently subject to health/drain timeouts; kernel fsync
still cannot be interrupted by SQLite's progress handler. A timed-out finalizer
is not reported as stopped. WAL sidecars must be retained when finalization is
incomplete, and all runtime resources must still be terminated independently.

Diagnostics capture monotonic connect/BEGIN/INSERT/COMMIT/checkpoint/close spans,
redacted SQL trace operation names, thread CPU time, scheduling statistics,
context switches and proc I/O/host I/O PSI snapshots. COMMIT wall time remains
distinct from syscall fsync time. Export's opt-in `diagnostics=True` records
bounded write/flush/incremental-fsync/final-fsync/cache-return/rate-wait summaries;
an exception carries these timings without converting a partial archive to success.

`python -m scripts.diagnose_audit_io --output artifacts/NEW_PRIVATE_DIRECTORY`
is a bounded **offline** comparison: no Docker socket, image export, Agent, network
or session authority. It feeds synthetic bytes to the actual archive writer and
uses real filesystem writes/fsync/cache advice and fresh SQLite DBs. Six trials
compare DELETE/per-batch connection and WAL/persistent connection at no export,
2MiB/s and 8MiB/s. Each emits 200 records; four 20MiB synthetic archives total
80MiB. Use an owned `strace -f -ttt -T -y` child for exact sync syscall attribution.
Queue timings retain latest32 plus worst-all, so the reported latest32 P95 is
not a whole-run P95. The diagnostic tool separately retains at most 200 batch
storage spans to compute whole-fixture COMMIT mean/P95 without changing Queue
memory bounds; it pins its source and runtime implementation hashes before running.
Trials are sequential, unrandomized and traced: they do not
prove a universally faster rate or a Live performance improvement.

Recovery choice: raising timeouts alone hides the safety signal; a dedicated
process improves cancellation isolation but adds IPC/durable acknowledgement
complexity and cannot eliminate filesystem stalls. Retaining the existing Writer
with opt-in persistent WAL/FULL, batching and separately verified checkpoint is
the smallest candidate with reduced observed sync calls. It remains an offline
candidate. Historical files, old policies and both HALTED Ledgers are untouched;
no new session/review is created by this diagnosis. Fresh approved Live evidence
is required before claiming OCI_EXPORT or Research E2E recovery in practice.

For Audit Recovery Live preparation, use the existing recovery preparer with
`--persistent-audit`. It binds the WAL/FULL sink, five-second deadlines,
mandatory finalizer, export I/O diagnostics and a pinned local strace binary
into execution-commands.json and the exact review subject. This is a REQUESTED
session only. Proposed 3/2/5 attempts and 60 minutes do not activate or enlarge
any previous authority; four new exact-SHA approvals remain required.

The shared `persistent_audit_observation` factory wires the existing observer to
the sink and its finalizer together. It requires the unchanged Research recovery
Balanced policy and opens no database on construction. The Queue additionally
keeps bounded scalar COMMIT and BEGIN spans (at most 16,384 per stage) for exact
whole-run nearest-rank P50/P95/Max, including late/failed transactions with a
measured span. This avoids using the latest32 payload ring as a whole-run
distribution; unmeasured stages remain null rather than zero.

## Personal DEV_TEST durability barrier (2026-10-27 recovery)

The latest HALTED session preserved 1,095 rows/Writer acknowledgements, seven
late rows and zero pending rows. Its owned syscall trace attributes 6.640949s
to WAL fsync inside a 6.642710s COMMIT. This establishes the immediate blocking
operation, not the underlying virtual disk, Defender or competing workload cause.
Audit DB, WAL/SHM and export artifacts resolve to WSL ext4 on `/dev/sdd`, not
`/mnt/c`. Docker reports `/var/lib/docker`; its daemon mount namespace and the
physical storage relationship remain unproven. Merely using another directory
on the same filesystem would not demonstrate I/O isolation.

`--durability-barrier` prepares an explicit new PERSONAL_DEV_TEST_DURABILITY_V1
policy and exact review. It grants no execution authority. Managed/default
five-second deadlines, FULL durability, Balanced pressure/sampling protection,
ownership and Cleanup boundaries remain unchanged. This policy is a proposed
bounded operational recovery window, not proof that filesystem stalls disappeared.

Critical SESSION_OPEN, AUTHORITY_CHANGE, POLICY_CHANGE, BUILD_IMAGE,
EXECUTE_AGENT and TERMINATE_AGENT events require a durable acknowledgement
within five seconds, including Queue wait. The Authority requires the actual
Queue gate, binds event identifiers to its immutable reservation subject and
records acknowledgements in its Ledger before issuing grants. A failed gate
issues no grant and halts the session. TERMINATE_AGENT is a pre-launch cleanup
intent: it authorizes independent emergency cleanup without waiting for a stuck
Writer. It is not evidence that cleanup completed; terminal observation and
the result Receipt still have to prove that outcome.

Only resource samples, progress, throughput and diagnostic events are Operational;
unknown kinds default to Critical. The existing Queue remains bounded at 32,
batches at eight, records at 64KiB and accepted events at 16,384. Operational
COMMITs over the five-second soft deadline retain their late classification.
Only an exact, confirmed, atomic COMMIT within a proposed 15-second recovery
window may recover without latching failure. Uncertain writes, post-COMMIT
integrity failures, rejected events, saturation or Writer death block success.
Uncommitted accepted payloads remain in the failure snapshot. New submissions
stop after a fatal error; there is no automatic transaction replay.

The same Writer retains WAL/FULL and persistent connection, batches Operational
records and runs the mandatory checkpoint/close after Drain. The proposed
finalizer bound is 30 seconds. Before accepting final success,
`ResearchDevelopmentAuthority.complete_with_durability` requires stopped Writer,
matching accepted/physical counts, Queue zero, no rejected/failed/uncertain records,
complete Critical coverage, a verified Audit hash chain, successful checkpoint,
and independent-process read-only Receipt/Ledger restoration. Barrier failure
appends HALT while preserving existing RESULT/COMPLETE history. Direct completion
is rejected for this mode. A closed budget alone is not verified execution.

Choice B (bounded Operational batches) plus D (mandatory bounded finalizer) is
the smallest change using the existing Writer. A (WAL/FULL alone) already showed
late syncs; C (separate physical I/O) is not established on this host. Finalization
cannot postpone all Operational writes until export ends, since that would exceed
the bounded Queue. No journal mode or fsync durability is weakened.

`python -m scripts.verify_audit_durability_fixture --output artifacts/NEW_DIRECTORY`
uses fresh offline SQLite files and a synthetic, non-resumable Ledger. It issues
no grants and runs no Docker/Agent. Owned-child strace delay injection can verify
seven-second Operational WAL fsync recovery and Critical gate refusal; injected
latency is explicitly synthetic and not evidence of physical disk recovery.

The file-based Research entrypoint flushes completed native output and retains
its container for ten seconds so the controller can export completed artifacts
from tmpfs. Probe has no retention. Original Agent CLI/LangGraph and source stay
unchanged, and inline executable payloads remain forbidden. A new approved
Bundle/package must include this helper; no prior Live success is inherited.

## OCI staging memory recovery and existing local base (2026-10-27)

Session `0916aaf9-7c4f-44e0-b9a5-5e41499b6a36` is HALTED. Its Base export
completed (1,067,623,424 bytes); the following staging child was terminated when
host memory full PSI reached 12.12%, above the unchanged 10% limit. OOM was zero,
Audit stored/Writer counts were 1,089/1,089 and maximum COMMIT was 2.452s. Existing
files, Receipts and Ledger remain immutable; unused budgets cannot be resumed.

The actual `stage_oci_archive` code copies compressed Blobs and hashes their bytes,
then `verify_oci_layout` reads and hashes them again. It does **not** decompress
OCI Layers. The old default tar reader can recognize an archive wrapper; this is
distinct from Layer decompression. Historical observations do not identify whether
copying, cache pressure, subsequent hashing or other host work caused the PSI
spike. Existing descriptor sizes match, but this is not completed hash verification.

Read-only inspection reports Docker driver, containerd image store/namespace moby
and worker network host. Local image presence alone is not proof that an image
resolver cannot contact a Registry. The existing deny-all Source Policy allows
only context, Dockerfile and pinned OCI-layout inputs; it denies `docker-image://`
sources as well. Direct Docker-store reuse therefore remains unverified under the
current fail-closed policy. Do not replace it with an ALLOW image-source rule,
`--pull=false` alone, daemon changes or an unapproved capability experiment.

The fallback reuses an **existing** local OCI layout with a historical verification
Receipt and the exact Base Manifest/Config/diff-ID chain. Preparation binds small
metadata, complete fileset, sizes, modes, owner, inode and timestamps; this is not
fresh Layer verification. New-session `verify_local_base_binding` must compare
that binding, hash every compressed Blob with `OCIIOControl`, and compare the
binding again before Buildx. Only that fresh check permits qualification. Old
approval state is never reused. No new Base export, directory copy, symlink,
archive inflation or Layer decompression is required. The already-quarantined
latest layout is not selected; use a historically verified candidate and fresh
checks. Source Policy continues to block all Registry/image sources.

`OCIIOControl` caps a read/copy chunk at 1MiB and the proposed cumulative rate at
2MiB/s, polls the caller's existing Balanced observer during waits, and records
bounded per-phase counters and before/latest/max observations. Metrics include
process RSS/HWM/Swap and CPU time, visible cgroup current/peak, anon/file and io.stat,
and the existing host sampler's PSI/Swap/disk counters. Cgroup peak is cumulative
and may include other processes; unavailable counters are null. Sampled RSS maxima
are not a continuously measured stage lifetime peak. No cgroup/cache resets occur.
Per-file cache advice is advisory; success does not imply cache pages were evicted.
Every deadline/observer error remains fatal to that operation, with first-error
preservation. Metrics sampling failure cannot turn a failed phase into success.

The optional controlled fallback copy accepts raw tar only, caps member count,
streams bytes, fsyncs each output and advises only its own file ranges. It retains
read-back verification. Existing APIs without the opt-in control retain their
integrity checks. A large compressed wrapper is rejected rather than inflated.
The selected reuse path omits this copy altogether. BuildKit may still perform
necessary snapshot/decompression work; actual Buildx resource effects are UNKNOWN.

Prepare with `--durability-barrier --reuse-local-base ABSOLUTE_LAYOUT
--reuse-base-receipt ABSOLUTE_VERIFICATION_JSON`. Exact commands bind the source
layout and immutable metadata file; its historical Receipt SHA is also part of
the new review. The existing Audit Critical5/Operational15/Finalizer30 policy
and Balanced full-PSI10% limit remain unchanged. Fresh image qualification still
uses the separately budgeted export to verify new COPY layers; removing Base
preparation does not remove all future image I/O. New exact-SHA four grants are
required. Offline synthetic measurements prove only the implemented I/O and
failure boundaries, not Live recovery, direct Docker-store reuse or Agent E2E.
