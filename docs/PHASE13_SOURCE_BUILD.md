# Phase 13 — Official source build qualification

This work advances source/build qualification rather than adding another Mock
simulator. No source checkout, image acquisition, package installation, CMake
configuration, compilation, SITL, DDS Agent or ROS node was executed. Official
Git tree, source text and OCI manifest/config metadata were inspected read-only.
Existing Phase 13 receipts and consumed approval scopes remain unchanged.

## Build strategy

| Criterion | WSL2 Native | Ubuntu 24.04 Docker |
| --- | --- | --- |
| AAH integration | Additional host lifecycle path | Existing BuildKit/Porting/Runtime policies |
| Dependencies | Host APT/Python conflicts; administrator scope may be required | New image only; host environments preserved |
| Reproducibility | Complete host inventory required | Immutable base bytes plus fixed source graph and package lock |
| Resources | Actual compiler/simulator RSS unknown | Same WSL memory pool; extra image/build disk use, no lower-RAM claim |
| Cleanup | Host installations harder to reverse | Only owned, uniquely labelled test resources |

Select **Docker**, with acquisition and compilation separated. Do not run the
upstream host `ubuntu.sh` setup script. The historical SecureSourceBuildPlan is a
wheel/backend build contract, not a generic PX4/CMake sandbox approval; it is not
repurposed to obtain broader execution authority.

## Fixed identities and remaining gaps

- PX4 v1.17.0: `d6f12ad1c4f70ad3230afd7d86e971421e02fef4`.
- px4_msgs: `86d8239e962f6939e05c3737784f60c02fa884db`.
- Micro XRCE-DDS Agent v2.4.3: `73622810d984349b80bbac0ef55fc0b694d62222`.
- PX4's Client gitlink: `711aef423edd1820347b866d1e4164832df35d04`.
  Its CMake project version is 2.4.0. Agent and Client version strings need not
  equal; actual ABI/discovery compatibility still needs testing.
- Client SuperBuild Micro-CDR v2.0.1:
  `3d1b17703c7cf4f22def2910bc845bdb5152d7b5`.
- Candidate official Jazzy toolchain, amd64:
  `docker.io/px4io/px4-dev-ros2@sha256:a608bde28959165beba8fc467d0582442c13a93849467bc6bd7cdfb465dac446`.
  Config/layer descriptors total **482,993,652 compressed bytes**. Actual transfer,
  local image integrity and installed package versions are unverified. The
  `main-jazzy` lookup was used only to resolve the immutable digest. Its build
  history explicitly has `INCLUDE_GAZEBO=0`; it is not a qualified Gazebo image.

`official-source-evidence.json` records all **29 top-level gitlinks**, including
their repository URLs, exact parent-bound commits and unused branch hints. The
candidate POSIX/Gazebo selection contains six roots and seven gitlink nodes,
including nested pymavlink. These are not falsely described as all optional
submodules recursively resolved, or as a configured/proven complete build graph.
NuttX, board-specific drivers and alternative simulators are recorded separately;
the build must prove target reachability before exclusions can be finalized.

The root and selected-repository texts in the primary source evidence are checked
against Git blob identity and given local SHA-256 hashes. Additional build-text
lookups retain their fixed-commit URLs and local SHA-256; they are not complete
source checkout verification. Source
acquisition must subsequently verify Git commits/objects, actual files, LFS
requirements, nested graph and local content hashes. Submodule heads must never
be updated to branch tips.

## Build and dependency behavior

Official v1.17 documentation supports Ubuntu 24.04/Harmonic and headless x500.
The pinned PX4 Gazebo bridge/plugins CMake chooses `gz-transport13`, `gz-sim8`,
`gz-sensors8`, `gz-plugin2` when `GZ_DISTRO=harmonic`. That variable must be fixed
to avoid silently selecting another installed Gazebo generation. Exact Debian
package versions, repository metadata signatures and package SHA-256 closure
remain unresolved; the family/major names are not a package lock.

