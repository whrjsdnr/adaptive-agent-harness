# Phase17-R13 — Debian ARM64 metadata analysis

Metadata acquisition and offline dependency planning are separate. The exact
approved metadata controller, source revision, official URLs, TLS/keyring and
budgets are fixed until its completed session is closed. No extra request is
made after the two-request budget is used. Later offline code changes invalidate
the old execution revision for any new network invocation.

`scripts.analyze_arm64_system_metadata` restores the completed metadata Receipt,
Audit and raw responses, checks the Base status against the preserved R12 index,
and uses the authenticated compressed and decoded Packages hashes. It runs only
a native host APT simulation against private status/lists/cache/configuration.
It does not install DEBs or execute target ARM64 binaries.

The existing cached solver configuration has a new explicit
`platform_scope="DEBIAN_TRIXIE_ARM64"`. It accepts only the official Debian HTTPS
URI, trixie/main, and ARM64/all installed evidence. The original Noble/amd64
default remains unchanged. Both HTTP and HTTPS methods in the private directory
advertise capabilities and reject every acquisition URI; host sources, hooks,
status, cache and keyrings are not used as target state. APT_CONFIG is passed in
the child environment before configuration initialization. `--simulate`,
`--no-remove`, `--no-install-recommends` are fixed; installed Base versions are
pinned. The simulation must propose only new ARM64/all package installations.
Any existing-package action, removal, foreign architecture or acquisition request
fails the analysis. Host-global APT installation/update is never invoked.

`--no-download` is not combined with the simulation: it checks archive presence
and rejects intentionally absent DEBs before producing the exact Inst plan. The
simulation itself does not acquire them, and the private deny methods remain an
independent acquisition barrier. A failed offline simulation is not a failed
HTTPS request or an actual package installation.

APT-selected exact package/version rows feed the existing APT relation checker
and `system_dependency_plan`. The number and bytes describe that specific plan,
with recommendations/suggestions excluded and Base unchanged; this is not a proof
of globally minimal dependencies among every possible GLX vendor alternative.
The candidate manifest records exact repository URLs, sizes and SHA-256s from
authenticated metadata. It is not a verified DEB/ELF inventory or execution grant.

`Valid-Until` absence remains UNKNOWN; no historical-source/freshness exception
is silently applied. Actual SONAME files, file conflicts, RPATH, ELF, GLIBCXX and
maintainer-script/content checks require acquired DEBs. Downloading those DEBs,
installation, Docker, QEMU, ARM64 imports and original MOG2 execution require new
exact-SHA reviews and valid fresh DEV_TEST sessions. Static OpenCV/Pillow RPATH
and x86 Pydantic approvals are not runtime approvals for this environment.

Phase6A BLOCKED/INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD stay unchanged.
