# Personal Laya runtime responsibility separation

Phase6A remains BLOCKED / INCONCLUSIVE. Historical Receipts, approvals, SQLite Audit and
markers retain their original meanings and bytes. The last Live run reached Ready and
INFERENCE/RESULT_VALIDATION/RESULT_RETURN END with Worker exit0, but parent observation
failed. The exact old root/descendant /proc, pidfd and waitpid ordering remains UNKNOWN.
Model-free mocks reproduce two concrete defects: sampling after known completion and
sampling across owned exit before the runner checks process status.

## Before

Choice inherited the initialization-only executor for budget support. Shared Host/SQLite
orchestration called a backend that also decided result eligibility, decoded output,
managed local/cgroup branches and classified memory failures. Watchdog sampled before
Popen.poll, reopened pidfds to prove an already reaped leader's exit, and used a special
exception plus a50ms wait. Backend and observer both translated the same failure state;
cleanup killed the same root via guard.kill, Popen.kill and guard.cleanup.

## After: PERSONAL_PROCESS_ORDER_V1

- Preflight: existing PersonalLayaWorkerExecutor + LayaWorkerExecutor approval, model/runtime/
  implementation hashes, schema, paths, one-shot ledger, Host reservation and immutable
  staging. Initial/choice executors now share this existing Personal base directly.
- Runner: LocalLayaProcessBackend, wait_personal_process and cleanup_personal_process own
  subprocess/gate, monotonic deadline, owned Popen exit, kill/reap and descendant cleanup.
- Observer: RssMemoryWatchdog samples a live process tree, records memory/errors, and
  provides identity-safe termination. `wait` remains only a legacy API forwarding method.
- Worker: existing personal_entry and worker_entry load verified local files, predict one
  choice, check identity bindings, validate/flush bounded JSON. No loading code changes.
- Validator: existing WorkerOutput/PersonalLayaChoiceExecutor enforce finite distribution,
  exact candidate IDs, model/input/file binding, then existing completed_choice_support
  validates advisory ReasoningSupport. Exit0 and valid JSON alone cannot become success.

Every iteration first checks sticky safety failures and the remaining Host deadline, then
polls the owned Popen child. Known exit needs no final /proc memory sample or fresh leader
pidfd. A missing-memory/disappearance error during sampling is resolved only when it
concerns the root and an immediate owned poll actually confirms exit. Prior valid root
sampling, unchanged PID/starttime and no prior monitoring failure/breach are still required.
There is no pending-exit exception,50ms grace wait, sample retry or eventual-exit forgiveness.
Denied reads, changed PID, descendant memory errors and still-live missing fields fail
closed. Therefore ambiguous exits can still block; offline tests do not prove Live repair.

Process state has one source: optional runner_state CREATED/RUNNING/COMPLETED/FAILED/
TIMEOUT/MEMORY_EXCEEDED/OBSERVATION_FAILED. Old monitoring/lifecycle labels are compatibility
projections, not independent approvals. COMPLETED means process exit0, not valid model
output or execution permission. Old JSON omits absent fields; no old record migration.

Local cleanup has one owner and a shared5s bound. cgroup/enforced observation and Managed
Runtime policies retain their existing contracts. Uncertain cleanup keeps reservations.
Transport decode failure returns an invalid output in the existing report so Receipt/Audit
can retain memory/cleanup evidence instead of losing the whole report to a parse exception.
Only the existing result validator decides acceptance after cleanup and safety verification.

## Validation retained on purpose

Whole environment hashing in preflight and immediately before spawn protects two different
trust boundaries around staging; there is no held immutable environment snapshot that would
justify dropping the second check. Parent staging copy hashes and child held-fd model hashes
protect different file identities. Laya's expected_sha256 remains. Pydantic revalidation at
public APIs prevents model_copy budget/scope bypass. Those checks are not removed merely
because their names repeat. Managed worker.py and worker_files.py are unchanged.

Host90s is owned by the existing Host handle. The runner clips its deadline to that active
remaining timer rather than starting a second full90s after runtime verification. Imports/
model loading share60s, prediction10s, overall165s. Preflight30s/model verification20s/
staging30s/spawn5s/child runtime5s/cleanup5s remain nested finite budgets, never additive
extensions. PERSONAL_LOCAL retains CPU1 worker1,4GiB startup available,3GiB RSS+Swap and
50ms sampling. It is observation, not kernel enforcement or a security sandbox.

## Tests and Live authority

Mocks exercise normal output through the actual Personal backend, validator, SQLite and
ReasoningSupport; running observation/threshold/timeout/PID/invalid JSON/hash/cleanup failures
remain blocked. The baseline failure log and final full unit/lint/format/diff results are
preserved under artifacts/phase10c-personal-runtime-refactor-20261020.

The user's follow-up instruction requests a fresh Live review followed immediately by one
rerun. After offline checks pass, bind new implementation/policy/model/environment/input,
fresh ID/expiry/output/marker into a separate one-shot TOOL grant for that instruction.
No consumed approval/marker is reused. The approved scope remains exactly one local load
and one INITIAL A/B/C choice, advisory-only ReasoningSupport, unchanged budgets, no retries,
no API/Docker/Agent/SOC/download/admin/Git writes. Any preflight mismatch blocks execution.
