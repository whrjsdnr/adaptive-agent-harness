# Phase20-H — Exact inert retention and approved materialization

This phase adds an inert-only policy gate and a dedicated one-attempt Wheel
materialization session. It does not authorize package installation, foreign ELF
loading, model inference, image creation, Runtime mounts, or network access.

`InertPayloadContentGate` accepts an existing `IntegrationApproval` for the exact
content contract hash and master review SHA. It binds each file's distribution,
version, original Wheel SHA, member path/SHA/size/mode, scanner, plan and environment.
Public CA structure is inspected without asserting certificate-chain trust. A
retention approval never becomes a Runtime credential/RPATH approval. Ordinary
packaging without this gate retains the default rejection rules.

The default sample remains 4MiB. Only exact reviewed members may use the bounded
16MiB retention buffer; all source bytes and original RECORD hashes are streamed
and verified. Intermediate directories are explicitly created as private 0700;
`mkdir(parents=True)` is not used to assume intermediate permissions. File and
directory fsyncs precede successful tool settlement.

`WheelPayloadSessionPolicy`/`WheelPayloadAuthority` reuse the existing append-only
Vision/Simulation Authority. They have no image and expose only one materialization
phase. They cannot be used as Agent or QEMU authorities. The tool adapter reuses
PersistentAttemptAudit, immutable receipts, independent disk verification and
HALT settlement, preserving failed outputs without restart.

`run_wheel_payload_materialization` validates the master SHA, source/scripts/tool
Python, environment/plan/content hashes, exact four grants, owner, fixed commands,
expiry and resources before dispatch. The four grants are SESSION_OPEN, placement
INVOKE_TOOL, inert-content INVOKE_TOOL and TERMINATE_AGENT. REQUESTED templates
are never execution authority.

The existing R19 independent Observer, prestarted Restorer, RootfsGuard and limits
are reused. All helpers start before NPROC=128; no post-limit fork or Python socket
operation is allowed. CPU affinity covers two cores, AS is 3GiB **per helper**, and
host pressure/OOM/Swap/observation safeguards remain unchanged. This is helper
RLIMIT/affinity enforcement, not a cgroup aggregate quota or Runtime isolation.
The 3-second observation gap and 10% full-PSI upper limit remain in force.

A single fresh private execution directory claims the attempt. Independent SQLite,
Audit/Ledger and file restoration must pass before COMPLETE. Existing directories,
HALTED/COMPLETE sessions, changed hashes and expired grants cannot be reused.
The Runtime RootFS/native RO, /work noexec, input RO and output RW mounts remain
future contracts. No actual mount or Loader success is inferred from copying data.

Planning-only command:

```
.venv/bin/python -m scripts.prepare_wheel_payload_policy_review artifacts/<new-review-directory>
```

The generated command template requires a fresh exact-SHA human approval and an
external authorization file. Do not generate APPROVED grants from a planning
request. Offline synthetic process tests use the existing explicit
`--run-rootfs-observer-fixture` option and a new project-owned `--basetemp`.
They never reference real Wheel/Agent input as executable code.

Final evidence: `artifacts/phase20h-runtime-policy-20261103/reports/final-report.md`.
Historical X86 acceptance remains bound to its original Revision; ARM64 remains
DEFERRED, Phase6A BLOCKED/INCONCLUSIVE and optimization HOLD.

Read-only recovery diagnostics use `inspect_wheel_runtime_payload(plan, observe=...)`
in the existing packaging backend. The inspector and Materializer share plan and
outer RECORD validation. Nested vendored RECORD files are authenticated as ordinary
members by the outer RECORD. Every source member, including excluded tests and
startup hooks, is streamed and checked against its SHA, size, ZIP mode and RECORD.
No output tree is created and no supplied package is imported. Default content
rejections remain blockers; comparison with proposed pins cannot authorize them.
ELF header observations are static evidence, not Loader or ABI execution success.

Plan reconstruction reports bounded member checkpoints to the existing caller
watchdog. This does not change plan hashes, relax the three-second observation
limit, or create authority. Source diagnosis and one-attempt Live placement remain
separate. Recovery evidence is kept under
`artifacts/phase20h-materialization-recovery-20261103/`; prior HALTED receipts and
partial trees remain immutable. A changed implementation still requires a new
exact-SHA approval before a fresh isolated output can be materialized.
The existing review preparer runs this source inspection before generating exact
content candidates and binds `source-preflight.json` by SHA in the reviewed scope.
The executor checks its plan/member count, inert flags and exact content blocker
set against the content contract. This evidence neither activates exceptions nor
replaces the actual placement and independent disk verification.

R5 recovery is opt-in through `--resume-source`, `--checkpoint-every` and
`--supervised` on the same preparer. It inventories an ended source session as
read-only data, pins its ledger/files/process identities, and refuses live source
owners. Complete files are streamed as verified **copies** into a new output;
private incomplete files are rebuilt from the original Wheel. No source file is
linked, repaired, chmodded or deleted. Generic private-source rules remain intact;
the dedicated artifact reader is NOFOLLOW and only used for manifest-bound bytes.
Fresh exact content approval is required in the new environment even for reused
certificate files.

New files are hashed/content-checked in a private staging sibling, fsynced with
their final mode, then published with the existing Linux no-replace atomic rename
primitive. Checkpoints have a chained completed-file journal and immutable fsync
ACKs every bounded number of files. They are progress hints, not full payload
verification. A future run rehashes actual files regardless of checkpoint claims.
Temporary/incomplete tails are preserved and never reported as completed data.
Independent restoration verifies both full payload bytes and final checkpoint
bindings before COMPLETE. Existing one-attempt authorities are never reopened.

The opt-in supervisor reuses MeasuredChild/wait4 and owned-process cleanup. It
claims a unique supervision directory, records actual child return codes including
SIGKILL, checks attested helpers, and issues no approvals/retries. Its already
running process plus three bootstrapped roles are disclosed explicitly. Known-role
sampled RSS is guarded at 3GiB; 3GiB AS is applied per process. This is not a cgroup
aggregate hard limit. Failure evidence distinguishes received Python signals,
observer signal intent, kernel wait status, unwind ACK and verified process exit;
none of these alone attests the historical signal sender.

A five-attempt/eight-hour campaign remains a separate proposed contract. The
current executable adapter retains one attempt and HALT on protection/unknown
termination. No campaign authority or child approval is minted automatically.
Unknown historical termination does not authorize a retry loop. R5 evidence lives
under `artifacts/phase20h-resumable-materialization-20261103/`.
