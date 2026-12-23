# Autonomous Personal Laya CPU Choice integration

Goal: one approved local CPU model load reaches Ready, followed by one choice prediction
on three Core FIT/PASS candidates, validated probabilities and local ReasoningSupport.
Until that approved operation succeeds, implementation/mock results are OFFLINE_VERIFIED,
not LIVE_SCORING_VERIFIED. Earlier R6/R9/R11/R12 failure evidence is immutable. Phase6A
remains BLOCKED / INCONCLUSIVE.

## Repairs and reuse

The R12 CHILD_VALIDATION5s scope included implementation hashing and rehashing678,201,636
model bytes. Its exit73 proves TimeoutError within child validation, but the original
substep/source is UNKNOWN. Split runtime/engine verification5s from streaming model-file
verification20s. Per-file hash stages and explicit timeout sources now survive a failure.
Do not remove checks or blame a particular historical file without evidence.

`model_guard.verified_model` opens paths below a held root directory fd using O_NOFOLLOW,
streams SHA-256 without allocating the whole weight file, and binds path/hash/size to
fd device/inode/mtime/ctime/mode/owner/link count. It checks identity across hashing and
holds descriptors through model initialization and prediction. Path/descriptor identities
are rechecked before accepting output. No post-check rehash is needed when file identity
is unchanged. Parent immutable staging and Laya's own expected_sha256 verification remain;
they defend different boundaries and are not silently bypassed. Extra/symlink files and
identity changes fail. This mitigates replacement races; it is not complete isolation from
a malicious same-UID process. Original model/config/tokenizer files are never rewritten.

Add a narrow PersonalLayaChoiceRequest/Plan and PERSONAL_CHOICE_V3 budget: PERSONAL_LOCAL,
3GiB RSS+Swap threshold,4GiB MemAvailable startup minimum,50ms sampling, one CPU thread,
one worker, initialization60s, inference10s, Host90s, whole command165s, cleanup5s,
preflight30s/staging30s/model verification20s/runtime verification5s/spawn5s. Parent runtime
rehash remains capped20s. These are nested budgets, not additive extra time. Host or total
can expire before an inner nominal allowance. Native code can delay signal handling.
No automatic resource increase, retry, fallback or model download. V2/legacy contracts and
Managed/PERSONAL_ENFORCED policies remain unchanged. A consumed approval is never reused.

The child uses the installed Laya0.4.12 local Agent, CPU/eager/compile=False/fast=False,
verified local config/tokenizer/weights and no Router. GPU OOM fallback is inapplicable to
this explicit CPU path. One `Agent.predict` receives one choice question for all3 IDs.
Use the existing choice projection/parser and complete input coverage check, not3 individual
model loads/predictions. Sequence budget1024; truncated input fails rather than being
silently accepted. Scores are uncalibrated within-set preferences, not success probabilities
or measured performance gains.

## Core and ReasoningSupport

Use existing benchmark_fixture(INITIAL), HarnessScoringAdvisor and CompatibilityEngine.
The readiness case is explicitly synthetic/declared CPU4/RAM4GiB/noGPU with a synthetic
CPU Agent and A1CPU/1GiB, B2CPU/2GiB, C3CPU/3GiB. This is model functionality validation,
not a real Agent execution or real performance benchmark. Only Core FIT/PASS candidates
enter the single comparison set. The review pins Agent/Target/candidates/context/choice
payload and model fingerprints.

PersonalLayaChoiceExecutor reuses existing approval/Host/reservation/staging/watchdog/SQLite
logic. Its success requires complete choice evidence and the five-file identity binding.
After it returns, completed_choice_support projects the validated receipt through existing
DecisionAdvisorService and reasoning_support. This projection never loads a model or calls
OpenAI. It avoids incorrectly wrapping a90s worker in the legacy advice-service30s maximum;
that service's short projection timeout and other APIs remain unchanged. No request, output,
input/candidate hash or model mismatch can become an accepted support record.

Model suggestion remains advisory: selected_candidate_id=None, execution_authority=False,
Core/Evaluator/Baseline/user approval boundaries unchanged. A later OpenAI continuation
requires its own CONNECT approval. No Harness files are generated/modified by this trial.

## Approval and execution

New review: artifacts/phase10c-autonomous-choice-review-20261020/execution-approval-request.json.
It binds exact model5/runtime/lock/source/policy/Schema/context/argv/resources/paths/expiry,
max1 model load and max1 choice prediction. Only REQUESTED is prepared. The user must approve
its exact SHA before an APPROVED TOOL grant is created. Old approvals are consumed and do
not apply. This follows the autonomous task's explicit execution-approval boundary.

The reviewed runner uses fixed argv and writes only private result/receipt/audit/marker and
ReasoningSupport artifacts. It validates Core constraints again before launch; accepts only
an exact request/approval match; and never retries. On failure preserve receipts and mark
LIVE_SCORING unverified. A successful worker result with failed support/output persistence
is PARTIAL, not full success. Cleanup must confirm descendants stopped before releasing the
reservation. A subsequent execution requires a new approved request/path/marker.

## Verification

See artifacts/phase10c-autonomous-scoring-20261020/completion-report.json for actual commands,
counts, source/artifact integrity and approval SHA. Mock tests include child runtime5s/model
verification20s separation, source/model hash/identity changes, Symlink/Hardlink/replacement,
missing/expired/wrong approval, timeout/OOM/cleanup/receipt failures, three-candidate choice,
NaN/Inf/ID/schema failures, SQLite restoration and pure ReasoningSupport ingestion. Run the
full unit suite serially after checking memory, Ruff lint/format and git diff --check.
No actual model load, inference, API, Docker, Agent, SOC, installation or download is
performed during readiness preparation. Real Ready/CPU/RSS/timing/distribution are UNKNOWN
until a newly approved live execution succeeds.
