# Phase 9F-D-R3 — Trusted personal installation policy

The policy is a review contract, not a new installer or runtime. It reuses the R2
exact seven-Wheel pin set and CLI checks, with fixed Python 3.12.14 interpreter,
runtime/library manifests, uv binary, image, implementation, environment, output
and CLI-check fingerprints. Pydantic validates immutable budgets (CPU 1, RAM
512MiB, PID 16, 180 seconds), UID 10001, network none, readonly input/root, capability
removal and no-new-privileges. No Agent execution or persistent activation is granted.

`validate_personal_review` compares an externally reviewed policy digest and expected
scope against the pinned release/runtime/tool authority. It rejects changed Wheels,
Runtime, tools, implementation, output, environment, CLI checks and expired or partial
risk references. It always returns unresolved execution/credential gates: a valid
policy is never an approval. The existing executor still performs its original
approval, expiry, input-byte, resource, namespace, one-attempt and cleanup checks.
The new contract is not accepted in place of OfflineInstallationApproval.

## Namespace decision

Default DISTINCT_REQUIRED is retained. SHARED_RISK_REVIEW_ONLY documents a possible
limited exception requiring separately authenticated risk acceptance, exact inputs,
new approval and dedicated executor integration. It is not an activated execution
branch. Even a syntactically valid risk reference does not disable the R2 namespace
gate. Generic installation and external Agent Runtime cannot use this policy.
The current environment lacks distinct-namespace evidence, so installation stays
BLOCKED_NOT_EXECUTABLE. No historical build exception is transferred.

## Credential review

All 11 pydantic/networks.py matches are URL userinfo-shaped documentation examples,
located in AST docstrings rather than executable credential expressions. Their owner
names, lines, offsets, rule and match hashes are recorded without raw strings. The
Wheel/member/scanner fingerprints remain identical. Documentation context suggests
false positives but does not establish all values synthetic; reflective consumption
cannot be ruled out. UNKNOWN remains and no exception is issued.

The blocked exception candidate binds the exact Wheel/member/scanner, Python Runtime,
installation environment and policy. It has a review-request ID/deadline only;
approval ID/expiry are null. A future actual exception must use existing exact
CredentialContentReview/Approval validation and requires sufficient classification
evidence plus explicit approval. Global credential scanning remains unchanged.

## CLI and verification

Existing R2 execution integration remains default-off and plan-hash bound. The same
sandbox checks distribution metadata/import, console entrypoint and three help
commands; failure, timeout, excessive output or state mutation fails installation.
No package, Docker, Agent or external API was executed in this phase. Offline tests
cover exact scope, tampering, risk references, budgets, existing CLI/installer and
uv_build/Hatchling regressions. Existing records and product Wheel are unchanged.

Artifacts are under `artifacts/phase9f-d-r3-policy-20261019/`. Policy review is
implemented/offline tested; actual installation remains BLOCKED. Phase 6A remains
BLOCKED / INCONCLUSIVE. No INSTALLED_CLI_VERIFIED claim is made.
