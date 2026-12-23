# Personal Laya watchdog exit boundary

This correction is offline only. Phase6A remains BLOCKED / INCONCLUSIVE. The consumed
Autonomous Choice approval, SQLite Audit, execution marker, Receipt and model/runtime bytes
are immutable. A new exact TOOL review and explicit user approval are required for Live.

## Evidence and limits

The previous Receipt SHA-256 is
`7aa5cf31b9641698529d08d9738e67f74497c76116c5402903480e0a84c1b567`.
Its diagnostics show Ready, INFERENCE END, RESULT_VALIDATION END and RESULT_RETURN END,
then cleanup. Actual Worker exit0, Receipt70/BLOCKED, executor1, MEMORY_FIELDS_MISSING /
OBSERVATION_FAILED. The parent rejected output, so the distribution and ReasoningSupport
were not preserved. These are not LIVE_SCORING_VERIFIED results. Original diagnostics.jsonl
was temporary staging and is gone; persisted diagnostics.json and Receipt events remain.

The precise historical ordering of mm teardown, missing /proc fields, pidfd readiness,
waitpid exit and final observation was not recorded: UNKNOWN. A reproducible code defect
is the single immediate pidfd check on absent memory fields. Linux task mm teardown can
precede zombie state and readable pidfd. Existing R10 logic allowed only an already visible
exit; it did not handle the gap before that exit proof becomes available.

## Narrow confirmation policy: PERSONAL_EXIT_CONFIRMATION_V1

Only missing VmRSS/VmSwap on the owned root PID may enter pending exit confirmation.
Wait for the owned Popen child for at most one existing50ms sampling interval, clipped to
the remaining monotonic Host deadline. This is not a request/model retry or a deadline
extension. Confirm exit with pidfd/identity evidence, reject changed starttime, and require
a previous valid root memory sample. A still-running child, unreadable /proc, descendant
sampling error, denied access or unproven identity remains blocked. A later exit0 cannot
erase an earlier observation failure, memory breach or timeout. Ordinary proven exit and
/proc disappearance are accepted with the same identity/sample requirements.

The additive optional `LocalMemoryObservation.lifecycle_status` distinguishes
RUNNING_OBSERVED, EXITED_CLEANLY, EXITED_WITH_ERROR, EXITED_AFTER_TIMEOUT,
OBSERVATION_FAILED_WHILE_RUNNING, PID_IDENTITY_CHANGED and MEMORY_LIMIT_EXCEEDED.
`exit_race_confirmed` records the bounded confirmation path. Existing monitoring_status,
error codes and old JSON remain compatible; absent new fields are omitted on serialization.
EXITED_CLEANLY is process evidence only, not a successful model Receipt.

The Personal backend reads output only after exit0, valid diagnostics, prior root sampling,
verified monitoring, no termination reason and confirmed descendant cleanup. Existing
Pydantic output, size, model/input/candidate/choice/model-file-binding checks still run in
PersonalLayaChoiceExecutor before SUCCESS. Artifact/Receipt/SQLite persistence failures
cannot grant a new attempt; RESERVED request/approval IDs and exclusive output remain.

## Unchanged boundaries

PERSONAL_LOCAL is ordinary user CPU execution, not a security sandbox. RSS+Swap3GiB remains
observational protection sampled every50ms, with4GiB startup MemAvailable, init60s,
infer10s, Host90s and total165s. No kernel memory enforcement is claimed. Existing
PERSONAL_ENFORCED/cgroup and Managed/external Agent paths are unchanged. Core FIT/PASS,
Evaluator, advisory-only scores and separate TOOL/CONNECT/PACKAGE approvals remain.
No raw model output, credentials or sensitive paths are added to diagnostics.

## Verification and next Live

Run model-free Mock tests for missing fields before pidfd readiness, proven /proc exit,
live access errors, changed PID, absent prior sample, sticky memory/failure history,
Timeout/SIGKILL, descendants, tampered output and failed checkpoint with blocked duplicate.
The repository unit guard continues to forbid actual subprocess/network execution; tests
do not disable that guard or load Torch/Laya models.

Full unit, Ruff lint/format and diff results are recorded under
`artifacts/phase10c-watchdog-exit-race-20261020/`.
A separate review binds the corrected implementation, this policy, model5/environment/
lock, three-candidate input, finite unchanged budgets, fresh request ID, approval ID,
expiry, output and marker. It contains only a REQUESTED template, not an execution grant.
Actual post-fix model/Choice/ReasoningSupport verification remains pending fresh approval.
