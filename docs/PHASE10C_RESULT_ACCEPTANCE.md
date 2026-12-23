# Personal Laya result acceptance: evidence-bound Linux exit transition

This work changes offline Personal observation and tests only. No Laya model is
loaded, no old quarantine is reaccepted, and no execution approval is issued.
Phase 6A remains BLOCKED / INCONCLUSIVE. All previous evidence is immutable.

## Confirmed cause and historical uncertainty

The latest Live reached Ready and completed Choice, child validation and result
return, then recorded missing VmRSS/VmSwap with Threads1. Its Worker ultimately
exited0 and cleanup/reaping succeeded. Historical state R came from an earlier
stat read, with no task flags captured; its exact kernel transition remains
UNKNOWN. The confirmed implementation defect is conflating an unmeasurable live
user task with a terminal kernel task that has already released its mm.

Linux6.18 do_exit marks PF_EXITING before exit_mm, and sets EXIT_ZOMBIE/notifies
exit later. Thus a task may report R while missing memory and not yet have a
ready pidfd/waitpid result. This is supported by upstream source and reproduced
on this WSL2 kernel using a model-free process with bounded mmap teardown:

- [PF_EXITING definition](https://github.com/torvalds/linux/blob/v6.18/include/linux/sched.h)
- [do_exit / exit_mm / exit_notify](https://github.com/torvalds/linux/blob/v6.18/kernel/exit.c)

The source reference is upstream6.18, not a claim to have verified the exact
WSL kernel binary. The current kernel release is pinned in the new Live review;
its actual behavior is checked by the explicit Linux fixture. Internal task
flags are not presented as a universal stable cross-kernel API.

## Structure comparison

| Structure | Evidence and states | Failure boundaries | Decision |
| --- | --- | --- | --- |
| A: existing Runner plus task exit evidence | One new EXIT_TRANSITION_PENDING event; per-task state/starttime/flags and pidfd/Popen bracket | Live missing memory, access denial, identity change, unknown/new TID and deadline still block | Selected: no Worker protocol change, ACK pipe or execution layer |
| B: result/shutdown ACK handoff | Result hash + nonce, bounded ACK channel, wait/ACK/reject/shutdown stages | Missing, forged, duplicate ACK, crash and changed result are rejected in an actual model-free fixture | Test-only prototype; more states/FDs and does not itself remove kernel exit timing |

The comparison uses real subprocesses, not model loading. A-normal, A-transition,
A-crash and A-tamper cover normal acceptance and rejection. B-normal and
B-no-ack/forged/duplicate/crash/tamper cover a bounded test-only protocol. No ACK
API is shipped in the product. The fixture uses private synthetic files, a
256MiB address-space limit and3s CPU limit; mmap stress is below the production
memory budget and never loads an ML model. Its tight kernel-window observation
is fixture-only; production polling stays50ms.

## Selected rule and timing

Missing leader memory first seeks positive group-exit evidence. Otherwise inspect
same-UID TIDs with stable PID/TGID/starttime. A verified live TID's shared mm is
counted once. A missing-mm TID is terminal only with Z/X or PF_EXITING evidence.
Before waiting on a wholly terminal group, enumerate again and verify the saved
identity and terminal condition for every remaining TID. An unknown/new/live TID
or access/identity error blocks. The bounded evidence covers at most64 fallback
TIDs; larger/unknown fallback sets fail closed rather than truncating proof.

EXIT_TRANSITION_PENDING is neither an exit code nor an accepted result. The same
Host deadline continues without a grace extension, and other descendants remain
observed. Prior valid memory samples are retained; an absent terminal mm is not
fabricated into a new valid root sample or a zero lifetime peak. Owned Popen exit0,
explicit wait and confirmed tree cleanup are still mandatory before acceptance.
A pending group that hangs still times out and follows existing cleanup policy.

Observation bundles are bounded ordered read windows, never atomic snapshots.
They label window start/end, leader/status/after states, per-TID before/after
flags, pidfd before/after, owned poll state, result-production/child-validation
state, parent-validation false and pre-window termination signals. Child
validation evidence does not mean parent validation or grant approval. Only
anomaly/terminal windows collect the extra evidence; normal sampling remains
small. The first failure window is preserved rather than overwritten when a
backend catches the same error again after exit.

## Code reduction and acceptance invariants

The legacy state/starttime reader delegates to one stat parser. Broad immediate
exit0 forgiveness for LIVE_MEMORY_FIELDS_MISSING is removed: a live missing-mm
error without terminal proof stays failed even if the next poll returns0.
Disappearing owned proc paths may still be resolved by positive owned exit proof.
No additional Cleanup exceptions, supervisor, ACK state machine or generic shell
execution path is added. Existing cleanup TERM/grace/KILL/wait behavior is reused.

Acceptance requires exact fresh TOOL scope, stable identity, owned exit0, a valid
memory history, no prior live observation failure, no threshold/timeout violation,
valid result/model/input/candidate hashes, diagnostics and complete cleanup.
Only SUCCESS/RESULT_ACCEPTED may enter ReasoningSupport. All unsafe results remain
QUARANTINED with output=None and cannot be upgraded or reused after a policy fix.

New optional observation fields are omitted when absent. Legacy Receipt/Audit
JSON and stored audit hashes remain compatible, including the latest failed Live.
Managed Runtime, existing Core/Compatibility/Evaluator, approval actions and
resource policy are unchanged:3GiB sampled RSS+Swap,50ms, initial60s, inference10s,
Host90s, Cleanup5s, overall165s, MemAvailable>=4GiB, CPU-only single Worker.
Sampled protection is not kernel enforcement or same-UID hostile-process isolation.

The new review is REQUESTED-only with new implementation/policy/input/output and
kernel-release bindings. An exact new user TOOL approval is required before one
new load/Choice. Consumed grants, markers and historical quarantines are preserved.
