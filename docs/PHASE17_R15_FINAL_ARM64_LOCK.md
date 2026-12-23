# Phase 17-R15: ARM64 final dependency binding

R15 reuses the R14B system static lock and R8 Python archives. It does not install,
download, mount or execute target packages. Run the offline preparation from the
repository root with the project interpreter:

```bash
.venv/bin/python -m scripts.prepare_arm64_final_lock artifacts/<new-output>
```

The existing Porting Manager and dependency resolver remain authoritative for
version selection. Pydantic's verified METADATA can be bound independently of its
blocked `networks.py` module: the additional binding contains only METADATA bytes,
explicitly grants no runtime reuse, and leaves the full-wheel content rejection
intact. AST docstring evidence supports an exact content review; it is not operator
approval. Historical x86 approvals never authorize the ARM64 environment.

The combined file manifest describes future RootFS destinations, not materialized
mounts. Six source ZIPs retain package-specific provenance under
`/usr/local/share/aah/provenance/<package>/`; the sole FontTools man page maps to
`/usr/local/share/man/man1/ttx.1`. Source archives are unchanged. Duplicate files,
file/directory collisions, escaping paths and unknown Wheel data relocation fail.
Native modules stay in the dedicated read-only package mount. System libraries
must preserve their original RootFS paths; flattening changes LLVM's `$ORIGIN`.

Final acceptance requires independent evidence for content approval, signed
metadata freshness acceptance, actual mount identity/permissions, a verified
system RootFS overlay, Python resolution and runtime RPATH approval. `UNKNOWN`
cannot satisfy a gate. Missing `Valid-Until` remains UNKNOWN even with a valid
signature. Passing static gates cannot grant execution authority or ABI success.

Until these conditions are met, `execution-approval-request.json` stays
`BLOCKED_NOT_REQUESTED`, with no commands or live session. A subsequent executable
review must seal actual payload/support/QEMU/rootfs sources, exact image identity,
mount/inode/UID/GID, implementation and command hashes, expiration and resources.
It must reuse the existing integrated runner and explicit QEMU child path, with no
host-wide binfmt changes. The proposed probe/Agent budgets are not execution rights.

Preserve prior X86_CORE_ACCEPTED evidence, immutable COMPLETE/HALTED sessions,
Phase 6A BLOCKED/INCONCLUSIVE and optimization HOLD.
