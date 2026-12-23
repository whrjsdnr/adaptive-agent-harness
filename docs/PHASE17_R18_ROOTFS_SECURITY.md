# Phase 17-R18 — ARM64 RootFS security closure

This phase extends R17 file placement and the existing Controller, Audit and QEMU
child path. It does not execute ARM64 code or activate a session while preparing
reviews. Historical X86 acceptance remains evidence for its accepted revision.

## Exact permission projection

`derive_unprivileged_plan` preserves the original plan and source bytes. It derives
separate guest and staging manifests: only setuid/setgid bits (06000) are removed,
with every original changed row retained. Staging uses an explicitly nonroot host
UID/GID. Guest numeric owners remain in the guest manifest. Validation reconstructs
the original manifest and checks its hash; unauthorized mode, byte, owner or path
changes fail closed. The original materializer still refuses privileged bits.

The real Base scope contains 11 account/mount utility files and `var/mail`, not
12 executable files. Exact path/SHA/Mode/UID/GID/header evidence is generated in
`privileged-permission-analysis.json`. Header inspection verifies the source tar
without extracting it or setting any capability xattr. Directory rows have no file
SHA. A source archive header is not evidence of an actual host inode/link count.

None of these 12 paths is a required native graph root or an approved MOG2 command.
Indirect invocation and the effect of removing privileges remain UNKNOWN until
runtime verification. This is a proposed exact derived configuration, not a
claim that arbitrary software can run without these privileges.

## Staging and guest ownership

`materialize_rootfs` continues to use exact tool approval, NOFOLLOW parent FDs,
source SHA checks, byte limits and link-last placement. It verifies unexpected
file capabilities as well as bytes, modes, owners and links. It never chowns.

`write_guest_layer` requires its own exact tool subject under the same review.
It writes a fresh inert tar next to the owned staging tree, with deterministic
mtime and the exact guest UID/GID/Mode/link metadata. Per-file stream hashes and
pre/post tree verification protect against replacement while writing. No file
capabilities, device nodes, maintainer scripts or host chown are copied. Partial
output is preserved on failure. This does not import/build a Docker image or
prove guest ownership on a mounted filesystem.

For a security-projected plan, `invoke_rootfs_tool` requires the exact environment,
Pydantic review/approval binding and guest-layer grant. It derives the content gate
from the existing scanner; callers cannot replace that gate with a no-op. It
reserves a single existing RootFS attempt covering placement and inert layer
creation and uses the existing Audit Writer, immutable Receipt and Ledger.
The result explicitly distinguishes staging ownership from guest runtime proof.

## Existing runtime integration

The existing `run_vision_integrated_review` uses `verify_created_runtime` for real
Docker inspect observations: CPU2, exact RAM/swap, PID128, network none, nonroot,
read-only RootFS and exact read-only bind inventory. ARM64 additionally checks
cap-drop ALL, no added capabilities, no-new-privileges and exact tmpfs inventory.
The guest independently parses kernel mountinfo and requires `/work` rw/noexec/
nosuid/nodev and native packages/RootFS/emulator/libraries read-only, with no
noexec on native executable paths. Configured arguments alone never set READY.

QEMU argv generation, exact QEMU/Python/Loader file checks, MeasuredChild, wait4,
Scheduler SIGTERM and Cleanup remain the existing paths. No global binfmt change
or implicit native ARM64 subprocess is introduced. Probe and original MOG2 are
not dispatched before their existing gates pass.

## Remaining approval and execution gates

Pydantic11, RPATH14 and the Debian signed snapshot are rebound to the new guest
fingerprint, staging plan, numeric owners and mount contract. Approvals remain
absent. Valid-Until absence stays freshness UNKNOWN; Managed policy is unchanged.
The Pydantic gate recomputes both the environment and full mount-definition hash;
changing a mount while retaining the former environment string is rejected.

The review remains BLOCKED_NOT_REQUESTED until the layer/image/support artifacts,
image ID, actual source identities, mounted permissions, content/RPATH/freshness
approvals and exact session/dispatcher commands are bound. RootFS stage adapter
and QEMU runtime runner must not be treated as one activated CLI/session simply
because both are implemented. A future executable review must explicitly bind
that transition and immutable image. Preparation records commands as candidates,
not executable approval. No current review can be activated by toggling a status.

Offline tests use inert synthetic files, tar headers, mocked kernel observations
and SQLite fixtures. No actual ARM64 RootFS, layer or image is created during this
phase. ARM64 Native ABI and MOG2 E2E remain unverified. Phase6A BLOCKED/INCONCLUSIVE
and optimization HOLD are unchanged.
