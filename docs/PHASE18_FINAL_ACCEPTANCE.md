# Phase18 — Final integration acceptance

ARM64 porting and x86 core acceptance are independent. Native ARM64 artifact and
metadata success is not required to accept a bounded x86 platform, and does not
supply ARM64 Runtime or device execution evidence.

Acceptance is evaluated by evidence scope, not by status names alone:

- Hardware Profile, requirement binding, six-dimensional Compatibility decisions,
  mismatch rejection, static Harness/manifest/Lock integrity: current offline
  contract tests and read-only original-Agent onboarding.
- Standalone Runtime, Scheduler active Stop, and container lifecycle on the new
  baseline: new exact-SHA approved execution evidence. Historical or inert
  process fixtures cannot be promoted to current-revision Live acceptance.
- Camera E2E and Benchmark: the user-selected immutable historical Camera and
  22-run ABBA/Bootstrap evidence can be accepted for their original configurations
  after hashes, receipts, outputs, ledger/audit and independent SQLite restoration
  are checked. They are not new Camera runs or current-host performance claims.

`scripts.phase18_acceptance` performs only offline onboarding, receipt/report hash
binding, intake validation and scoped acceptance aggregation. It reuses existing
Analyzer, PortingManager, HardwareRegistration, Harness verification, Resolver,
workflow and SQLite APIs. It never activates a Live session. A valid input template
or PASS from a unit fixture is not a measured hardware fit. Missing model hashes,
invalid quantities and missing fields are rejected or kept incomplete. An explicit
empty model list means no model artifact is declared, not a missing file download.

Six current real-Agent fit dimensions may remain UNKNOWN when minimum operational
requirements are undeclared. Acceptance of the decision engine means its handling
of known, unknown and incompatible inputs is tested; it does not mean those six
unknown dimensions became PASS. Actual drone specifications remain unspecified.

The Phase18 Live dossier reuses the existing integrated Standalone review and
mid-processing Stop preparers, controllers and session policies. They are distinct
fresh bounded sessions and exact child review SHAs, collected in one review bundle.
Bundle preparation is not execution authority. It excludes Benchmark reruns,
Camera/Gazebo, ARM64/DEBs, downloads, installs and image builds. Preserved immutable
runtime/payload files are reused; only current support staging is newly sealed.
The child's normal manifest, content11, ownership, resource, expiry, Audit and
Cleanup checks remain required. No old COMPLETE/HALTED budget is reopened.

Fresh Standalone reviews opt into `sealed_execution=True` in the existing
preparer. This seals the already tested measured-child guest, writable-work
accounting (excluding the separate read-only input), `/work` child working
directory, cleanup and the exact retained-image/private-library search paths.
The original Agent and runtime payload remain unchanged. The dispatcher accepts
`AAH_STANDALONE_REVIEW_PATH`, `AAH_STANDALONE_REVIEW_SHA256` and
`AAH_STANDALONE_AUTHORIZATION`; explicit child grants, content11 approval and
payload/environment binding are mandatory before host preflight or session open.
This context rejects legacy runtime source patching via `AAH_CWD_RECOVERY`.
Changed support, commands or implementation require a newly approved exact SHA;
approval of the previous dossier never activates the corrected dossier.

A source baseline is HEAD plus a SHA-bound dirty-worktree manifest. It is not a
new Git commit, release installation or deployed version. Any change invalidates
the applicable review/baseline binding and requires appropriate revalidation.

Phase6A BLOCKED/INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD remain separate.
