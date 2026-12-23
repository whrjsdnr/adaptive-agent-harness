# Phase 9F-D-R4 — Personal CLI versus managed security installation

## Three separate operations

| Operation | Trust and isolation | Authority |
|---|---|---|
| PERSONAL_CLI_INSTALL | Explicit user choice; exact reviewed product + six dependencies; private new venv; **not a security sandbox** | Personal review only; no Agent/Docker/network grants |
| MANAGED_SECURE_INSTALL | Existing credential, approval, Runtime/hash, namespace and isolation checks | Existing managed installation approval |
| EXTERNAL_AGENT_RUNTIME | Existing capability, network, resource, lifecycle and Audit rules | Separate Runtime approval; termination before release |

No managed scanner exception or shared-namespace exception is generated. Personal
planning displays content findings for explicit user acknowledgement. This does not
reclassify UNKNOWN as a false positive or change managed denial. Ordinary Python CLI
imports run with the user's OS permissions and can access that user's files/network;
venv only isolates dependencies. Offline uv flags prevent dependency index/download
resolution, not arbitrary code networking. Personal results cannot be parsed as a
managed installation approval and never grant Agent execution or deployment.

## Implemented scope

`PersonalInstallRequest/Plan/Review/Result/Verification` and
`porting.personal_cli_installation` implement preflight steps 1–7, exact approval
validation and SIMULATED E2E. They never spawn uv or install packages. The shared
Wheel reviewer was moved from the example into `porting.wheel_review`; the original
example import remains compatible. Existing CLI checks now have an explicit Personal
scope; default managed checks and driver calls remain unchanged.

The manifest is exactly the verified product SHA-256
`48fcc3cd7a5b01645c7f401d5139959933e5ea687e4d5d46e875382f89b8f323`
and six pinned Wheel hashes. Metadata, tags, RECORD, entrypoint and graph are checked
without imports. Python 3.12.14 and uv are bound to previously verified binary hashes;
no tool or Python is downloaded or executed for planning. Other OS/ABI/runtime
versions are not verified by this Linux x86_64 plan. Product build on 3.12.15 is not
installed-runtime evidence. Candidate pydantic/core 2.13.5/2.46.5 differs from
uv.lock 2.14.1/2.50.1; this is a separately pinned closure, not lock reproduction.

The user chooses a new target ending in `venv` under an existing private, owned,
non-symlink parent. Existing targets, developer .venv/Conda locations, symlink/hardlink
inputs and lock conflicts fail closed. No existing directory is deleted or replaced.
A future live executor must use exclusive descriptor-based target creation and
revalidate bytes/parent identity immediately before execution (planning alone cannot
eliminate TOCTOU). On failure preserve/quarantine the owned partial target; never
automatically delete or retry. No actual partial environment exists in simulation.

## Reproducibility and bootstrap

No tracked product Wheel or verified public release URL exists. HEAD lacks the current
console entrypoint and uncommitted implementation. Clone alone cannot reproduce this
worktree. The built Wheel is a frozen 135-file snapshot; it does not contain these
later installer changes. No commit/push/build was performed.

A source bootstrap planning command exists (requires the existing development Python
with Pydantic/packaging; does not claim a clean machine install):

```bash
.venv/bin/python -m examples.prepare_personal_cli_install \
  --request artifacts/phase9f-d-r4-personal-20261019/request.json \
  --review-dir /absolute/new-private-review-directory
```

The request must name that directory's `requirements.lock`, and the directory must
already exist with private permissions. Existing review outputs are rejected. The
example above needs a copied request with the new path; do not rerun into the saved
review directory. Generated plan contains exact argv, not a wildcard or invented
`dist/` path. `review.json` is REQUESTED with all risk acknowledgements false.

After separate approval, the proposed sequence is fixed uv venv --offline, uv pip
install --offline --no-index --no-build --no-deps --require-hashes using seven local
file URIs, then installed metadata/import and help-only CLI checks. `aah doctor` is
not called without --help. No new self-installing `aah install` command is needed.
The live execution adapter is deferred to the explicitly approved installation step;
this phase provides planning, approval interface and Mock execution only.

Long-term `uv sync --locked; uv run aah` still requires a released source snapshot,
reviewed build and dependency availability/installation authority. No automatic
network or bootstrap provisioning is provided here.

## Evidence

`artifacts/phase9f-d-r4-personal-20261019/` contains request, exact plan/review/lock,
Mock tests, reproduction analysis and completion report. PERSONAL_INSTALL_IMPLEMENTED
covers the explicitly requested planning/approval/Mock scope.
PERSONAL_INSTALL_OFFLINE_VERIFIED is not PERSONAL_INSTALL_VERIFIED or
MANAGED_INSTALL_VERIFIED. Phase 6A remains BLOCKED / INCONCLUSIVE.
