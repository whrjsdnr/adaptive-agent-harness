# Phase 10C-R10 — Initialization / Watchdog offline analysis

Status: IMPLEMENTED / OFFLINE_VERIFIED only after the recorded checks pass. No model loads,
inferences, HTTP requests, installations, administrator operations or retries in this phase.
Phase 6A remains BLOCKED / INCONCLUSIVE.

## Evidence and confidence

R9 receipt SHA-256: `0968b01f4bfcfbc144b1a38767be164a62b347b12db8d496bed43d3dbb57c048`.
R6 receipt SHA-256: `eedfdcb0d505f07f8283976e2d5f420e0215d2d81265a2d37ce46895a9ec6994`.
R6 has no phase observations; its internal timeout cause remains UNKNOWN. R9 records
TORCH_IMPORT 2.687398s, LAYA_IMPORT 0.071123s, TOKENIZER_INITIALIZATION 13.103764s.
MODEL_CONFIGURATION started at shared-origin 25.251612s and has no END. Initialization
TIMEOUT occurred at 27.501797s with INITIALIZATION_DEADLINE. Safetensors loading and Ready
have no START. No inference was authorized or observed. R9 child exit73 is confirmed by
diagnostics and memory observation; receipt exit70/BLOCKED is the backend's replacement
on an observation exception. The exact historical exception was not retained: UNKNOWN.
The race repaired here is reproducible, not proven to be the historical R9 cause.

## Installed Laya 0.4.12 loading order

Installed `laya/agent.py` and `laya/common.py`, pinned by the existing environment manifest,
are authoritative. No latest-main equivalence or unrecorded upstream commit is assumed.
Local Agent construction: local path selection -> verify_digests -> _fix_tokenizer_config ->
read rl_agent_config -> choose explicit CPU -> _load_tokenizer -> build_model(pretrained=False)
-> safetensors.torch.load_file -> architecture compatibility -> load_state_dict(strict=True)
-> eager runtime setup/eval. compile=False / fast=False avoids compile warmup. No predict.

_load_tokenizer uses AutoTokenizer.from_pretrained(local tokenizer directory), caches by path
and config mtime within that process, and parses the 34,363,188-byte tokenizer JSON. Cache is
cold in a fresh subprocess. Its remote fallback exists if the directory is missing, so AAH
requires all verified local files and sets HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE. These flags
are not a kernel network sandbox. Timing inside parsing is UNKNOWN; 13.104s is the whole
wrapped tokenizer operation, not a proven parser-only duration.

build_model imports Transformers, loads AutoConfig.from_pretrained(local encoder), applies
rope config, calls AutoModel.from_config under no_init_weights, then creates the decision
head (meta/to_empty no-init path). This constructs an architecture, not pretrained weights;
CPU allocation/library dispatch can cost time. Per-subfunction timing is UNKNOWN. The
training/pretrained=True branch can access the Hub but is not used here. AutoConfig /
AutoTokenizer defaults do not enable trust_remote_code; verified configs contain no auto_map.
Safetensors supplies tensor data; load_state_dict copies and checks it strictly. No pickle
or automatically trusted remote model code is used. Real compatibility after that point is
unverified because R9 did not complete model construction.

## Tokenizer normalization

Verified tokenizer_config has tokenizer_class=PreTrainedTokenizerFast and extra_special_tokens
as a dictionary. Neither missing class, TokenizersBackend nor list conversion applies.
Normalization is NOT NEEDED. Original model hashes remain unchanged. Laya's helper would
write a same-directory temporary file and replace config if needed, which is inappropriate
for an immutable staging directory; it catches errors and warns. If another model ever needs
normalization, first propose a private derived copy with parent/source/derived hashes and
exact transformation under a fresh review. Do not alter original hashes or silently normalize.

## Deadline accounting (unchanged)

All elapsed observations use monotonic time. Executor admission, model hashing/staging and
snapshotting precede Host start and are outside its30s; receipt.elapsed_ms includes these.
Host30s wraps backend.run, including the second full environment revalidation (R9 5.386s),
watchdog setup, spawn, child validation (1.270s), imports, initialization and result validation.
Child initialization20s begins before Torch import: imports/tokenizer/construction/weight
load all share20s. Its event at 27.502s is consistent with entry near7.485s. No proof of
incorrect double charging: scopes overlap intentionally; preflight/staging are not subtracted
again from child20s. Host runtime validation reduces the time Host can allow the child.
Watchdog30s starts after gate release; Host30s remains earlier. Reasoning inference10s has a
separate scope after Ready; initialization-only has inference0. Cleanup uses a shared5s
monotonic deadline outside the backend body; final receipt elapsed is not a model-init timer.
Python SIGALRM delivery may be delayed in native code. No hard real-time guarantee is made.

Future budget policy proposal, NOT applied: separately cap and journal preflight, staging,
worker init, inference and cleanup; decide explicitly whether Host is end-to-end or worker-only.
Measure hash/import costs first; no numeric budget increases are approved here. Any changed
budget or boundary needs new request/policy/implementation binding and explicit TOOL approval.
R11 review retains20/0/30s initialization/inference/Host and existing memory settings.

## Confirmed Watchdog defect and minimal repair

Old sample reads /proc/PID/status, rechecks starttime, then indexes VmRSS/VmSwap. The process
can drop memory fields during exit before the second identity snapshot reports a zombie.
That raises KeyError, which backend maps to OBSERVATION_FAILED/exit70 even if the owned
child exits73. Mock reproduces this boundary. Positive exit evidence now distinguishes it:
missing memory or /proc read disappearance is accepted only when pidfd POLLIN proves exit,
or process lookup fails and identity is absent/zombie. PID identity change is rejected; live
missing fields, denied reads and ambiguous observations still fail closed. No successful
model output is fabricated. pidfd readiness does not prove OOM or completed inference.

Optional monitoring_status records MONITORING_ACTIVE / PROCESS_EXITED / TIMEOUT_TERMINATED /
OBSERVATION_FAILED / PID_IDENTITY_CHANGED / CLEANUP_FAILED. A bounded observation_error enum
retains safe failure categories without paths, raw exceptions or process contents. Legacy
JSON omits absent new fields. Existing cleanup walks known identities and group descendants,
uses identity-checked pidfds, kills/reaps under5s and holds reservations if termination is
unknown. Normal leader exit does not imply descendants are gone. Same-UID hostile processes
and unsampled memory spikes remain outside the PERSONAL_LOCAL isolation guarantee.

PERSONAL_LOCAL remains observational: startup available3GiB, tree RSS+Swap2GiB threshold,
50ms sample period. PERSONAL_ENFORCED and Managed policies are unchanged. No approval is
restored or reused. Scores, Compatibility/Evaluator outcomes and candidate adoption unchanged.

## Verification and next step

See new artifacts/phase10c-r10-initialization-diagnostics-20261020/completion-report.json for
commands/counts and preservation hashes. Tests use fake ML modules, synthetic clocks and
mock process identity/exit readiness, including 13.104s tokenizer then construction timeout,
Host preconsumption, safetensors delay, signal termination, unreadable live process, pidfd
exit, identity reuse, descendants, receipt persistence failure and consumed approvals.
No actual model or OOM fixture was run.

The separate R11 initialization review binds the repaired implementation and unchanged
budgets, with a fresh request/approval ID, expiry and output path. It is a review only;
there is no APPROVED grant and no model launch. Ready under20s and actual monitoring reliability
remain UNKNOWN. Choice inference remains blocked until initialization is verified and its
own explicit TOOL approval is issued.
