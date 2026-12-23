# Phase 16-R1 — Research Agent standalone runtime readiness

This scope uses the existing Research Agent at `<workspace>/Agent`.
It does not need Gazebo, PX4, DDS or ROS2. Original source, environment, Lock,
previous packages and failure/Audit/Ledger records remain unchanged.
Phase 6A remains BLOCKED / INCONCLUSIVE.

## Actual execution contract

The installed `research` console script imports
`autonomous_research_agent.cli.main:app`. Its inspected shebang selects the
project's existing `.venv/bin/python3`; that interpreter resolves to the same
CPython 3.12.14 binary used by AAH in this environment. No target Python or Agent
code is executed to inspect its metadata.

`research run QUESTION --search-provider mock|crossref` invokes
`engine.service.search_literature` and the actual LangGraph search engine:
classify → venues → plan → retrieve → evaluate → optional expand → finalize.
The `run` path does not call the separate Phase0 `MockLLMProvider` text-response
graph. Its current classification/planning is deterministic rather than LLM inference.

No key or environment variable is mandatory in the inspected default CLI mode.
Settings may read `.env` in the working directory and `RESEARCH_*` variables.
A future reviewed execution must use a fresh private working directory and explicit
environment, not inherit the original project's `.env` or write to its `workspace/`.
`SQLiteStrategyMemory` writes `workspace/strategies.sqlite3` relative to cwd.
The prepared derived package fixes cwd `/work`, CPU2/affinity0,1/RAM3GiB/PID128,
network none and a private 64MiB scratch mount. These are proposed settings,
not observed enforcement or measured requirements.

The inspected SearchPolicy defaults are 60 seconds, 3 expansions and at most 60
papers; those are algorithm limits, not a resource measurement. The proposed outer
timeout is 150 seconds. CPU/RAM minima and actual signal/cleanup behavior remain
UNKNOWN until measured. `doctor` also probes a local Ollama port; it is not a
substitute for observing this headless command's actual Health/Shutdown contract.

## Dependency evidence

Use the locked production dependency graph with explicit platform markers and
requested extras. Do not require every cross-platform/dev Lock entry on Linux.
There are 59 Lock entries, 57 installed version matches and no mismatched versions.
The Linux production closure contains 52 packages and all are installed at their
locked versions. The two absent entries are conditional: colorama 0.4.6 for win32
and httpx2-jsfetch 1.0 for emscripten. They are not required by this Linux closure.
Their recorded wheel sizes are 25,335 and 6,382 bytes; no download is performed.

The required distributions' existing RECORD checksums cover 2,533 files and
60,955,280 bytes, with no missing/checksum-mismatched files. RECORD self-entries
are unhashed and remain identified separately. Eleven ELF files have static header/
DT_NEEDED evidence. Local RECORD integrity is not a signed-wheel provenance claim,
an import test or proof of linking inside a different container namespace.

The local environment is available without downloading missing Linux runtime
dependencies. This does not install it into the immutable accepted OCI image.
The existing Docker Runner rejects unreviewed host mounts and requires explicit
source completeness, cwd, runtime/dependency and approval facts. Do not invent a
native fallback, claim the host venv exists in the image, weaken Managed policy or
replace the Agent invocation with a fake response to avoid those gates.

## Output and verdicts

ResearchSearchResult.domain is a ResearchDomain **object**, not a string. The old
Phase16 manifest remains preserved; the new registered/package contract corrects
that projection. The complete nested Pydantic result still needs the real runtime.
Offline checks bind the output question/provider, reject malformed/nonfinite/oversized
JSON and fabricated evidence claims, and never issue runtime attestations.

Mock search is the Agent's existing empty provider; the actual graph is not replaced.
Its output alone is neither proof that the graph ran nor real retrieval/inference.
A future runtime-only observation must attest the original invocation, actual
processing, Schema, resources, SQLite, Audit and cleanup, and label provider scope.
Crossref is the existing real metadata retrieval path at `https://api.crossref.org/works`;
it uses no paid pool/API key but requires separately authorized external access.
No Crossref request or LLM call is made in this preparation.

The completed Phase15 1/1 Authority cannot authorize this Agent or new namespace
environment. There is no active Phase16/R1 DEV_TEST session. The readiness artifact
is BLOCKED, not an approval request or an APPROVED grant. Do not ask to approve an
unusable command or report offline package/JSON tests as Standalone Live success.

Artifacts under `artifacts/phase16-r1-research-standalone-20261023/` include native
metadata/Lock closure, installed-file integrity, corrected registered contract,
derived placement package, tests and the remaining execution gates. Existing
Generator/Builder/Porting/SQLite are reused; no Agent, simulator or alternative
Runner is generated or dispatched. Host snapshot mismatches are preserved as an
offline error; a RESOURCE_SIMULATION target is regenerated only with its matching
stored host snapshot, never by rewriting its ownership fingerprint.
