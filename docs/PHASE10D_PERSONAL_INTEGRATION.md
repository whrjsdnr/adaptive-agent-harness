# Phase 10D — Personal conversational Harness integration

The working tree connects the existing Responses adapter, Core filters, Personal
Choice executor, ReasoningSupport, Preparation and Builder. The installed CLI
Wheel and both virtual environments are unchanged. After offline verification,
the user explicitly authorized a finite DEV_TEST scope. The actual INITIAL
integration and test Artifact restart passed; counts and evidence are below.
Phase 10C's separate live receipt remains unchanged and was not reused as a grant.
Phase 6A remains BLOCKED / INCONCLUSIVE.

## Explicit user flow

Use the existing `aah chat` with an explicitly configured ADVISORY Laya model and
reviewed `openai` / `gpt-5.4-mini` configuration. First use `/preparation`,
`/questions`, `/answer` or `/interpret`, `/accept`, `/review`, `/confirm` for missing
execution facts. The natural parser returns an untrusted structured draft; it
never silently applies CPU/RAM, image, argv, network or permissions. Hardware
capacity and the human resource ceiling remain separate. Static Agent analysis
cannot establish actual resource minima or performance; unconfirmed facts remain
UNKNOWN. Agent role/goals may occur in the reviewed natural request; they are not
promoted to measured requirements or retained as raw conversation.

After human Preparation confirmation:

```text
/harness <natural request>       CONNECT: structured candidate envelope
/harness-status                 local checkpoint/evidence only
/harness-score REQUEST.json     TOOL: exact new PersonalLayaChoiceRequest
/harness-recommend              separate CONNECT: allowlisted ReasoningSupport
/harness-select CANDIDATE_UUID   TOOL: exact selected Preparation review
/harness-preview                existing Core TOOL gates; files/diff/hashes
/harness-save                   existing exact PACKAGE gate; atomic Builder write
```

The human supplies the scoring request via a reviewed local file, never through
LLM Tool Arguments. Its context must match the session's exact current Core
context. Its plan binds the existing local five-file model, dedicated environment,
implementation/policy, memory/time limits, output and ledger. Old request files,
approvals and consumed markers are not reused. `/harness-score` does not fetch a
model or package. The existing empty-argument registry and Durable Tool Intents
are unchanged. `--review-tools-only` cannot dispatch scoring or confirm a choice.
The normal DISABLED path and existing `/preview`/`/save` commands remain available.

Candidate envelopes reuse `HarnessCandidateProposals`: one to three distinct
IDs/resource settings, desired count three, resource strategy and change scope.
Additional fields are allowlisted reason codes, explicit UNKNOWN assumptions and
`INHERIT_CONFIRMED_PREPARATION`. Environment commands, image changes, arbitrary
permissions, scripts or authority are not representable. Free-form model prose is
not stored as a checkpoint. Reasons such as LOWER_MEMORY, BALANCED_RESOURCES and
CORE_CONSTRAINTS explain a proposal without claiming measured improvement.

## Boundaries and reuse

1. The existing Structured Output request path enforces Privacy, exact CONNECT,
   finite token/cost/time limits, durable request reservation and no retry/fallback.
   Candidate generation uses capacity, the confirmed ceiling and static counts;
   no Agent source, filenames, credential or original logs are projected.
2. HarnessScoringAdvisor and Compatibility/resource policy filter the whole set.
   Only FIT/PASS members go to Laya; one/two survivors are allowed, zero blocks.
   Generating replacement candidates requires a new workflow/session and CONNECT.
3. The same PersonalLayaChoiceExecutor executes once and preserves a private
   summary. The transfer requires RESULT_ACCEPTED and the matching summary hash,
   request/approval binding, existing result validation and completed cleanup.
   No QUARANTINED result becomes advice. No model reload is used for recommendation.
4. `completed_choice_support`, Session.record_advice and reasoning_support reuse
   existing typed model/input/candidate/policy evidence. A separately reviewed
   Responses request includes only typed ReasoningSupport as untrusted reference
   data. The model may prefer another eligible candidate, but must supply reason
   codes and correctly declare disagreement. This is never user confirmation.
