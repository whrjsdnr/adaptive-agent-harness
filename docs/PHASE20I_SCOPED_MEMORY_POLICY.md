# Scoped memory pressure countermeasure for inert DEV_TEST payloads

The R2 real run stopped at full host memory PSI15.77%, before writing a payload
file. Known AAH-role RSS peaked at423,186,432bytes; available RAM stayed above
5,063,004,160bytes. Host OOM and shared-cgroup memory events did not increase.
Over2.006179seconds memory full PSI total increased1,295,626microseconds while
I/O full total increased25microseconds and shared-cgroup usage decreased36,499,456bytes.
These are host stalls, not evidence of AAH heap exhaustion or exclusive cgroup attribution.

The default and Managed policies remain unchanged. `LEGACY10` retains its10% cap.
A new opt-in `INERT_DEV_TEST_C20` is restricted to the inert Wheel payload protocol,
network none, no downloads/installations/runtime execution, one attempt/30minutes,
CPU2/AS3GiB/NPROC128 and the existing storage, ownership, OOM, Audit and cleanup limits.

Its full-memory thresholds are5% advisory,10% file-boundary pause,20% emergency
HALT, or HALT after15continuous seconds above10%. The other base guard checks
(some PSI, available RAM, Swap, OOM, CPU and disk) are not suppressed. The
worker, independent observer and supervisor use the same scoped pressure guard.
Known-role RSS remains bounded separately by the supervisor. Startup still needs
10continuous healthy seconds inside a bounded60-second readiness wait. Pauses
need a durable Checkpoint and Audit commit;3continuous healthy seconds plus a
RESUMED commit are required before writing another file. Pauses never extend time.

Activation requires a separate fifth `MEMORY_POLICY_TOOL` grant. Its exact subject
binds the policy, original base-policy SHA, environment, plan, session, output,
UID/GID, resources and budgets. The worker verifies this grant independently;
the observer bootstrap revalidates the canonical authorization file. An old
four-grant approval, changed environment/output/session, or bare numeric20 cannot
enable the profile. This does not permit ARM64/runtime/loader/import/inference.

The actual R2 pressure exception was interrupted again by SIGTERM while saving
the failure Receipt. Its existing ledger contains OPEN/RESERVE/HALT with no RESULT;
this pending reservation is preserved, not repaired retrospectively. Future failed
workers mark failure finalization before durable evidence writes. Additional
signals are recorded without interrupting this already-failed unwind. Supervisor
cleanup timeout and SIGKILL fallback remain active; no successful work resumes.

Synthetic tests cover all four roles, the fifth grant, transient/sustained/emergency
pressure, unchanged legacy behavior, OOM/RAM/time/scope failures, and SIGTERM at
failure Receipt fsync followed by rejected RESULT/HALT settlement. Test success
is not a new real-agent payload or performance verification. Actual use requires
a new exact scoped-policy approval; no policy is enabled merely by preparing it.

## Cooperative I/O follow-up

The approved C20 attempt published and verified 3,870 files (353,723,132 bytes),
then halted at host some PSI22.03%/full21.75%; OOM did not increase. One actual
pause/resume was caused by I/O PSI, not demonstrated memory recovery. During the
last large member the worker observed full16.39% while still RUNNING, exposing
the gap between file-boundary pauses. The original evidence and pending file stay
immutable; its single-attempt authority is exhausted.

A separate opt-in `cooperative_io` contract adds a safe point after every1MiB
member chunk and around the unchanged content scan. At a warning, the private
0600 pending file is flushed/fsynced, completed-file Checkpoint and Audit are
committed, then the worker waits without publishing the pending member. Stream
and hash state remain in the same process; a failed session rebuilds unpublished
members from the original Wheel. No hash state or unverified partial member is
trusted on a later resume.

The contract bounds member streaming to8,388,608bytes/second by cooperative waits.
It also samples host memory PSI total deltas, pausing at5% recent full stalls or
avg10 warning and requiring recent full stalls<=2% for recovery. This is early
backpressure, not a change to emergency/sustained limits or causal attribution.
Missing, reset or invalid counters fail closed. Every wait retains deadline,
independent watchdog, parent identity and other hard checks. Performance gains
are unverified until measured. Default/Managed/legacy behavior and the content
scanner remain unchanged. The new implementation and policy fields require a
fresh exact review and fifth grant before any real materialization.