PX4's Python requirements contain many ranges or unpinned names. Their exact
source hash does not lock installed versions or wheel hashes. An acquired
toolchain's static dpkg/Python inventory must be reconciled with the complete
build requirements before any package acquisition or installation is approved.
The PX4/px4_msgs BSD-3-Clause and XRCE Agent Apache-2.0 evidence from the earlier
pinned review remains applicable to those sources; dependency and composite-image
license inventory is not yet complete.

The parent Client build forces `UCLIENT_BUILD_MICROCDR=ON`; its SuperBuild would
clone a Micro-CDR tag. Plan a verified local Git mirror/cache for the fixed
Micro-CDR commit, with container-local URL mapping and no network during build.
Do not patch the firmware's message definitions or permit a mutable remote tag
to resolve again. Exact cache wiring still needs qualification. The upstream
standalone MAVLink CMake also contains a pip-install command; whether that path
is reachable from the selected PX4 target has not been proved. `PIP_NO_INDEX`
and network isolation must fail closed rather than fetch packages opportunistically.

Proposed compile-only commands, **not executed**:

```text
make px4_sitl_default -j1 CMAKE_ARGS=-DCONFIG=px4_sitl_default
cmake --build build/px4_sitl_default --target px4_gz_plugins --parallel 1
```

The documented `HEADLESS=1 make px4_sitl gz_x500` starts simulation as well as
building. It is a reference, not a compile-only command or execution approval.
PX4 source metadata contains Makefile cleanup/reconfiguration behavior, so only
new owned source/build directories can be used.

A source-built binary/rootfs and Gazebo environment need a reviewed launcher and
read-only `/work` layout. The existing packaged-beta `px4-gazebo` wrapper must not
be assumed to launch the new stable binary. The existing telemetry Agent,
Compatibility, Runtime Adapter, resource probes, result validator and SQLite
Resume remain the integration path. A local source-built image also needs a
separately reviewed image identity admitted by the PX4 profile; no current image
allowlist, Managed policy, network restriction or symlink policy is widened here.

## Scope and execution gates

The new integrated review separates:

1. **Acquisition proposed for approval:** one immutable toolchain image and eleven
   fixed source repositories/checkouts (parent, selected/nested gitlinks, messages,
   Agent reference and Micro-CDR). It includes exact argv, private output paths,
   no branch updates/hooks/credential helpers, zero automatic retries and finite
   size/time limits. It has not been approved or executed. Source material and
   image layers are untrusted inputs until local verification completes.
2. **Build blocked:** native/Python/Gazebo locks, target graph/cache closure,
   Docker context and exact build invocation are not finalized. Proposed CPU2,
   one compiler job, RAM3GiB/PID128/1800s are new review values, not an extension
   of an older approved timeout. They are not proven sufficient or applied.
3. **SITL blocked:** requires a qualified source-built image/launcher and fresh
   exact execution approval. Retain CPU2, RAM3GiB, PID128, private 64MiB `/work`,
   no swap, nonroot, read-only root, cap-dropALL, NNP, network-none/container
   loopback UDP8888/domain42, startup90s/observation5s/run150s/cleanup5s. These
   limits must not be widened automatically if source-built rootfs needs more.
4. **Cleanup:** only verified owned test containers/images; no global prune or
   changes to user resources. Preserve source and failure evidence. The final
   exact names/IDs and cleanup commands must be bound before dispatch.

There are **no execution grants**. Approval of acquisition cannot authorize
unlisted dependencies, host installations, compilation or flight. Build/run
require a finalized exact review if their requests or hashes change. No old
ledger is reset and no consumed image acquisition is reused.

## Evidence and completion

New artifacts live under `artifacts/phase13-source-build-20261021/`:
`official-source-evidence.json`, `sitl-submodule-closure.json`,
`external-build-dependencies.json`, `toolchain-image-metadata.json`,
`source-build-manifest.json`, `build-strategy.json` and the integrated review.
Metadata-path 404s are retained; they are not compilation failures or proof of a
broken upstream release. The absent optional model-repository CMake file is not
silently replaced. Bitwise build reproducibility, simulator peak RSS, DDS
discovery, four-topic reception and live recovery remain UNKNOWN until executed.
Unsynchronized PX4/host clocks keep absolute latency null.

