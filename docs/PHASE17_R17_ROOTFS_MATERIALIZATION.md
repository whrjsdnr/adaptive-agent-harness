# Phase 17-R17 — ARM64 RootFS materialization boundary

R17 adds inert file placement to the existing ARM64 virtual inventory and QEMU
preparation path. No guest execution is performed by importing these modules or
preparing the review. Existing Wheel, ZIP, DEB, Base and QEMU archives remain intact.

## Components

- `Arm64ArchiveSources` streams selected SHA-bound ZIP/OCI/DEB members. It never
  extracts archive paths or runs package scripts. DEB reading reuses the existing
  host `dpkg-deb` parser; it does not install packages.
- `validate_materialization_plan` checks source identity, canonical paths, parent
  directories, guest-rooted links, cycles, kinds, modes and byte limits.
- `materialize_rootfs` requires an exact existing `IntegrationApproval` for the
  plan, caller resource checks and a content-policy callback. Files are created
  with directory descriptors and `O_NOFOLLOW`; links are created last. Partial
  output is preserved on failure. Host ownership is never changed.
- `verify_materialized_tree` compares every path, byte, mode and link and reports
  ownership differences. A build context owned by the host user is not an
  ownership-verified guest filesystem.
- `invoke_rootfs_tool` binds the plan/current implementation/review to the
  existing Session reservation, Audit writer, immutable Receipt and Ledger.
  Failures spend attempts and HALT the new session. It does not open a session
  or dispatch Docker/QEMU. The caller must validate all SESSION_OPEN grants.
- Opt-in `Arm64RootfsSessionPolicy` and `Arm64RootfsAuthority` use separate
  rootfs/probe/agent budgets of 3/10/5. The old standalone policy and its 3/3
  budget remain unchanged. Probe requires an accepted RootFS result and Agent
  requires an accepted probe from the same revision. No revision recovery is
  implicitly authorized.

## Exact source handling

The R16 virtual inventory has 10,620 paths: 8,810 regular files, 1,207 directories
and 603 links. R17 streams the 8,810 regular paths from 64 existing archives,
645,251,000 logical bytes, without creating the real RootFS. OCI whiteouts were
already applied by the original virtual layer engine.

The Base's `usr/bin/perl5.40.1` hardlink is represented as an independent regular
copy of `usr/bin/perl`, with identical SHA/size. This normalization is explicit
in the new plan and never edits the original archive or inventory.

Twelve Base paths retain setuid/setgid metadata. The ordinary host placement
function rejects these before creating output. An approved isolated image
assembly with an observed `nosuid` staging boundary and guest owner attestation
is required. Clearing these bits silently or applying host-user setuid copies
would not reproduce the reviewed filesystem.

## Trust and runtime limits

Content11, RPATH14 and Debian freshness reviews are rebound to the new plan and
environment, with approvals absent. No x86 or static RPATH grant becomes an
ARM64 dynamic-loader grant. Valid-Until absence remains freshness UNKNOWN.

The 42 unresolved direct loader-search edges include exact consumer/provider
SHA, AArch64 ELF metadata, DT_NEEDED and RPATH/RUNPATH. Catalog providers do not
prove inherited search order, symbol binding or runtime import success. The
full Base's optional Tk dependencies remain outside the headless MOG2 scope.

The existing QEMU child/controller/Stop path is reused after actual staging,
image/source/UID/inode and read-only/noexec observations, exact content grants,
policy acceptance and command binding. The existing CLI does not yet dispatch
the new placement tool. Its content/resource callbacks must be bound to that
controller before a review can become executable. No second runner is supplied.

The generated `execution-approval-request.json` remains BLOCKED_NOT_REQUESTED:
no active session, expiry, executable commands or execution authority. It records
proposed 8h/3 RootFS/10 probe/5 Agent limits, CPU2/RAM3GiB/PID128/network-none and
one concurrent execution. A complete, newly hashed executable review is required
before actual placement, image construction, QEMU or Agent execution.

Historical X86_CORE_ACCEPTED is preserved for its accepted revision. Phase6A
BLOCKED/INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD remain unchanged.
