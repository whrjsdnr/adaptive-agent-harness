# Phase 10C-R2-R4-R9: initialization-only CPU readiness

This phase implements and Mock-verifies a separate local model initialization
operation. It does not load a real model, call predict/choice/score/NOUL, download
files, call OpenAI or execute Docker/Agent/SOC. Phase6A remains BLOCKED/INCONCLUSIVE.
R6 failure/receipt/audit/marker are unchanged; its exact timeout cause stays UNKNOWN.

## Contract and reuse

`PersonalLayaInitializationPlan` extends the reviewed Personal plan with operation
`PERSONAL_LAYA_CPU_INITIALIZE_ONCE`. Only PERSONAL_LOCAL/RSS_WATCHDOG is accepted;
`inference_allowed=False`, inference budget0s, and the original initialization20s,
Host30s and cleanup5s remain. The reasoning operation retains its existing20/10/30.
Inherited reasoning input/sequence limits are unused and grant no inference right.

`PersonalLayaInitializationRequest` has a model-only context and no fictional Agent,
Harness candidate, prompt or question. Its digest includes the distinct operation,
model5 manifest, verified runtime/lock/implementation and dedicated output/ledger.
A fresh exact TOOL approval is mandatory. Old scoring/cgroup/R6 grants do not match.

`PersonalLayaInitializationExecutor` reuses the existing Personal executor/backend,
Host admission/reservation, immutable staging, memory gate/watchdog, private
subprocess, failure cleanup and SQLite/audit. It only overrides the typed request
and result contracts. Existing scoring result validation is preserved in its base
hook, and the normal scoring executor rejects an initialization request.

`InitializationOutput` requires an explicit initialization operation, model_ready
true, input/model hashes, initialization milliseconds, Peak RSS/CPU time and
inference_calls0. It has no scores, choice signal, inference milliseconds or
execution authority. Successful scoring outputs still require nonempty scores.
The Receipt's additive result union remains compatible with historical JSON.

## Child path and observations

The existing child dispatches solely on the validated operation. The initialization
function requires the exact local immutable staging path and all5 model files.
Child hash/config validation remains before imports; only CPU/eager Agent
construction is performed, using the existing expected-SHA5 and no remote-code flag.
No Router/loading-factory/download fallback or call to Agent.predict is added.

The common initialization helper is shared with existing infer(), preserving R7
stage diagnostics: SUBPROCESS_CREATE, TORCH_IMPORT, LAYA_IMPORT,
TOKENIZER_INITIALIZATION, MODEL_CONFIGURATION, SAFETENSORS_LOADING and MODEL_READY.
Each has START/END plus monotonic elapsed times. Initialization failure prevents
Ready; the R7 validated diagnostic sidecar and Receipt preserve available progress.
No model input/output text or raw exception message is retained.

## Resource/deadline scope

- Ordinary UID1000, no sudo/systemd/cgroup modifications.
- One Worker, one CPU thread, existing30CPU-second rlimit.
- MemAvailable>=3GiB before spawn; RSS+Swap observed threshold2GiB,50ms polls.
- Sampling and a venv are not a sandbox or kernel memory enforcement.
- Initialization20s covers Torch/Laya imports and model construction. No inference
  timer runs for this operation.
- Host30s still includes backend environment rehash, child boot/hash and execution.
  The post-gate watchdog has its existing30s budget. Setup/staging before Host
  start is outside that model deadline. Cleanup retains the existing shared5s.
- No timeout extension, retry, model substitution or resource increase occurs.
  This operation removes inference from the experiment; it does not prove the
  historical timeout was caused by inference or guarantee a full20s after overhead.

## Review and next action

Canonical review/request/REQUESTED template/preflight and a future gated runner are
in `artifacts/phase10c-r2-r4-r9-initialization-readiness-20261020`.
The review binds source/policy/model/runtime/schema hashes, exact argv, dedicated
output/SQLite/marker, approval UUID and UTC expiry. Drafts before runner formatting
are retained separately and are not executable reviews. Only the canonical review
SHA presented in the completion report is proposed for user approval.

`run-initialization.py --preflight` only reads/validates files and checks memory and
pidfd support; it does not import Torch/Laya or start a worker. `--execute` additionally
requires a separate APPROVED IntegrationApproval matching that review SHA, ID,
subject, scope and expiry, and creates an exclusive one-attempt marker. No APPROVED
file/marker/worker output is created in this phase.

After explicit user approval, revalidate all inputs and memory immediately before
execution. Permit at most one model loading attempt and zero predict calls. Stop
on the first failure, preserve receipt/audit/marker/diagnostics and do not retry.
Actual loading compatibility, phase times and memory remain UNKNOWN until then.