Primary references:

- [PX4 v1.17 Ubuntu environment](https://docs.px4.io/v1.17/en/dev_setup/dev_env_linux_ubuntu)
- [PX4 v1.17 Gazebo/headless operation](https://docs.px4.io/v1.17/en/sim_gazebo_gz/index)
- [Official Jazzy toolchain and source integration](https://docs.px4.io/main/en/simulation/px4_sitl_prebuilt_packages)
- [XRCE-DDS/Jazzy compatibility](https://docs.px4.io/main/en/middleware/uxrce_dds)

## Minimal SITL dependency closure follow-up

The acquisition follow-up verified eleven source repositories and the fixed OCI
toolchain. That consumed acquisition scope does not authorize new dependencies,
installation, configuration, compilation or simulation. Its original evidence is
unchanged. New analysis is recorded separately in
`artifacts/phase13-minimal-sitl-closure-20261021/`.

For unmodified `px4_sitl_default` with Harmonic, six root Gitlinks are required:
MAVLink, GPS devices, libevents, heatshrink, Micro-XRCE-DDS-Client and Gazebo
models. MAVLink additionally needs its pinned pymavlink Gitlink. The remaining
23 root Gitlinks are not required under the recorded POSIX/default-board,
tests-off and alternative-simulator-discovery constraints. This is static target
analysis; no CMake configure was executed. `BOARD_TESTING` is distinct from
CMake `BUILD_TESTING`.

The actual Gazebo plugin graph also requires `PX4-OpticalFlow`, whose upstream
ExternalProject uses floating `master`, and its `klt_feature_tracker` Gitlink.
Neither was in the approved eleven-source acquisition. The new review pins a
candidate OpticalFlow commit and its exact nested Gitlink. Before build approval,
verified local OpticalFlow and Micro-CDR source directories must replace network
fetches in a derived build copy; original acquired sources remain immutable.
The unused Gazebo-model ExternalProject has `EXCLUDE_FROM_ALL`; the `gz_x500`
target instead depends on `px4` and `px4_gz_plugins`. Its absent CMakeLists is not
by itself proof that the selected target is broken.

OSRF and Ubuntu Noble/main/universe/updates/security InRelease signatures and
compressed Packages hashes were verified. An isolated APT simulation uses the
verified image's dpkg status, not host packages. The six roots are four Gazebo
development packages, `gz-sim8-cli` and `libopencv-dev` (required by OpticalFlow).
The frozen delta contains 645 packages, 388,642,742 bytes: 631 additions and 14
upgrades inside a proposed derived image, no removals. An exact-version replay
resolves the identical set. Each entry records version, architecture, repository,
URL, size, SHA-256 and dependency constraints. No deb payload was downloaded or
installed. Stock development metapackages bring GUI/rendering libraries even for
headless execution; this is their dependency closure, not a claim of the smallest
possible custom Gazebo distribution. ABI/link/runtime compatibility is untested.
The OSRF key was obtained from its official HTTPS endpoint; its fingerprint was
not independently pinned before this review.

All seventeen previous RECORD discrepancies are hexadecimal SHA-256 entries in
two Debian-installed distributions. Every recorded hex digest, size and Debian
md5sum matches the actual image file. No path or content mismatch was found.
These entries do not follow Wheel's URL-safe Base64 digest format; the original
standard-format failure evidence remains intact. No files or RECORDs were
repaired, and no original upstream Wheel verification is claimed.

The new `build-manifest.json` remains **BLOCKED_NOT_EXECUTABLE** pending dependency
acquisition, local ExternalProject wiring, a finalized context/launcher and fresh
build/runtime approval. `dependency-acquisition-review.json` groups the 645 debs
and two missing source repositories into one proposed acquisition scope. It is a
review request, not an execution grant. Offline model/Fuel asset availability,
actual compiler/link behavior, resource sufficiency and live DDS remain UNKNOWN.

Phase 6A remains **BLOCKED / INCONCLUSIVE**.
