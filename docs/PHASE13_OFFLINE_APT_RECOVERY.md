# Phase 13 — Offline APT recovery

## Evidence and decision

The preceding install failed with APT 2.8.3 exit 100: `Internal Error, Pathname to install is not absolute 'libdouble-conversion3_3.3.0-1build1_amd64.deb'`. The preserved argv supplies absolute paths for all 645 DEBs. The error therefore does not establish a relative-path invocation. The solver had already proposed 631 new packages and 14 upgrades. No unpack/configure progress appears in the captured output; partial installation remains UNKNOWN because the old executor removed the container without exporting its dpkg status.

An isolated host APT 2.8.3 archive-resolution probe using the frozen image status, absolute local DEBs, `--download-only --no-download`, and no sources returned 0. It never installed packages and did not reproduce the original archive-install failure. The precise internal APT cause remains UNKNOWN. Volatile local-file/cache handling and `_apt` access through the old private staging directory remain hypotheses, not established root causes.

| Approach | Safety and reproducibility | Reuse | Decision |
|---|---|---|---|
| A: correct absolute-file APT invocation/cache | Original argv was already absolute. Further cache/path changes need real verification and retain the volatile-index path. | High | Alternative; insufficient evidence for a one-line fix |
| B: signed local repository, exact versions | APT resolves an ordinary authenticated index; package bytes, index, public key and installation plan are bound to the new review. No external sources. | Existing APT solver, 645 DEBs, source overlays, IntegrationApproval and bounded Docker executor | Selected |
| C: dpkg followed by offline dependency resolution | Explicit payloads, but unpack/configure ordering, Pre-Depends and partial-state recovery require more machinery. | Existing DEBs | Fallback only |

This choice removes dependence on APT's direct-DEB installation path; simulation does not prove the live failure fixed.

## Repository contract

`contracts/apt_repository.py` defines frozen Pydantic locks. `porting/apt_repository.py` copies and rehashes each regular, single-link DEB, parses its control identity without executing maintainer scripts, generates `Packages` and deterministic `Packages.gz`, and signs a Release with an ephemeral local Ed25519 key. The temporary private key and its dedicated agent are removed. Only the public key is retained.

The local signature authenticates the derived index. It is not an upstream provenance claim. Previously verified upstream package SHA-256 locks remain the source trust evidence. The fresh review pins the public key, signature, index, manifest and payload identities together. No `trusted=yes`, unauthenticated install, insecure repository or signature bypass is used. Release validity and the review expiry are bounded; expired material requires a new review, not modification of an old one.

Index verification checks the exact package set, version, architecture, canonical `pool/<sha256>.deb` filenames, sizes and SHA-256. Release/index/compressed-index/signature/fingerprint consistency, extra payloads, symlinks and hardlinks are checked. Original files are untouched. Only fresh container copies receive directories 0755/files 0644 so `_apt` can read them.

APT configuration isolates sources, configuration fragments/hooks, lists, cache and logs. Only signed `file://` repository access is configured. The approved future Docker invocation additionally enforces `--network none`. Exact `package=version` arguments, `--no-remove`, and a mandatory simulation checked against all 645 locked package/version pairs precede installation. Local file acquisition is allowed to copy authenticated archives into the isolated cache; `--no-download` is deliberately absent from this repository-based path. No remote acquisition is authorized.

## Offline evidence

Evidence root: `artifacts/phase13-offline-apt-recovery-20261021`.

- All 645 payloads, total 388,642,742 bytes, were rehashed and actual control identities parsed.
- Real GPG signing/verification and signed file-index update succeeded.
- Host APT 2.8.3 simulation used an unchanged copy of the immutable OCI image's dpkg status, not host installed packages. It selected exactly 645 locked versions, without removals.
- The simulation does not run maintainer scripts or validate installed symlink targets, ABI or PX4 compilation.
- Unit tests mock external process boundaries; the real 645-file/signature/APT checks are recorded separately in artifacts.

## Prepared install/build lifecycle

New prepared scripts reuse the previous source fingerprint, immutable base image, local Micro-CDR/OpticalFlow overlays, CMake targets, ROS message build, IntegrationApproval and one-time SQLite action ledger. Previous scripts, grants and execution markers are not modified or reused.

The guest records before/after dpkg status and package lists, APT/dpkg logs, per-stage exit codes and failure receipt, including failures before CMake. The parent exports and hashes guest evidence before removing the owned, stopped container. Missing evidence is explicit UNKNOWN/failure, not success. Parent preflight failures produce their own exclusive receipt without consuming an execution marker. Sampling starts before container attach/start; absent samples remain UNKNOWN. Collection code is exercised with inert functions and mocked command failures, not a real install.

The proposed scope is one installation and one build in one owned container, CPU 2/cpuset 0,1, RAM 3 GiB, swap 0, PID 128, network none, total 1,800 seconds. Preflight is capped at 180 seconds; guest work at 1,580; the parent reserves 40 seconds for evidence plus 5 seconds for cleanup within the finite total. Cleanup is capped at 5 seconds. SITL, Gazebo, DDS and telemetry execution remain forbidden. Writable root and UID 0 apply only inside this dedicated package-install/build container; Managed Agent Runtime policies are unchanged.

Fresh exact user approval of `review-final-v2/install-build-approval-request.json` is required before invoking the prepared executor. `REQUESTED_NOT_GRANTED` is not authority. Installation, CMake, build, ABI validation and Docker cleanup remain live-unverified in this task. Phase 6A remains BLOCKED / INCONCLUSIVE.
