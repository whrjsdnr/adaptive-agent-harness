# Phase 13 — CPPZMQ dependency repair and build readiness

The prior run installed all 645 locked packages successfully, then failed during CMake Generate because the Gazebo transport export references `CPPZMQ::CPPZMQ` without that target being created. It never invoked the PX4 compiler. `libzmq3-dev` provides the C headers; the missing `zmq.hpp` C++ wrapper is supplied by `cppzmq-dev`. Debian package dependency closure did not capture this CMake build prerequisite: the locked Gazebo transport development package does not declare a dependency on cppzmq-dev.

## Fixed additional input

The frozen official Ubuntu Noble universe index, its compressed digest and Ubuntu InRelease signature were reverified using the existing Ubuntu archive keyring. It identifies:

- `cppzmq-dev 4.10.0-1build1`, amd64, 25,954 bytes.
- SHA-256 `81375971369a7856a6007a8f4a4b84ecf59a1c03aadb391b204a9100a3909173`.
- Official URL: https://archive.ubuntu.com/ubuntu/pool/universe/c/cppzmq/cppzmq-dev_4.10.0-1build1_amd64.deb
- Depends: `libzmq3-dev`; Breaks/Replaces: versions earlier than `4.3.4-3`.
- The existing `libzmq3-dev 4.3.5-1build2` satisfies the declared constraint. Header-only packaging does not prove actual compiler/link/ABI compatibility.

The user's current dependency acquisition instruction authorized this one additional package. It was fetched once with a size cap and fixed digest, without redirects or retries. The original 645 DEBs were reused without downloading them. The previous installed container had already been deleted without an image commit, so there is no installed filesystem to resume. Future approved execution must reinstall from the retained payload cache into a fresh owned container.

## Repository and target checks

A new repository at `artifacts/phase13-cppzmq-repair-20261021/repository` contains 646 fixed packages, total 388,668,696 bytes. Existing payload locks, repository code, signed Release, ephemeral signing key policy, isolated APT configuration and exact-version plan checks are reused. Original repository manifests/signatures are untouched. Isolated APT simulation against the fixed base image status selects 632 new packages and 14 upgrades, without removals.

The prepared target preflight uses the real installed Gazebo `FindCPPZMQ.cmake`, not a fabricated alias. After installation it will:

1. Load the real ZeroMQ and CPPZMQ find modules and require `CPPZMQ::CPPZMQ`.
2. Check the installed `zmq.hpp`, record the imported include path and require the real Gazebo transport target.
3. Compile and link a small C++17 program against the actual ZeroMQ interface, then inspect shared libraries. The executable is not run.
4. Only then configure/generate PX4, compile the approved targets and verify the amd64 ELF artifact, size, path and SHA-256.

The host does not have CMake. Target creation, compilation/linking, ABI, PX4 compilation and runtime are therefore pending the fresh Docker install/build approval; static module/header inspection and APT simulation are not reported as actual CMake verification.

## Cleanup correction

The prior executor used `name` both for its container identifier and for exported evidence filenames. A closure later inspected `after-packages.tsv` as a container. The old executor and its failed receipt remain unchanged.

The new prepared executor uses a distinct evidence variable and an inspection callback whose approved container name is fixed independently. `runtime/build_cleanup.py` supplies bounded cleanup callbacks: exact name/label/ID checks, stop, ownership recheck before escalation, exit/PID verification, and deletion of only the owned container. The caller retains the first install/build error even if cleanup fails. This helper does not dispatch commands, grant approval, enumerate foreign resources, or modify Managed Runtime.

Mock regressions cover normal/nonzero exits, APT/CMake failure, timeout/OOM exit states, evidence-copy failure, running containers, stop failure, foreign/replaced identity, unconfirmed PID and expired cleanup budget. Inert tests also exercise the actual prepared parent's callback after an evidence-name collision and verify evidence export precedes cleanup.

## Fresh execution boundary

The new review requests install at most once and build at most once, CPU 2, RAM 3 GiB, PID 128, network none, finite total 1,800 seconds and cleanup 5 seconds. All inputs and new implementation hashes are bound to it. `REQUESTED_NOT_GRANTED` confers no execution authority; previous consumed approvals and ledgers are not reused. Additional simulation, compile/link and ldd stages are inside the proposed fresh build scope, never a SITL launch.

SITL, Gazebo, DDS and telemetry execution remain prohibited in this scope. Phase 6A remains BLOCKED / INCONCLUSIVE.