5. Exact candidate confirmation constructs an AgentPreparation with only resource
   limits changed. Image, argv, source inventory, requirements, network, security,
   dependencies and permissions are inherited. Existing Core is rerun at every
   resumed boundary and by Builder. Preview uses the Generator, Porting Manager,
   Builder and approval registry. Nothing is written until the PACKAGE gate.

The only Personal worker contract expansion is the valid comparison domain:
1..3 fully filtered candidates and measured ADAPTATION with a matching baseline
Harness/configuration. INITIAL three candidates remain the default. The model
loader, Watchdog, exit-transition evidence, runner, memory protection and cleanup
implementation are unchanged. The operation, fixed runtime and all resource/time
literals are unchanged; new implementation/policy hashes invalidate old grants.

ADAPTATION uses the same Python workflow `propose(..., purpose="ADAPTATION",
baseline_metrics=..., baseline_harness=...)`. It requires existing MEASURED run
bindings to source, target, baseline Harness and metric units before API dispatch.
Synthetic baselines are rejected by the real-worker path. The unit fixture tests
MEASURED-contract validation only; it is not a new measurement. The terminal UI
initially exposes INITIAL; measured baseline selection remains an explicit Python
API input. No optimization adoption API or baseline replacement is added.
Benchmark/Evaluator and subsequent execution approvals still decide improvements.

## SQLite, failures and recovery

An optional excluded-when-absent typed `harness_workflow` field preserves legacy
JSON/Audit hashes and requires no SQLite migration. Checkpoints store prompt hashes,
allowlisted candidate metadata, Core context, advice hash, recommendation and
selection/preview hashes. They never store API keys or raw prompts/responses.
Attempts are checkpointed before dispatch; interrupted PROPOSING/SCORING/
RECOMMENDING/SAVING remains non-replayable. Failures retain a safe stage and ERROR
Audit, existing Worker Receipt/summary and budget. Storage errors fail closed and
preserve the original error; a failed store cannot be used to dispatch more work.

CONNECT approval IDs are now persisted in existing request/session Audit fields
and checked against the durable request ledger. Rebinding a consumed ID to another
payload does not permit reuse after restart. Legacy null references remain null;
old approvals are not inferred or migrated. TOOL, CONNECT, SESSION_OPEN and PACKAGE
remain distinct. A restart restores evidence, never a volatile artifact preview
or approval. Saving after restart requires a fresh preview and fresh PACKAGE grant;
duplicate saves and in-flight replay are denied.

## Validation and live readiness

Mock wire tests exercise the actual Responses serializer/decoder, Core, five
inert model-file hashes, real Personal executor with injected backend, accepted
result preservation, SQLite/Audit and Builder writes inside pytest temporary
folders. Natural draft confirmation, 1/2/3 valid candidates, all-invalid blocking,
ADAPTATION evidence, disagreement, failures/denials, storage/summary tampering,
review-only, token budget and restart/reuse are covered. Mock evidence is never
labelled Live. The full unit and quality results are recorded in the completion
artifact.

