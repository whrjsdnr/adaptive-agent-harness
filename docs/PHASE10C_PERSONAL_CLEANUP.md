# Personal Laya automatic cleanup and reaping

Offline implementation and explicit model-free Linux fixtures only. No Laya
loading/inference or Live TOOL approval is issued. Phase 6A remains
BLOCKED / INCONCLUSIVE. Historical approvals, receipts, audits and markers are
preserved byte-for-byte.

## Confirmed change

The previous Personal runner always invoked kill before wait, even after an
owned exit 0, and the Watchdog cleanup loop also sent signals. The existing
`cleanup_personal_process` now owns termination, explicit Popen.wait reaping and
residual verification. No new manager class, supervisor or generic execution
layer is added. Watchdog cleanup is passive verification; its legacy kill API
forwards to the runner's identity-safe signal helper.

Watching a zombie leader with live TIDs never initiates termination. The runner
continues normal observation within its existing deadline. Cleanup starts only
after run completion, timeout, threshold breach, observation error or an explicit
termination call. On normal completion it calls wait without signaling the
completed root. An already-exited child is explicitly waited/reaped as well.

## Bounded procedure

All cleanup uses the existing absolute five-second deadline, never a fresh
per-action extension. For live known members, send SIGTERM to descendants before
the root. Allow at most one second of grace, polling owned exit and reaping with
wait. If needed, SIGKILL remaining descendants, allow at most 100ms within the
same deadline for the root to reap its children, then SIGKILL remaining members.
Explicitly wait the direct child and require residual descendants to disappear.
Every signal uses a pidfd with same-UID PID/starttime verification before sending;
a PID identity mismatch blocks cleanup and is never forgiven by later exit 0.
There is no unverified killpg, sudo, subreaper or host signal-policy change.

A zombie descendant still visible in proc is not considered fully cleaned.
Only its parent (or an adopting OS reaper) can reap it; AAH cannot wait arbitrary
grandchildren. Cooperative roots get the chance to reap killed children before
root escalation. Uncooperative/unobserved descendants, unreaped zombies or an
expired deadline remain BLOCKED with reservation held; the code does not invent
reaping evidence. Same-UID process isolation remains outside this observational
Personal runtime's guarantees.

Cleanup evidence records bounded status, TERM/KILL counts, wait-called and
owned-child-reaped flags, remaining descendants, elapsed time and a safe failure
code. Successful and failed cleanup are terminal: duplicate calls return the
recorded result without sending more signals or retrying wait. Cleanup failure
cannot become success through a duplicate call. A first wait failure stays
failed; identity-safe best-effort termination within the remaining deadline does
not count as a successful retry or authorize a result.

## Results and compatibility

Actual Personal reports must provide completed cleanup, a reaped child and zero
remaining descendants before result acceptance. Exit 0 never clears prior live
observation failure, threshold/timeout or result/hash errors. Valid failed-run
Choice summaries remain private QUARANTINED evidence with output=None and no
ReasoningSupport projection. Personal cleanup failure now produces Receipt
status BLOCKED, retaining CLEANUP_UNKNOWN as worker_status where applicable and
holding the reservation. Managed/Enforced cleanup and old enum values stay
unchanged; optional cleanup evidence is omitted from old JSON, preserving audit
compatibility. The existing Personal compatibility fixtures were updated for
this explicit BLOCKED outcome and realistic live-until-signaled Popen behavior.
No old tests were removed or skipped.

## Verification

`tests/fixtures/personal_cleanup_probe.py` creates real tiny Linux subprocesses
and threads, bounded by a 256MiB address-space/CPU fixture limit. Eleven cases
cover normal Zombie reaping, a Zombie leader with a live TID, TERM completion,
TERM ignored then KILL, root-reaped descendants, timeout and low fixture-only
RSS breach cleanup, already-exited and duplicate cleanup, wait failure and
preserved output. The wait failure is explicitly injected into a real owned
Popen object after its process exits; it is not claimed as a kernel wait failure.
PID reuse, unsafe identity changes, deadline/residual failures and duplicate
failed cleanup use deterministic unit mocks. The prior nine Linux monitoring
fixtures are rerun separately. The offline unit suite still forbids actual
subprocess/network execution; explicit kernel scripts are invoked separately.

Production policies are unchanged: PERSONAL_LOCAL, CPU-only single Worker,
MemAvailable >=4GiB, RSS+Swap observational threshold 3GiB at 50ms,
initialization60s, inference10s, Host90s, Cleanup5s, overall165s, no retries.
PERSONAL_ENFORCED/Managed policies remain unchanged. A fresh REQUESTED-only
review binds current implementation, cleanup policy, model/environment, Core
FIT/PASS A/B/C input, private output paths and one-shot limits. Only a new exact
user TOOL approval permits Live execution; no historical approval is reusable.
