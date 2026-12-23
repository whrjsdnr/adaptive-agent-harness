# Phase17-R8 ARM64 Runtime Closure

R8 resumes R7's twenty-package inventory and nine ARM64 native artifacts. It
extends the existing PortingManager, Resolver, Generator plan, source capture
and exclusive package writer. No Agent, execution framework or policy engine
is recreated. Phase6A remains BLOCKED/INCONCLUSIVE.

Six missing inert pure ZIPs contain 1,298 original files. Source bytes are bound
to existing RECORD or Debian/RootFS inventories. Original RECORDs are retained
as provenance, never rewritten as a fabricated Wheel RECORD. Debian copyright
files and existing licenses are retained. All ZIP members are regular 0444 files;
native/bytecode, traversal, duplicate members, content violations and source hash
mismatch are rejected. Syntax compilation never executes the source.

`verify_pure_runtime_payload(path, expected_manifest_sha256)` verifies the exact
manifest, payload, source inventory and source-to-ZIP path mapping. It rejects
symlink/hardlink substitution and authority changes. The result is static only.
Package data such as pytz/tzdata requires an approved read-only directory layout;
raw zipimport is not assumed to satisfy file-based data access.

`prepare_arm64_runtime_closure.py OUTPUT --resume-from EXISTING` reuses these six
ZIPs without capturing the Archive or building ZIPs again. It checks the pinned
R7 inventories and R6C receipts, rescans existing universal Wheels, feeds verified
payload metadata to the existing static Resolver and emits a new pending lock,
Generator/Porting manifest, Pydantic content review and runtime observations.

BOUND_RUNTIME is the existing static metadata-to-bytes binding contract; it does
not mean a package was imported on ARM64. Explicit payload roots include Debian
six, without inventing upstream Requires-Dist edges for python-dateutil. The
original pandas Wheel stays content BLOCKED; only its approved static projection
is used. OpenCV/Pillow RPATH scope remains static and artifact-specific.

Pydantic 2.13.5 networks.py contains eleven content matches. Exact file/Wheel and
scanner/match hashes are preserved. A runtime module is not silently dropped as
documentation. A new review is not an approval: missing Base/loader/Mount and
environment identity block any ARM64 content reuse exception. Existing x86
approval is not inherited, and the default content policy remains enabled.

Local cached Ubuntu Packages/InRelease files are checked using gpgv and the
Ubuntu archive keyring, matching the signed Packages hash and size. Candidate
qemu-user-static DEBs are amd64 **host emulators**, not ARM64 target libraries.
Their exact URL/hash/size are metadata only; no DEB, emulator binary, package
installation or execution is claimed. Cached metadata is not a latest-version
claim. No network, apt, Docker, QEMU or binfmt registration is invoked.

The existing local OCI proof is amd64 and cannot supply an ARM64 Base/loader.
Uninspectable caches remain UNKNOWN; no Docker daemon inventory is queried.
Without an ARM64 image digest/Python3.12/loader/GLIBC/GLIBCXX, executable QEMU
identity, native Mount and complete content/reuse approvals, a runnable review
cannot be issued. A blocked unified preparation document may pin known hashes
and proposed resources, but must have no grants, runnable commands or activated
session. Only a new exact approved review permits later actual work.

Regression includes exact manifests, source bytes, policy/ABI, paths/links,
license/RECORD retention, metadata edges, signed index mismatch and wrong-host
emulator architecture. Independent processes restore the ZIPs, typed pending
lock and previous SQLite/Receipt/Audit without altering or resuming old sessions.

The packaging 26.3 supplier link is recovered from the pinned historical Phase8F
acquisition review, original PyPI JSON, Receipt and completion audit. Filename,
size, SHA and official URL must match the currently verified Wheel. This recovers
artifact provenance only; the historical execution grant is never transferred.
