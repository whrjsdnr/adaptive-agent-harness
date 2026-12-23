# Phase 10C-R2-R4-R7: Personal CPU Timeout diagnostics

This phase is offline only. No Laya model load/inference, external API request,
Docker/Agent/SOC execution, installation or download is performed. Phase 6A remains
BLOCKED / INCONCLUSIVE. R6 artifacts are immutable historical evidence.

## R6 findings

The approved process was attempted once and timed out. Its Receipt records exit -9,
420 process-tree samples, sampled peak RSS 913,833,984 bytes, sampled tree Swap zero,
cleanup confirmed and no retained reservation. The 46,216.38ms Receipt duration is
whole executor time, including setup/staging; it is not model initialization time.
Host-wide Swap increased 34,910,208 bytes; causation cannot be attributed to Laya.

Parent-side model/runtime verification and subprocess creation are evidenced.
Child-side hash verification, Torch/Laya imports, tokenizer construction, model
configuration, safetensors loading, model readiness and inference entry/completion
are UNKNOWN. No validated WorkerOutput was returned. The temporary stdout file
was removed with staging after confirmed process cleanup. stderr was DEVNULL.
There is no historical model phase trace to recover.

SIGKILL is consistent with the reviewed cleanup code. It does not prove a kernel
OOM or identify which model operation was interrupted. Mock reproduction of budget
contention is not proof of the historical R6 failure stage.

## Timeout coverage (unchanged)

| Boundary | Budget | Covered operations |
| --- | --- | --- |
| Controller preflight/executor preflight | No model timer | Environment and model validation before Host start |
| `_execute` setup | Outside Host model deadline | Admission, immutable model and engine staging |
| `WorkerHandle.start` | 30s | Backend runtime rehash, guard/pipe/process setup, child boot/hash, initialization, inference, output and backend cleanup |
| Local watchdog | 30s after gate release | Child process lifetime, with 50ms sampled RSS+Swap checks |
| Child initialization | 20s | Torch import, Laya import and Agent construction |
| Child inference | 10s | `Agent.predict` only |
| Child CPU rlimit | 30 CPU seconds | CPU time, not wall time |
| Backend cleanup | Shared 5s | Kill/wait and descendant confirmation |

The child phase budgets are separately implemented. They do not guarantee the
child receives their full sum: the enclosing Host 30s budget includes runtime
rehashing and child boot/hash overhead. A deterministic mock demonstrates that
25s setup plus 6s initialization exhausts the shared budget although the model
initialization alone is below20s. No timeout/resource policy is extended here.
Python signal delivery during native code can be delayed; independent parent
watchdog/Host cleanup remain necessary. No hard per-phase wall-time guarantee is
claimed. Existing nested deadline timer/handler behavior is preserved.

## Observations added

Personal child startup receives a private, append-only diagnostic descriptor and
shared monotonic origin. Bounded allowlisted events contain stage ID, START/END or
TIMEOUT, relative elapsed milliseconds and a fixed timeout-source enum. They contain
no model input/output, exception messages, credentials or filesystem paths.

Stages distinguish child validation, Torch/Laya imports, tokenizer initialization,
model configuration, safetensors loading, model readiness, inference and result
validation/return. Personal parent events include runtime verification, process
creation and cleanup. PID/start ticks, observed RSS+Swap peak, exit code and cleanup
status accompany the validated events. R6 has none of these new observations.

For pinned Laya0.4.12, scoped wrappers around `_load_tokenizer`, `build_model` and
`safetensors.torch.load_file` provide internal initialization boundaries. They are
installed only inside the approved single child, pass arguments/results/errors
unchanged and restore original functions in `finally`. The AAH parent never
imports installed Torch/Laya for diagnostics. Vendor files remain unchanged.

The channel is limited to64 emitted events per process,128 parsed events total,
64KiB, fixed stage/source enums and finite nonnegative elapsed times. The parent
retains only a validated event prefix after truncated/invalid output. Observations
are diagnostic evidence rather than proof of model correctness. A Personal venv
and this channel are not a sandbox against malicious same-UID code.

A new optional Receipt field is omitted for legacy/Managed results. Validated
`diagnostics.json` is persisted in the new output before staging cleanup, so a later
Receipt/checkpoint write failure does not destroy the available last-phase record.
Storage failure does not become success: the consumed request/approval and held
SQLite checkpoint block automatic re-execution. A storage failure can prevent a
Receipt entirely; the sidecar is recovery evidence, not a substitute success.

## Unchanged execution boundary

PERSONAL_LOCAL remains one CPU Worker, one thread, startup MemAvailable>=3GiB,
RSS+Swap threshold2GiB,50ms sampling, no retries. Sampling is not kernel enforcement.
PERSONAL_ENFORCED and Managed Runtime policies remain separate. Compatibility,
Evaluator, Baseline, Tool/CONNECT/PACKAGE and Durable Intent behavior are unchanged.

Implementation/policy hashes change with diagnostics. The consumed R6 TOOL approval,
request UUID and marker must never be reused. Any later live trial requires new exact
model/runtime/input/implementation/policy/output/expiry hashes and explicit TOOL
approval. This phase creates no live execution review or grant.
