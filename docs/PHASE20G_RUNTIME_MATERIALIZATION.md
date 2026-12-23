# Phase20-G — Inert Payload and CPU execution boundary

The existing `porting.vision_packaging` module now plans and materializes an **inert
Wheel tree**, with no pip installer, import, image creation or execution. Original
Wheels and their RECORDs remain unchanged. `plan_wheel_runtime_payload` binds the
full original member set, exact SHA/size/mode, exclusions, environment and scanner.

`materialize_wheel_runtime_payload` requires the caller's authorization of
`wheel_runtime_payload_subject(plan, output)`, binding the exact plan, output and
UID/GID. This low-level callback is **not** a Session authority. A real dispatcher
must first validate the exact approved review, fresh Session, expiry, attempts,
resource protections, Audit and Cleanup contract. No such authority is minted by
planning or by the callback API itself.

The materializer claims a new private directory, streams hashes and original
RECORD validation for kept and excluded members, applies the unchanged content
policy to retained bytes, records read-only file modes and reports progress to a
caller-supplied observer. Failure leaves a private diagnostic partial tree; that
output is never resumed or replaced. The independent verifier checks the exact
entry set, disk hashes, modes, ownership, hardlinks and symlinks.

Exclusion reasons are limited to tests, bytecode and startup hooks. Licenses may
not be excluded. Arbitrary Native feature pruning is not supported. `.data` may
only be retained with the explicit `RETAIN_INERT_ORIGINAL_PATHS` policy; scripts
are not installed, mapped into PATH, or shebang-rewritten. Byte-identical shared
paths require opt-in and identical SHA/size/final mode, retaining every source
Wheel's RECORD validation and package ownership. Other collisions fail closed.
Large non-ELF content is blocked pending review; the default inspection bound is
not relaxed. Existing static certificate approval does not authorize Runtime
Payload installation. No default content/RPATH exception was activated.

`porting.vision_results.collect_integration_snapshot` validates the original
integration JSON output separately from the MOG2 CSV contract. UI-loop frames are
not inference counts. Analyzer errors, incomplete channel analysis and SIGTERM
produce FAILED/PARTIAL/INTERRUPTED outcomes. A valid JSON report still does not
prove real model inference, final Runtime acceptance or measured FPS.

`orchestration.user_incubation.collect_vision_output` accepts the explicit
`INTEGRATION_JSON_V1` contract and checkpoints the result through existing
Receipt/Audit/SQLite storage. The registered source and owned execution directory
are checked. Controller-provided input SHA is labeled separately from bytes
verified by the Collector.

`scripts.vision_standalone_guest.agent` has an opt-in integration branch that
reuses MeasuredChild, SIGTERM forwarding, timeout/storage accounting and child
reaping. The legacy MOG2 branch and its exact CWD recovery anchor are preserved.
This extension does not authorize a new Runtime: the old fixed UID65532 create
command cannot satisfy the new UID1000 proposal without a new exact review.

`scripts.prepare_vision_runtime_materialization` is planning-only. It can reuse
additional Base readelf evidence if exact paths, SHA/size/DT_NEEDED/architecture
match the pinned Base index. Planning and fixture tests never activate Runtime.
The report and complete evidence are under
`artifacts/phase20g-runtime-materialization-20261103/`.
