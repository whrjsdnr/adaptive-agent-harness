# Phase 9F-D-R1 — Installation blocker repair

No installation, product rebuild, Docker, Agent execution, or external request is
performed. Phase 6A remains BLOCKED / INCONCLUSIVE.

## Historical build path versus Runtime path

`trusted_product.RELEASE_OUTPUT` binds one historical release build to its approved
output directory. `secure_build` and `runtime/build_sandbox` call its policy checks;
ordinary CLI help and Agent execution do not use it as a storage location. Removing
this module from the package alone would break these public build paths. Relocating
its authority is a future release change requiring a new manifest and approval.
The existing authority file and previous approvals are preserved byte-for-byte.

The deployment audit now retains this finding separately as HISTORICAL_BUILD_ONLY,
only for the exact reviewed module SHA-256 and top-level RELEASE_OUTPUT assignment.
Any file change or other developer path remains a deployment error. This is a static
classification, not a new execution grant or a blanket path exception. Future source
changes require renewed review. The already-built product Wheel is unchanged.

## Credential evidence

The pydantic 2.13.5 Wheel, networks.py member, scanner fingerprint and all 11 rule-5
matches equal the prior review. All matches lie in AST docstrings (lines 137, 145,
153, 169, 180, 188, 196, 203, 211, 398, 544). This confirms documentation context;
it supplies no new evidence that all values are synthetic. UNKNOWN and default
denial remain. No exception candidate or approval is issued; no values are logged.
A future exact exception requires sufficient additional evidence and explicit
approval tied to Wheel/member/rules/scanner/environment and expiration.

## Installation isolation

Reuse SecureOfflineInstallationExecutor and DockerOfflineInstallationSandbox.
Require network none, readonly input/root, UID 10001, no capabilities, no-new-privileges,
CPU 1, RAM 512MiB, PID 16, total 180 seconds, private bounded output and no home or
Docker socket mounts. Termination must precede owned-candidate cleanup. No existing
venv, SOC or state database may be modified. Venv is not a sandbox.
The default separate User Namespace requirement remains unchanged. No installation
exception is introduced; the product BUILD exception is not transferable. If a
separate installation policy is proposed later, it needs exact reviewed inputs,
implementation, runtime, output, expiry and one-shot approval, with no Agent authority.

## Post-install CLI check adapter

`porting.cli_installation_checks` defines fixed metadata/import and three help commands,
per-command timeout and output bounds, plus validation of returned observations.
No arbitrary shell or caller code is accepted. It does not execute commands and is
not yet wired into the installation driver, whose no-package-import contract remains
unchanged. It is an offline-tested adapter specification, not live CLI verification.
The future driver must validate approval, file/RECORD integrity, interpreter/shebang,
no .pth/site customization, isolated sys.path, unchanged input and state inventory,
and confirmed termination. Metadata observations alone cannot prove isolation.

The new blocked review keeps the seven Wheel pins and references the check plan.
Remaining gates: credential decision, namespace evidence, bounded driver integration,
full runtime/library/output preflight and new installation approval. No executable
approval is issued while these remain unresolved.
