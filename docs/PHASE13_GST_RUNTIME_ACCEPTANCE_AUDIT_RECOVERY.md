# Phase 13 — existing GStreamer Runtime acceptance and Audit recovery

This work inspects existing image
`sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b`.
It does not rebuild an image, install APT packages, compile plugins, download inputs,
or execute Gazebo/PX4/DDS. All new evidence is under
`artifacts/phase13-gst-runtime-acceptance-audit-recovery-20261022/`.
Prior approvals, Receipts, Audits and halted Ledgers remain unchanged.

## Historical failure and new measurements

The prior native COPY-only build completed. During image export, the independent
observer measured an Audit write taking 8.495 seconds and latched AUDIT_WRITER_STALLED.
Its five-second limit remained enforced. The old implementation's finally block
then raised a 0.25-second wait TimeoutExpired, obscuring that primary error in the
exception field. The original observer evidence and secondary cleanup failure are
both preserved. The original stage-level SQLite/fsync contribution is UNKNOWN:
that execution did not record connection/BEGIN/INSERT/COMMIT/syscall breakdowns.

New isolated measurements use time.monotonic for connection, schema, BEGIN IMMEDIATE,
lock-acquired return, head lookup, INSERT, COMMIT, close, Receipt writing and fsync.
BEGIN duration includes SQLite work and lock waiting; it is not a pure lock latency.
SQLite internal fsync cannot be separated from COMMIT using Python callbacks alone.
An installed strace, attached only to a new timing fixture child, separately records
fsync/fdatasync syscall durations. Its 21 sync calls totalled 0.053548 seconds, with a
maximum 0.004015 seconds; measured batch commits took about 0.011–0.013 seconds.
These new measurements do not explain the historical 8.495-second event.

## Audit and termination changes

The existing appender now supports atomic batches of at most eight events with the
same chain format. It retains a 100ms SQLite busy timeout, progress/deadline checks,
and a five-second transaction limit. A COMMIT which returns after that limit is
reported as over budget even when its bytes became durable. Progress handlers cannot
interrupt a blocked kernel fsync; the independent observer detects such stalls and
quarantines the operation. No hard kernel I/O cancellation guarantee is asserted.

The bounded Queue assigns event IDs and rejects duplicates; SQLite deduplication
and read-only chain verification also reject repeated IDs. Queue event IDs are capped
at 16,384 per writer. Complete batches, rejected counts and successful Drain remain
mandatory before acceptance. Transaction details retain the latest 32 batches plus
the slowest batch so Receipts stay bounded; event transport timestamps remain in
the durable Audit. Failure and stall states are latched and never cleared by a late
successful COMMIT. Both the DEV_TEST image executor and simulation resource observer
reuse this path. Managed defaults and resource protection thresholds are unchanged.

Owned process observation and termination never call the Audit sink. They preserve
the primary error, record termination/kill errors separately, and use the available
cleanup budget rather than two fixed 0.25-second waits. They signal only the owned
unreaped child; unknown descendants prevent verified cleanup. Receipt persistence
flushes and fsyncs its file and preserves its primary exception even if reporting
the failure to Audit or a secondary evidence file also fails.

## Existing-image verification

The first new native export hit HOST_MEMORY_PRESSURE and was stopped. Its Audit
drained and owned child cleanup passed, while the whole attempt remains BLOCKED.
A fresh rate-limited local Unix-socket GET exported the complete 1,067,623,424-byte
archive at at most 8MiB/s. Its SHA-256 is
`da2fcb63e465000931e200165ab283ae7f49d2757f1fb73a569f52702b5c61fe`.
EOF, fsync, child exit and no descendants were confirmed. The following fast archive
walk again hit the same PSI protection; that whole attempt also remains BLOCKED.

The completed archive is then an input to a separate read-only acceptance with fresh
output and Audit. No further Docker export is needed. The existing OCI verifier now
supports an optional read-rate budget, keeping the same pressure thresholds. It
checks Manifest/Config/blob hashes, base diffID prefix, decoded diffIDs and every
COPY payload file hash, mode, owner and symlink. Strict metadata checks also require
all payload directories, exact directory modes, mode0777 links and no duplicate
payload files. Base layer members are inherited content-addressed provenance, not
mistaken for unexpected COPY files. The recipe itself is not image payload.

The 6,109 original context records remain fixed and the camera plugin is the sole
addition. COPY destination roots are builder-created mode0755; nested source directory
modes are preserved. Payload owners are 0:0. The Dockerfile's empty /work directory
is mode0755 UID/GID65532, distinct from the later approved Live tmpfs mount. No future
Live mount may be claimed verified from image metadata alone.

## Verification and next boundary

407 relevant offline tests pass, covering normal acceptance, file/link/owner/mode
tampering, SQLite lock contention, over-budget COMMIT, duplicate Audit IDs, writer
failure, Queue overflow, failed Drain, exit timeout, Receipt failures and duplicate
dispatch. Final machine-readable acceptance and remaining limitations are recorded
in this task's final report. Read-only current Docker state cannot repair historical
cleanup evidence.

A successful image acceptance permits preparing a new image-bound Live review; it
does not grant SESSION_OPEN, EXECUTE_AGENT or TERMINATE_AGENT. Any such requests must
be fresh and REQUESTED only until explicit approval. Actual Discovery, four-topic
reception and SITL E2E remain unverified in this work. Phase 6A remains
**BLOCKED / INCONCLUSIVE**, and unknown final CPU/lifetime RAM keeps strict HOLD.
