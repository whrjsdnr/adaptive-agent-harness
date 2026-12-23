# Phase17-R14 — ARM64 system DEB and Runtime closure

Phase18 X86_CORE_ACCEPTED is preserved for its exact accepted source baseline.
R14 source development is not a new x86 Live acceptance or an ARM64 success.

The existing R13 authenticated Debian trixie/main ARM64 index pins 41 archives:
37 arm64 and four Architecture: all, 44,707,596 bytes. R14 rechecks the local
InRelease signature, compressed/decoded index digests, exact package pins and
independent Receipt/Audit restore. Valid-Until is absent: freshness remains
UNKNOWN_NO_SIGNED_EXPIRY and freshness_accepted=false. A proposed exact-SHA
acquisition approval covers only those historical authenticated artifacts for
static inspection, not current security freshness or Runtime installation.

`scripts.arm64_system_debs` adapts the existing metadata session controller,
HTTPS transport, reservation ledger, PersistentAttemptAudit, host resource
sampler, Drain/Checkpoint and separate-process read-only restore. No parallel
execution framework is introduced. Requests are sequential, retry/redirect zero,
41 requests and 44,707,596 bytes maximum. Failed requests count. An exclusive
session directory rejects old COMPLETE/HALTED reuse. Every original partial
artifact is preserved, with a quarantine marker on failed static inspection.
Protection is unchanged conservative DEV_TEST sampling: minimum available3GiB,
full PSI above10%, Swap growth256MiB, OOM unknown/increased, free disk below4GiB
or deadline/expiry failure stops. Sampling occurs on network reads and static
stream reads, not a claim of continuous asynchronous CPU/memory monitoring.

The existing bounded DEB/ar/tar/ELF parsers read inert archives without installing
packages, executing scripts or extracting a RootFS. Per-archive expanded content
is bounded512MiB, combined file payload1GiB; regular files are SHA256 inventoried.
Control identity and Depends/Pre-Depends/Conflicts/Breaks must match signed pins.
Path escapes, duplicate paths, special/whiteout files, unsafe permissions and
wrong architecture are rejected. Existing default content policy remains active.
OpenCV/Pillow RPATH exceptions cannot authorize a system DEB. System DEB readers
retain a bounded64MiB inspection prefix; dynamic fields that still cannot be
parsed fail closed. Other archive readers retain their4MiB default. This corrects
the initial LLVM string-table truncation that concealed RUNPATH beyond4MiB.
Supplementary static inspection found LLVM RUNPATH `$ORIGIN/../lib`; it requires
its own exact approval. The initial completed acquisition receipt is preserved,
and append-only post-inspection evidence records a protective HALT. The41-file
collection is not policy-verified while LLVM remains blocked. Full symbol
requirements remain UNKNOWN, never ABI PASS. File overlays
reject replacement and alias traversal; identical shared files are recorded.
An APT relation check over actual Control records retains the pinned Base87.

One integrated dossier contains the executable acquisition/static stage and an
explicit BLOCKED_NOT_REQUESTED Runtime stage. The latter is not granted by
approving acquisition. Actual per-file SHA/SONAME/symbol/link/collision evidence,
assembled payload and Mount/image hashes, ARM64-specific Pydantic11 and RPATH
environment approvals, and freshness handling must be fixed before an executable
Runtime review. QEMU child execution already uses the existing manager/controller
and explicit emulator; global binfmt, host APT and user Docker resources remain
untouched. Proposed later limits are ABI10/Agent5, concurrency1, CPU2/RAM3GiB/
PID128/Network none, /work noexec and native read-only paths. No actual Runtime
permission is created while required evidence is missing.

Offline fixtures test archive integrity, paths, links, permissions, native ABI
headers, content, exact grants, first-failure counting, quarantine and independent
Audit restoration. Fixture completion is not an acquired DEB or ARM64 execution.
Phase6A BLOCKED/INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD remain unchanged.

R14B reuses all41 held archives without a network path. Its separate LLVM subject
pins the DEB/ELF hashes, exact RUNPATH, complete virtual inventory fingerprint,
root-owned safe ancestors, the single direct package symlink and11 unambiguous
SONAME suppliers. The normalized `usr/lib/lib` search directory must remain
absent in that exact inventory; no actual Mount is authorized. OpenCV/Pillow
exceptions and the global default policy are unchanged. A proposed exception is
not applied while preparing it. The new static adapter requires three external
exact-review grants, fresh reservation/Audit/Receipt, a single bounded validation
attempt, zero network/install/guest execution, and independent read-only restore.

Host readelf inspection uses anonymous inert files, bounded output and explicit
timeout/reaping. Symbol requirements are matched to their declared version-index
provider; unversioned imports use only the consumer's transitive candidate graph.
Optional unresolved weak imports are reported separately. Symbol-table matches
are static candidates, not executed relocations or Loader search-order/ABI proof.
The combined Runtime lock still requires ARM64 content/freshness/Mount bindings.

The approved R14B static attempt halted before its first DEB when host memory
full PSI reached19.16%, above the unchanged10% threshold. Its attempt and Audit
remain immutable; no LLVM exception was applied. Offline recovery adds a host
check immediately before the local signature/index recheck, in addition to the
existing per-DEB/stream checks. A29-second preflight observation gap cannot prove
the cause or duration of pressure. This ordering fix requires a new exact-SHA
review and fresh session; it never reactivates the HALTED attempt or relaxes PSI.
The static runner script is explicitly mandatory in bound_files and its command
fingerprint is checked. The existing managed implementation hash covers src
modules, so it cannot substitute for this separate scripts-level binding.
