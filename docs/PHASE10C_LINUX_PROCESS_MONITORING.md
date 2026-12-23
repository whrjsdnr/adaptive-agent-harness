# Personal Laya Linux process monitoring and result preservation

This change is offline and model-free. It does not authorize Laya execution.
Phase 6A remains BLOCKED / INCONCLUSIVE. Existing Live receipts are immutable.

## Evidence and confirmed defect

The three most recent Live receipts record model Ready, completed Choice/result
validation/return, actual Worker exit 0, and failed memory observation with
MEMORY_FIELDS_MISSING. They do not record the failing PID/TID or the exact
pidfd/proc/waitpid ordering. The historical trigger remains UNKNOWN.

Linux permits a thread-group leader to be Zombie while other threads remain
alive. A real model-free pthread_exit fixture demonstrates leader VmRSS/VmSwap
absence, live TIDs, a non-signaled pidfd and Popen.poll() == None. Previously
sample/kill/cleanup skipped every zombie leader. That is a confirmed memory
coverage and cleanup defect, independent of the unproven historical trigger.

## Execution responsibilities

Preflight retains exact TOOL approval, model/environment/implementation hashes,
Core FIT/PASS, private paths, one-shot SQLite reservation and resource admission.
The Runner owns Popen exit/reaping, bounded deadlines and termination. The
Watchdog samples same-UID process groups and descendants and never authorizes a
result. The Worker produces JSON. The existing validator checks model/input,
three candidate IDs, finite normalized distribution and ReasoningSupport binding.

A missing leader memory sample invokes bounded task enumeration. Leader and TID
starttime, owner and TGID are checked across the read. One live TID's shared mm is
counted once for its TGID. Zombie leader is not an exit or cleanup proof. pidfd
readiness proves group exit; only the owned Popen return code establishes the
root exit code. No final memory read is required after confirmed Popen exit.
Access denial, identity mismatch or missing memory in a live unverified group
remain fail-closed. A task disappearing during enumeration is not sufficient to
accept a result; another verified live task or independent group-exit proof is
required. A terminal race without sufficient evidence remains BLOCKED.

Bounded ProcessObservation events record monotonic elapsed time, PID/TGID,
starttime, leader state, thread count, sampled TID, memory-field presence, pidfd
exit evidence and owned return code when observed. The trace keeps the first
transitions and latest sample (maximum 64); it is not an exhaustive scheduler
trace. States distinguish RUNNING_OBSERVED, LEADER_ZOMBIE_THREADS_ALIVE,
EXIT_CONFIRMED, OBSERVATION_FAILED_WHILE_RUNNING, PID_IDENTITY_CHANGED,
MEMORY_LIMIT_EXCEEDED, TIMEOUT_TERMINATED and CLEANUP_FAILED. Legacy observation
labels remain for Receipt/JSON compatibility; old receipts are not reclassified.

## Result custody

The Personal backend decodes bounded stdout independently of safety acceptance,
including an unsafe termination after output production. The Personal Choice
validator rechecks schema, model/input/file manifest, candidate IDs and score
binding. It writes only a whitelisted summary; invalid payloads contribute no
candidate values or raw text. Summaries bind approval ID and digest, request,
input, model weights/manifest and candidate set. No original prompt, credential,
raw model response or source/log text is retained.

`choice-result-summary.json` is exclusive, private 0600 under an identity-checked
0700 directory, no symlink/hardlink, at most 16KiB, fsynced and reread for integrity.
Receipt references its SHA-256. States distinguish RESULT_PRODUCED,
RESULT_VALIDATED, SAFETY_VERIFIED and RESULT_QUARANTINED. RESULT_ACCEPTED is
recorded only in a successful Receipt, not prematurely in the summary. If Receipt
persistence fails, no durable acceptance exists and the one-shot reservation
prevents rerun. Summary persistence failure blocks success. Prior files are never
overwritten. Quarantine does not change a BLOCKED result to success and cannot
enter completed_choice_support; failed receipts keep output=None.

Acceptance requires exact current approval, owned exit 0 and PID identity,
previous valid memory observation with no running observation failure, no
threshold breach/timeout, valid bounded result schema/hashes, confirmed tree
cleanup and released reservation. Receipt/Audit persist the acceptance boundary.
A valid model result alone grants no execution/adoption authority.

## Verification and limits

The explicitly invoked `tests/fixtures/personal_linux_process_probe.py` uses tiny
real Linux subprocesses, pipes and threads, an 8MiB allocation, private temporary
files and bounded time/256MiB address-space/CPU limits. It covers normal exit,
zombie leader with live threads, group termination, low fixture-only RSS breach,
timeout, SIGKILL, descendants and produced/tampered files. It imports no ML model.
The unit suite keeps its global subprocess/network prohibition. Deterministic
pidfd/Popen observation-delay, access denial, PID reuse, schema/hash errors,
quarantine, Receipt failure, approval/duplicate boundaries are tested with mocks;
these are not claimed as induced kernel permission failures or real PID reuse.

PERSONAL_LOCAL remains sampled protection, not kernel enforcement or a sandbox.
Same-UID malicious processes and escaped, unobserved descendants cannot be fully
isolated by proc sampling. Existing PERSONAL_ENFORCED and Managed policy bodies
are unchanged. Shared executor changes are a default no-op Personal custody hook
and optional Receipt fields; regression checks cover the original paths.

Limits remain MemAvailable >=4GiB, RSS+Swap 3GiB, 50ms, CPU-only single Worker,
initialization60s, inference10s, Host90s, total165s, no retry. No model, package,
lockfile, environment, historical approval/Receipt/Audit/marker is changed.
A fresh REQUESTED review fixes new implementation/policy/model/input/output
hashes. Only explicit user approval of that exact review permits one new Live
load and Choice request. No approval or execution marker is issued here.
