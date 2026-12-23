# Phase 10C-R2-R4-R8: official Laya input contract

This is static verification and Mock integration only. No model imports/loading,
inference, package/model downloads, OpenAI calls or Docker/Agent/SOC runs occur.
Phase 6A remains BLOCKED / INCONCLUSIVE. Prior approvals/receipts are preserved.

## Source and API authority

Installed METADATA and `laya/__init__.py` identify0.4.12. The reviewed official
commit is `ffc142012af63d015fa19f05f29f9c5ff329a2cc`; its version, publishedv0.4.12
tag and currently observed main all advertise0.4.12. Version agreement does not
prove byte-for-byte distribution/commit identity. The PyPI installation has no
`direct_url.json` establishing a Git commit. Local source file SHA-256 and the
existing installed-runtime/lock manifests are the authoritative runtime inputs.
The moving main commit is not used as an execution pin.

Official references (read-only source browsing):

- [fixed source Agent](https://github.com/NandhaKishorM/laya/blob/ffc142012af63d015fa19f05f29f9c5ff329a2cc/laya/agent.py)
- [versioned public exports](https://github.com/NandhaKishorM/laya/blob/v0.4.12/laya/__init__.py)
- [official repository](https://github.com/NandhaKishorM/laya)

Installed source API findings:

| Name | Contract |
| --- | --- |
| `Router` | Pure-Python routing/cache; default `preload=False`, `max_loaded=2`. First load/predict can construct/download an Agent. |
| `Router.load(name)` | Resolve model, build on first use, cache and evict by LRU. `max_loaded` is a resident-cache cap, not a hard Peak RSS limit. |
| `Agent(local_path, device='cpu', ...)` | Eager construction of one model. CPU Worker uses this directly after path/hash validation. |
| `laya.load(...)` | Factory with repository defaults and possible download/backend selection. Not used by AAH's fixed local Worker. |
| `Agent.predict` | Alias of `system_one(state, questions, ...)`. State accepts text, JSON dict or conversation list. |
| `choice` | Question type, with criteria mapping option key to description; not a separate `Agent.choice` method. |
| `score` | Question type with ordered criteria list; response score is an expected ordinal index and includes a legend/distribution. |
| `noul` | Binary question type; returns P(true). Independent candidate NOUL questions do not form a joint relative choice distribution. |
| `confidence` | For choice/score: normalized entropy concentration `1-H(p)/log(k)`. For NOUL: max(P(true),1-P(true)). |
| `answer_confidence` | Maximum probability, with optional binning/calibration behavior. No AAH held-out calibration is established. |

The Worker deliberately does not instantiate Router or call `laya.load`. A future
Router design would need `max_loaded=1`, pinned local sources, download prevention
and separate approval; cache eviction after construction does not prove a one-model
transient memory ceiling. Single approved subprocess/CPU thread remains the current
boundary. No Router model is constructed during this phase.

## AAH INITIAL / ADAPTATION projection

`build_choice_input` consumes the existing typed `AdvisorInput.scoring`. Default
three proposals are generated upstream; Core FIT/PASS filtering occurs before this
projection. One or two actual eligible candidates are accepted without padding;
zero eligible candidates remains BLOCKED/new CONNECT required upstream.

The Pydantic `LayaChoiceInput` schema and bound expected projection reject extra
fields, non-FIT/PASS candidates, duplicate IDs, changed resources, wrong criteria
keys/text or a different comparison set. State contains:

- purpose, numeric hardware/GPU summary, Agent type/role and requirement summary;
- one list of eligible Candidate UUIDs/resources/design purposes/Core evidence;
- optimization objective and candidate-set hash;
- for ADAPTATION, baseline Harness hashes/resources, Benchmark hash and metrics;
- explicit interpretation/approval limits.

Unknown Agent type/role stay UNKNOWN; file/dependency counts are observed summaries,
not a role classification. Legacy contexts without requirement details retain null.
No source code, argv, credentials, raw logs or guessed runtime permissions are sent.

Questions use one fixed key `harness_candidate`:

```json
{"harness_candidate":{"type":"choice","instructions":"Compare candidates against the objective and Core constraints; advisory only.","criteria":{"<candidate UUID A>":"CPU 1.0 cores; RAM 1073741824 bytes; LOW_MEMORY","<candidate UUID B>":"CPU 2.0 cores; RAM 2147483648 bytes; BALANCED","<candidate UUID C>":"CPU 3.0 cores; RAM 3221225472 bytes; LOW_LATENCY"}}}
```

The exact instruction string and full examples/schema are saved in the new R8
artifact directory. Criteria keys exactly equal canonical Candidate UUID strings.
A content hash binds the actual rendered State+Questions, independently of the
existing context/input hash and candidate-set hash.

ADAPTATION accepts an optional existing `HarnessSpecification` through
`adaptation_context(..., baseline_harness=...)`; its complete hash, Harness/Agent/
source/target IDs must match the Benchmark records. Only then are resource deltas
computed. Missing baseline configuration blocks real choice scoring. Target host
capacity or usage peaks are never substituted for a Harness's configured limits.
The dedicated synthetic benchmark path can bind its existing resource-only fixture
manifest. That path stays explicitly SIMULATED and is rejected by real Workers.
CPU/RAM deltas are supported; unsupported Worker-count changes remain excluded.

## Output and semantics

The installed Agent returns an object with `answers` and `usage`. A choice answer
contains `type`, `choice`, `probabilities`, `confidence`, `answer_confidence`, and
`action.act_probability`. This action probability is model data; it is not an AAH
TOOL/CONNECT/PACKAGE permission and is not forwarded as execution authority.

The parser requires exactly the expected question and complete Candidate IDs,
finite0..1 probabilities/confidences, an argmax-compatible choice, complete input
coverage and a probability sum within the official four-decimal rounding error
(`candidate_count * 0.00005 + 1e-9`). It never normalizes or repairs values. Duplicate
entries, missing/extra candidates, unexpected action fields, NaN/Inf and mismatched
model/input/comparison hashes are rejected.

The optional `choice_signal` records model-selected Candidate ID, distribution,
entropy confidence, answer confidence, Model ID/revision/hash, context input hash,
rendered Laya input hash and candidate-set hash. `execution_authority=False` and
`calibration_status=UNVALIDATED_FOR_AAH`. Candidate scores carry the separate
`CHOICE_RELATIVE_PROBABILITY` type; no binary/ordinal score is relabelled implicitly.

Worker -> LayaAdapter -> AdvisorRecord -> ReasoningSupport preserves this signal.
AAH's `selected_candidate_id` remains None. Compatibility/Evaluator/Baseline and
user approval remain authoritative; OpenAI may disagree and any follow-up requires
Privacy Gate plus a separate CONNECT approval.

## Worker / timeout compatibility

Only scoring-bound requests switch to the shared choice question. Existing
non-scoring NOUL contracts and historical receipts remain compatible. Model path
must be the reviewed local immutable staging path with all five files present,
preventing a missing path from being interpreted as a repository download request.
No Router/loading factory fallback is added.

R7 phase diagnostics, private FD/validated sidecar and initialization20s/inference10s/
Host30s deadlines remain. PERSONAL_LOCAL retains startup MemAvailable>=3GiB,
RSS+Swap threshold2GiB and50ms observations; no kernel enforcement is claimed.
Choice input/output changes are not evidence that R6 timeout is fixed. R6 model
phase remains UNKNOWN. No live call is performed or approved by this document.

Next execution requires a fresh exact request/schema/model/runtime/implementation/
policy/output/expiry TOOL review and explicit approval. Consumed R6 grants and
markers must never be reused. Real CPU compatibility, token coverage/latency and
memory remain UNKNOWN until that separately approved run.
