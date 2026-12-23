# Phase 13 Ubuntu404 recovery and fixed GStreamer closure

The existing25-package Lock and original failed acquisition remain immutable.
The successor recovery reused15 existing DEBs and downloaded only the missing10
under a new exact CONNECT approval. No installation, compilation, image creation,
PX4/ROS regeneration or Live run occurred.

## HTTP404 evidence and official source search

The original GET of libudev-dev255.4-1ubuntu8.17 returned HTTP404. Its old Receipt
SHA256 remains `69a3dc228c421c39e5e0f484d3296971ae6ed4dcadb790926c404b71377acca5`.
New authenticated metadata checks were performed in order: Noble main, Updates,
Security, then official Snapshot. Current main lists255.4-1ubuntu8; Updates and
Security list255.4-1ubuntu8.18. None lists the required .17 version.

The current HEAD of the original Archive URL returned200, while Security returned404.
The Snapshot HEAD returned200. Therefore **permanent removal from the Archive pool
is not established**. The confirmed failure is the historical GET404; whether its
server-side reason was transient availability, cache state or another issue is UNKNOWN.
HEAD200 alone was not accepted as a package hash or byte-integrity verification.
The reproducibility weakness was use of historical metadata with a mutable current
Archive pool. Recovery selected the authenticated point-in-time source instead.

Official [Ubuntu Snapshot documentation](https://snapshot.ubuntu.com/) defines the
timestamped archive. The selected ID is `20261021T040000Z`; the independently verified
InRelease/Packages record supplies exactly:

| Field | Value |
|---|---|
| Package | libudev-dev |
| Version | 255.4-1ubuntu8.17 |
| Architecture | amd64 |
| Size | 22016bytes |
| SHA256 | `e3fde14b59c81d0ef3b9caa7c627d09b5925a915b280919616cc5909096f7519` |

The actual GET from
`https://snapshot.ubuntu.com/ubuntu/20261021T040000Z/pool/main/s/systemd/libudev-dev_255.4-1ubuntu8.17_amd64.deb`
subsequently passed exact length, SHA256 and DEB control version/architecture checks.
No arbitrary mirror or alternate package version was used.

## Lock, authorization and recovery

The original Lock SHA256 remains
`70ddb17e5a3ba52e58103b528f477c2bf5720220ba5d945aa67a6e928ea5dd67`.
Names, versions, architectures, sizes, dependency fields and hashes are unchanged.
A separate source manifest overrides only the transport URL for libudev-dev. The other
nine newly downloaded packages use the unchanged official Ubuntu Archive URLs and
matching records from currently authenticated metadata. Current and historical
InRelease signatures and index SHA256 values were verified with the Ubuntu keyring.

The previous scope was unexpired but halted1/1 with retries0; it was not resumed.
The successor review SHA256 is
`4a4a9233090f7bc78d3e97e270814a548650950447a4b72b7f9603c67dbf3809`, run ID
`08434cde-ef42-4eed-8a6e-05aa8a2307f9`. After the exact review was presented, the
operator explicitly answered “승인한다”. A new IntegrationApproval CONNECT grant
and separate approval Receipt/Audit were recorded before dispatch. REQUESTED proposal
records were preserved. No earlier grant, marker or Audit database was reset.

Approved scope:10 new DEBs, at most2,164,152bytes, one attempt, zero retries,
30seconds per request and300seconds overall. Installation/build/Live were excluded.
The original15 files were independently rehashed and control-checked, then copied
into a fresh closure directory. They were not downloaded again.

## Final validation

- **GSTREAMER_DEPENDENCIES_VERIFIED**:25/25 DEBs, total4,429,430bytes.
- 15 reused locally;10 new downloads totaling2,164,152bytes; retries0.
- The new recovery Receipt and21-event SQLite Audit were independently verified.
- The old failed32-event Audit, Receipt, Lock, marker and all62 protected files remain
  unchanged. The old failed SITL1/1 and Runtime image evidence remain historical.
- A new isolated APT simulation using the original OCI dpkg status selects the exact
  25 locked versions with0 upgrades and0 removals. This is not an actual installation.
- Existing libudev1/systemd .17 in the OCI image remains compatible with libudev-dev
  .17. The host's .18 state was not substituted for the image's package state.
- Related offline tests, Ruff check/format and git diff checks are recorded alongside
  the final report. No new runtime performance or loader success is claimed.

Artifacts are under `artifacts/phase13-ubuntu-404-recovery-20261022/`:
`closure-validation.json`, `completion-report.json`, the new approval/Receipt/Audit,
`download-approval-request.json`, signed metadata, `apt-closure-validation.json`, and
`next-plugin-stage-plan.json`. The fresh acquisition directory contains all25 DEBs.

## Next stage boundary

Package inputs are ready for a separate exact install/build review. The prepared plan
pins the existing installed/runtime digests, source hashes, GstCameraSystem root and
its direct px4_gz_msgs target. Proposed CPU2/affinity0,1/RAM3GiB/PID128/networknone
limits are preparation data. Guest implementation, mounts, exact commands, budgets and
approvals must be bound before Docker installation or compilation.

New plugin ELF, runtime loader/ABI validation, updated Bundle, derived image Digest,
internal image integrity and Gazebo Discovery Live remain NOT_RUN/UNKNOWN. Download
approval grants none of those execution rights. Full PX4 compile and ROS2 typesupport
regeneration remain excluded.

Phase6A remains **BLOCKED / INCONCLUSIVE**. CPU final/lifetime RAM peak UNKNOWN does
not become zero; strict evaluation remains HOLD.
