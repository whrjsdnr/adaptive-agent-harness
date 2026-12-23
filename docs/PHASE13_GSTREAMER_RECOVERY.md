# Phase 13 GStreamer dependency acquisition and plugin recovery

The operator explicitly authorized official Ubuntu24.04 Noble package acquisition,
isolated installation, GstCameraSystem-only compilation, derived-image verification,
and subsequent Gazebo discovery under the existing constraints. This instruction
supersedes the earlier download prohibition only for the required GStreamer package
closure. It does not authorize unrelated upgrades, PX4 recompilation, ROS type-support
regeneration, other projects, or resets of old approvals and Ledgers.

## Exact package preparation

The installed image remains
`sha256:ce75ccdd79d8c77a148856ef0b22f3e61c1dbe3962099a1e83ccda2fd121fee5`.
The accepted runtime remains
`sha256:68b5446cd0650554d091753d80c901bbd003212ae545846c2d9f4bebb8017da4`.
Neither image nor its Bundle was changed.

Three cached official Noble InRelease signatures were revalidated with the Ubuntu
archive keyring, and each used main/universe Packages index was checked against its
signed SHA256 and length. Resolution used the matching image dpkg status with existing
versions pinned. The first local planning simulation found a newer libudev-dev requiring
libudev1 .18; explicit selection of the authenticated .17 development package produced
a complete 25-package, 4,429,430-byte closure with **zero upgrades and zero removals**.
These were read-only resolver simulations, not installation attempts.

The exact roots are:

| Package | Version | Architecture | SHA256 |
|---|---|---|---|
| libgstreamer1.0-dev | 1.24.2-1ubuntu0.1 | amd64 | `1beff145cb5fa0152eb145a9a9b97210c88108993887396fe926d14d952680c7` |
| libgstreamer-plugins-base1.0-dev | 1.24.2-1ubuntu0.5 | amd64 | `cd533bf6b8f92746c1ab0bb18b6932d59aaca686ffe25f2de7bfd8138934d0eb` |

The complete list, dependency fields, architectures, URLs, byte lengths, signed-index
references and SHA256 values are in
`artifacts/phase13-gstreamer-plugin-recovery-20261022/preparation-v2/package-lock.json`.
The separate acquisition review SHA256 is
`b69ebd32acb5563c8be4c8c50ff3eae96d56dd96ae6e22e0d41572453573d279`.
It permits 25 fixed package operations, one attempt per package, zero retries, HTTPS
archive.ubuntu.com/ubuntu/pool only, 30 seconds per download and 300 seconds total.
New IntegrationApproval CONNECT subjects were bound to each exact package. Their
operator authority is the current instruction; the operator did not supply this derived
review SHA in advance. Previous execution approval and counters were never reused.

## First physical failure: stopped without retry

Fifteen packages, including both GStreamer development roots, were downloaded and
verified for signed-index SHA256, byte count, control Package/Version/Architecture.
The next package, **libudev-dev=255.4-1ubuntu8.17**, returned HTTP404 from its exact
official URL. Its expected SHA256 is
`e3fde14b59c81d0ef3b9caa7c627d09b5925a915b280919616cc5909096f7519`.
Signed metadata authenticity does not prove that an old package remains available
in the current archive pool.

The attempt stopped at this first acquisition failure after47.58 seconds. There was
no alternate mirror request, retry, substitution with .18, partial install, container
creation, compile, image build, or simulator run. Nine later packages were not attempted.
The failed operation and successful15 are durably recorded in the new SQLite Audit
and immutable acquisition Receipt. Downloaded files remain available for hash-checked
reuse in a separately reviewed successor scope. Original Receipt/Audit/Ledger/markers
and the failed SITL1/1 scope remain unchanged.

## Result and next condition

- GSTREAMER_DEPENDENCIES_VERIFIED: **not reached**, only15/25 verified.
- GST_CAMERA_PLUGIN_VERIFIED: **not reached**, build not started.
- RUNTIME_OCI_IMAGE_VERIFIED: existing image evidence preserved; **no new image**.
- GAZEBO_DISCOVERY_LIVE_VERIFIED: **not reached**, no new Live.
- CPU/RAM installation/build/Live measurements: null, not executed.
- Cleanup: no new container/image/process resources requiring cleanup; partial package
  evidence retained. This is not a runtime cleanup success claim.
- Overall: **FAILED acquisition / BLOCKED downstream**, no automatic retry.

A successor review must first establish an authenticated official source for the same
libudev-dev .17 bytes, or another explicit dependency strategy that preserves the
no-unnecessary-upgrade constraint. No different version or broader installation is
silently approved. Stage limits, exact commands and inputs must be reviewed before
any isolated installation or image change. Later Live additionally requires a new
qualified image digest and an unexpired exact Simulation review.

The existing offline Fuel/Discovery changes and their tests remain recorded in
[Gazebo Runtime Recovery](PHASE13_GAZEBO_RUNTIME_RECOVERY.md).
Phase6A remains **BLOCKED / INCONCLUSIVE**; strict evaluation remains HOLD when final
CPU and lifetime RAM peak are UNKNOWN.

The separately reviewed and explicitly approved missing10 successor completed the
unchanged25-package closure. See [Ubuntu404 recovery](PHASE13_UBUNTU_404_RECOVERY.md)
for the official Snapshot evidence, exact CONNECT scope and downstream execution
boundary. This historical failed acquisition and its Receipt/Audit remain unchanged.

The following installation, camera-only build and COPY-only image scope is prepared
in [GstCamera Runtime completion](PHASE13_GST_CAMERA_RUNTIME_COMPLETION.md). It needs
a new exact integrated DEV_TEST approval; download completion does not grant it.