[Official model documentation](https://developers.openai.com/api/docs/models/gpt-5.4-mini)
currently lists Responses, Structured Output and function support with standard
text prices $0.75 input / $4.50 output per million tokens.
[Structured Output documentation](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses)
requires closed object schemas. We keep the existing adapter and strict schemas;
provider support does not prove this integration or any account's billing status.

New Live review stages are separate. The first candidate request can be frozen
before a response. Actual candidates, the Worker request/TOOL scope, accepted
ReasoningSupport continuation and PACKAGE diff/output can only be frozen after
the preceding stage's real result. Templates with unknown values are explicitly
BLOCKED_NOT_EXECUTABLE, never blanket approval for the entire flow. A human must
confirm the fixture Preparation, paid request scope and every dependent exact
review. This original per-action readiness document remains BLOCKED_NOT_EXECUTABLE.
The subsequent explicit user DEV_TEST authorization is separate; no old grant
or marker was reused.


## Explicit Personal DEV_TEST policy

Production is the default. `aah chat --dev-test-scope FILE --dev-test-sha256 SHA`
activates the operator-reviewed scope only when both arguments, expiry, private
output root and fixture/source binding validate. Provider output cannot enable it.
`DevTestAuthority` supplies fresh exact IntegrationApproval objects through the
existing gates, rather than bypassing SESSION_OPEN, CONNECT, TOOL or PACKAGE.
Its dedicated SQLite ledger durably reserves every grant before dispatch and
checks finite cumulative limits across process restarts. Unknown usage retains the
full reservation; validated persisted request/response evidence settles usage.

The authorized test scope fixes gpt-5.4-mini, POST Responses, synthetic prompts,
output limit 1024, 30-second request timeout, 20 API attempts, $1 local estimated
cost budget and 8,020,480 cumulative reserved/settled tokens. The latter conservatively
allows each request's full 400,000 input-context ceiling, not an assumed zero.
Local scoring has an additional finite ceiling of 10 requests, fixed existing
models/environment and all 3GiB/4GiB/50ms/60s/10s/90s/165s policies unchanged.
The local budget does not guarantee an account's final invoice ceiling. Actual
user projects and Harnesses are outside the scope; no runtime execution is granted.

Authorized local code fixes may refresh the advisor implementation fingerprint in
the effective configuration; provider, model, prices, budgets, data and path scope
remain fixed. Every resulting exact payload gets a new grant and audit entry.
No consumed approval is reused. The normal Production action checks are unchanged.

## Actual INITIAL integration result

The final run is `run-ed36b4b7-9257-432b-a0b8-e26bcd7d4efe` under
`artifacts/phase10d-dev-test-20261020`. Both actual Responses requests returned
HTTP 200. OpenAI generated distinct CPU/RAM candidates 1/1GiB, 2/2GiB and
3/3GiB; all passed the existing Core. Local Laya returned relative probabilities
0.0528, 0.2079 and 0.7393. They sum to 1 and are not calibrated success
probabilities or measured improvements. Accepted ReasoningSupport reached a
separate OpenAI recommendation, which preferred the third candidate with Core,
resource and uncalibrated-signal reason codes. Its actual performance is UNKNOWN.

Test-only confirmation and PACKAGE grants were delegated by the explicit user
DEV_TEST scope. Builder saved 14 files, including Dockerfile, Compose, Harness,
source fixture and reports. A separate process restored the SQLite session and
advice, verified every Artifact SHA-256 and rejected duplicate saving. This is
HARNESS_E2E_VERIFIED for this synthetic Personal test, not Docker/Agent execution,
a real user Harness approval or measured optimization adoption.

The successful Worker initialized in 35.423s and inferred once in 5.633s, with
2,482,675,712-byte observed tree RSS+Swap peak and 42.241s CPU measured at result.
Worker/driver exited 0; wait reaped the child, no descendants remained and no
TERM/KILL was necessary. Observation is not kernel memory isolation.

Across this development session there were three actual API requests (4,929 input,
791 output, 5,720 total tokens; standard usage-based estimate $0.00725625), two
fresh Laya executions and no reuse of a failed grant. The first run reached Ready
and inference but failed result validation. Tokenizer-only reproduction showed
34 dropped state tokens at the existing 1024-token limit; the historical precise
validator code was not retained and remains UNKNOWN. Personal Choice now passes
losslessly compact JSON as the official string state, with a separate wire-input
hash. Reproduction falls from 1024 truncated tokens to 965 untruncated tokens;
all semantic fields, candidate IDs, hashes and limits remain unchanged. Validation
failures now record an allowlisted code, never raw outputs. Managed/non-Choice
serialization, model files and loader/Watchdog/cleanup are unchanged.

Live ADAPTATION with a measured Agent baseline, actual workload performance,
production deployment and the installed older Wheel are unverified. This work
performed no Docker/Agent/SOC execution, downloads, installations, admin changes,
or Git stage/commit/push. Phase 6A remains BLOCKED / INCONCLUSIVE.
