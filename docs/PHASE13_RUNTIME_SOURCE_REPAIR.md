# Phase 13: runtime source mapping and stopped-container recovery

This change prepares a new generation attempt; it performs no container start,
creation, removal, image assembly, APT installation or ROS build. Phase 6A stays
**BLOCKED / INCONCLUSIVE**. Existing source trees, runtime payload, user maps,
Core, model environments, locks and historical approval/failure evidence remain
unchanged.

## Confirmed failure

The consumed finalization attempt copied the host directory named `payload` to
the logical guest directory `/opt/aah-build/sources/runtime-payload`. Verification
then inferred `/opt/aah-build/sources/payload` from the host basename. A read-only
Docker archive inspection of the stopped container confirmed that all 365 files
in `runtime-payload` match the original content/mode manifest (159,704,126 bytes),
while the basename-derived directory is absent. The original assertion did not
record its loop root; that missing historical detail is not invented.

## One source mapping

`porting/px4_runtime_staging.py` is a standard-library-only guard shared byte for
byte by the host preflight and prepared build guest. The existing typed
`PX4CompilePaths` and readonly `PX4SourceMount` contracts remain authoritative
for the Docker request. A new staging manifest binds, for each source:

- original host `source_root`;
- readonly guest `input_root` from the actual mount contract;
- explicit `staged_source_root`;
- expected file count and canonical inventory SHA-256.

It separately binds new artifact and execution roots. No global path replacement
or inference from the host basename is used. Noncanonical paths, overlapping or
duplicate roots, mount/mapping discrepancies, escaped manifest paths and changed
inventories fail before Docker creation. Existing output directories/markers and
symlinked output ancestors block a duplicate attempt; later mkdir is exclusive.

The guest validates the same manifest before copying. It verifies mounted input
and copied output using identical rows. Regular files require stable identity
before/open/after hashing, one hardlink and exact hash/mode. Internal resolvable
symlinks are permitted; escapes, cycles, special files and identity changes fail.
Directory identity is rechecked. Per-root success or failure evidence records
the exact copy/verification destination and expected inventory. Runtime export
uses the already verified staged payload, not another inferred source path.

These checks are defense in depth, not a claim of an atomic filesystem snapshot
against a privileged adversary. They do not relax Managed Runtime validation.

## Preserved container options

Container `ce7889394534acc3649b15b6ae8437b80921aab887393251a354e4390079826e`
belongs to run `f8df02b2-3652-4ab8-825e-81192669e05e`. At inspection it was exited,
Exit 1, PID 0, correctly labelled and retained until
`2026-10-22T11:22:14.249843Z` (20:22:14 KST). It is not an OCI image. Eligibility
is time-sensitive and checked against identity, ownership label and stopped state;
an expired container is not eligible for reuse. No automatic deletion is scheduled.

**Restart/reuse mode is not selected or executable.** Its fixed entrypoint and
readonly prepared mount refer to the consumed old implementation, and its
existing staging would also fail `sources.mkdir()`. Restarting would not apply
this repair. Copy-in/exec/commit recovery would require a separate implementation,
provenance review and exact authorization. The stopped filesystem is retained as
evidence; its existence alone is not authority to start, modify or delete it.

**New-container mode is the selected review candidate.** It reuses the same
verified installed image and unchanged original sources/payload. It has a new
run ID, artifact/execution roots, marker and SQLite ledger. It does not repeat
APT, Commit, full PX4 compilation or Gazebo plugin compilation. This is simpler
and more reproducible than modifying an old mutable failed container.

## Execution boundary and evidence

The review is under `artifacts/phase13-runtime-source-repair-20261022/review-sealed/`.
It binds source fingerprints, staging manifest, host/guest guards, prepared
runner/driver, image lineage, policy and exact argv. `--validate-only` validates
offline inputs and paths without grants, Docker calls or attempts. No approval
is issued by preparation. Fresh exact operator consent is required for one new
container generation/export attempt: CPU 2, affinity 0/1, RAM 3 GiB/no swap,
PID 128, network none, guest 1,200 seconds, total 1,800 seconds, cleanup 5 seconds,
MemAvailable at least 4 GiB, retries zero.

Official ROMFS data-only target allowlisting, alias/template checks, pinned
px4_msgs Colcon generation, C/C++ type hashes, Python roundtrip, export inventory,
Receipt and SQLite Audit remain the existing finalization workflow. Failure
preserves the first error separately from cleanup errors. Successful export and
hash verification precede removal. Failed export permits only identity-verified
stopped retention to the new approved expiry. Runtime image creation and
PX4/Gazebo/DDS/telemetry execution remain separately gated and unverified.
