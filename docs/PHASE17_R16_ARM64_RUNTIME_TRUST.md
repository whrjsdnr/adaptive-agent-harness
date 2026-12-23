# Phase 17-R16: ARM64 runtime trust closure

R16 binds the R15 Python manifest and the R14B system inventory into one **virtual**
RootFS. It does not install packages, unpack a usable RootFS, create images or run
Docker/QEMU/Agent. Use a fresh artifact path for each offline preparation:

```bash
.venv/bin/python -m scripts.prepare_arm64_runtime_trust artifacts/<new-output>
```

The subject fingerprint includes the source Python/System locks, Base/Loader/QEMU
identities, combined RootFS manifest, mount plan, implementation and the explicit
headless Agent child argv. Pydantic content, signed-snapshot acceptance and runtime
RPATH reviews refer to this same subject. None contains an operator approval.
Changing paths, ownership, resource/command assumptions or source bytes requires
rebinding the review. Existing x86 grants and static RPATH approvals are not grants
for this environment.

Native catalog analysis includes every parsed AArch64 object and separately follows
all Wheel natives plus Python/Loader roots. Unparsed ELF cannot supply a SONAME.
Unrelated Base GUI gaps remain visible outside the headless MOG2 closure. Catalog
hits, predicted direct search paths and symbol evidence do not simulate ld.so
inheritance, relocation or import behavior.

The existing credential context analyzer supplies exact character/UTF-8 evidence;
R16 additionally checks that the matches fall inside string tokens. Docstring
context does not authorize a credential exception. The default scanner and exact
CredentialContentApproval environment checks remain unchanged.

Source binding deliberately ignores atime, which may change on a read. It retains
SHA-256, device/inode, size, mtime/ctime, owner/group, mode and link-count race checks.
Both original Agent files and the existing Harness copy are verified read-only.

The proposed storage plan retains the existing sealed AVI and 64MiB data ceiling:
39,816,232 input bytes + 16MiB `/work` noexec tmpfs + 8MiB capture. Output is inside
the tmpfs, with a separate 8MiB cap. Immutable runtime archives are not AVI/work
storage. Native packages and QEMU require dedicated read-only executable mounts;
`/opt/aah/system-libs` must remain empty/read-only so original RootFS library paths,
including LLVM's search context, are preserved.

Actual source inodes, a materialized RootFS/Support tree, derived image identity
and mount observations are still required by the existing integrated runner.
Until separately authorized staging/image operations and exact policy decisions
are available, the dossier remains BLOCKED_NOT_REQUESTED with no runtime commands
or session. The proposed 8h/10-probe/5-Agent budget is not active authority. Keep
the existing 10% Memory full PSI resource guard and all OOM/Audit/Cleanup stops.

Preserve prior X86_CORE_ACCEPTED evidence, Phase 6A BLOCKED/INCONCLUSIVE and
OPTIMIZATION_VERIFIED HOLD. ARM64 runtime/real-device success remains unverified.
