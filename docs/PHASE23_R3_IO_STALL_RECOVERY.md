# Phase 23-R3 — I/O wait attribution and failure collection

This extends the existing inert Payload Worker, prestarted Observer, Supervisor,
and Collector. It introduces no simulator, Agent runner, thread, runtime import,
post-limit child, network request, or authority to retry.

## Evidence and responsibility

Worker operation events describe actual operation boundaries and completion.
They are not independent resource observations. Observer samples remain subject
to the existing three-second monotonic coverage limit. Supervisor independently
consumes the Observer's existing hash-chain protocol from exclusive private
`supervision/observer-events.jsonl`; the file survives Worker SIGKILL.

Supervisor samples attested owned PIDs: identity, filtered status, wchan, io,
schedstat, syscall, and task IDs. Missing or inaccessible fields remain null with
an error. Current mountinfo, free bytes/inodes, kernel and I/O PSI are labelled
current observations; they cannot establish the cause of an earlier D state.

## State and protection

With independent I/O observation explicitly selected, an OS-observed Worker D
state plus actual continuous Observer coverage may enter `IO_WAIT` during an
otherwise unclassified operation journal gap. Its deadline is anchored to the
last actual operation event and uses the existing 30-second I/O cap. A later
non-D sample with the same event anchor is `OBSERVATION_DELAY`; it cannot renew
that deadline. A D state does not prove a disk or filesystem root cause.

Without both facts, ordinary idle silence still fails after three seconds.
Observer death, stale samples, invalid chains, PID reuse, stopped Workers and
supervisors remain protection failures. Typed checkpoints use `CHECKPOINTING`;
pause, final handoff and session deadlines retain their existing bounds. Safety
termination is recorded as `TERMINATING` and then `HALTED`. No heartbeat or
Worker state claim extends an operation, pause, approval or execution budget.

Host PSI, OOM, available-memory, sampled role RSS, resource-policy limits,
SIGTERM/SIGKILL and audit/cleanup protections remain enforced. Independent
coverage does not establish Payload progress, integrity or Runtime success.

## Post-exit failure Receipt

After owned helpers and Worker exit, Supervisor uses the existing receipt
publisher to store `supervision/failure-collection/receipt.json`. It records the
first error, secondary failures, session/review binding, signal and exit code,
last checkpoint and journal count, audit status, and cleanup. A journal count
does not claim a fresh complete disk rehash. Receipt publication failure has
separate `receipt-write-failure.json` evidence and never changes failure to PASS.

Original SQLite main/WAL/SHM are copied as regular read-only files into a private
snapshot before SQLite opens copies. Committed audit-chain recovery is explicitly
distinct from queue-drain proof. The pending reservation is not settled or reset.
If helpers remain alive, recovery is refused and the failure is retained.

The post-Live offline follow-up records the Supervisor's observation-error
timestamp at the actual callback failure. Receipt selection may prefer a Worker
error only when that owned Worker's HALTED unwind acknowledgement demonstrably
precedes the Supervisor observation on the same monotonic clock. The later
Supervisor error remains separately recorded. Missing, nonfinite, simultaneous,
or wrong-PID evidence does not establish an earlier Worker report. This changes
postmortem attribution only; it grants no observation grace, retry or new budget.
The executed R3 Receipt is preserved as generated. A new implementation/review
requires a new exact approval before another real Payload attempt.

For an older killed Worker with no original `failure.json`, an explicit detached
failure Receipt may be supplied to the existing read-only resume-evidence API and
review preparer (`--source-failure-receipt`). Session, review, plan, environment,
HALTED ledger, original source hashes and ended process identities must match.
An offline forensic Receipt is labelled as such; it never becomes an original Live
Receipt. The old execution tree and incomplete files remain untouched. New
placement still requires a newly approved exact review with a new session/output.

## Verification scope and limits

Synthetic state/timing tests and tiny inert Python-process lifecycle fixtures are
offline evidence. They do not establish a real disk stall root cause, full Vision
Payload construction, Loader success, inference, Gazebo E2E or an optimization.
Supervisor SIGKILL, kernel-wide stalls and a blocked evidence filesystem can
prevent contemporaneous receipt persistence; postmortem reconstruction must be
reported separately. No protection threshold is relaxed to conceal that risk.
