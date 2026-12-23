# Phase20-F — Generalized adaptation boundary

`PortingManager.assess_agent_adaptation` composes the existing Analyzer outputs,
Compatibility Engine, hardware planner, environment Resolver and Harness Generator.
It returns `AgentAdaptationAssessment`; it does not install packages or start an Agent.
The same path is exercised against the real drone, existing MOG2 source, and the
existing lightweight Python fixture by `scripts/prepare_generalized_adaptation.py`.

## Reusable Backend changes

- `porting.dependencies`: canonical package aliases, semantic metadata comparison,
  version constraints and marker expressions. Conflicting aliases and inconsistent
  metadata fail closed. Semantic equivalence never replaces Artifact SHA validation.
- `porting.oci_rootfs`: exact SONAME/provider and per-library version reconciliation,
  bounded static readelf diagnostics, and shared-object filename classification.
  ELF magic remains authoritative. A catalog match is not Loader search resolution.
- `porting.wheel_policy`: credential-context classification distinguishes AST
  docstrings from other source text without granting a content-policy exception.
- `porting.agent_diagnosis`: source/target/environment-bound blocker composition.
  Inputs carry provenance; proposed feature subsets remain manual candidates.
- Existing `inspect_dependencies` Chat tool exposes this assessment. Harness and
  execution-preparation intents include that tool. No shell tool or execution
  authority was added. Planning policy hashes include the relevant Backend modules.

## Inputs and trust

Provide the analyzed Agent, target, explicit marker/tag context, original distribution
metadata and optional artifact/runtime evidence. The supplied source and target
fingerprints must agree. An omitted report means missing evidence, not a verified
package. Debian dependencies are not substitutes for upstream `Requires-Dist`.
The assessment's execution, Runtime and final-Lock verification fields remain false.

`scripts/drone_wheel_review.py` and `scripts/prepare_vision_runtime_closure.py`
delegate their existing helpers to the Backend. Their historical approvals do not
authorize changed code. Exact policy/implementation changes invalidate old reviews.

## Scope of the three-Agent check

Run the offline driver with its `--help` options into a **new** output directory.
It verifies the pinned Phase20-E evidence before reusing metadata and native fields;
it never imports Agent source or recreates Wheels. Source/candidate selection is
`MANUAL_CONFIGURATION`; Backend processing is `AAH_AUTOMATED`. The implementation
and recovery work are `CODEX_ASSISTED`.

All three generated specifications are `REVIEW_REQUIRED`. Metadata satisfiability,
structured specification generation and blocked execution are independently tested.
This is not a portable Runtime or full-feature Qt dependency proof. The 164-consumer
headless candidate is manually selected and still lacks Loader/search/dlopen proof.

## Chat, TUI and actual execution

The existing terminal-only UI and Task Tree remain in use. A static Chat tool test
may checkpoint evidence and show blocked successors. It cannot authorize installation
or execution. The default Chat context does not automatically import the pinned
48-Wheel evidence used by the explicit three-Agent driver.

Payload materialization, content/RPATH exceptions, a derived Runtime image, mount
enforcement, model inference, Collector validation and resource cleanup need an
executable contract and fresh exact-SHA approval. An incomplete review remains
`BLOCKED_NOT_REQUESTED`, with no commands, grants or active session.

Evidence: `artifacts/phase20f-generalized-adaptation-20261103/reports/final-report.md`.
Historical X86 acceptance stays bound to its original Revision. ARM64 remains
DEFERRED; Phase6A remains BLOCKED/INCONCLUSIVE; optimization remains HOLD.
