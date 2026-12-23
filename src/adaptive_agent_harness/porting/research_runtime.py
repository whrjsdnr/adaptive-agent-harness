"""Read-only Research Agent contract checks; never import or execute Agent code."""

import json
from collections import deque

from packaging.markers import Marker
from packaging.utils import canonicalize_name

from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.data.local import validate_record


def compare_runtime_lock(
    lock: dict, project: str, installed: dict[str, str], environment: dict
) -> dict:
    """Evaluate the locked production dependency graph for one explicit platform.

    Dev groups are not runtime requirements. This checks metadata, not imports,
    binary ABI, installed RECORD authenticity or container availability.
    """
    packages = {}
    for package in lock["package"]:
        name = canonicalize_name(package["name"])
        if name in packages:
            raise ValueError("RESEARCH_AMBIGUOUS_LOCK_VERSION")
        packages[name] = package
    installed = {canonicalize_name(k): v for k, v in installed.items()}
    root = canonicalize_name(project)
    if root not in packages:
        raise ValueError("RESEARCH_PROJECT_NOT_LOCKED")
    pending = deque([(root, frozenset())])
    visited = set()
    active, ignored = set(), []
    while pending:
        name, extras = pending.popleft()
        if (name, extras) in visited:
            continue
        visited.add((name, extras))
        if name not in packages:
            raise ValueError("RESEARCH_LOCK_DEPENDENCY_MISSING")
        active.add(name)
        package = packages[name]
        edges = list(package.get("dependencies", []))
        for extra in extras:
            optional = package.get("optional-dependencies", {})
            if extra not in optional:
                raise ValueError("RESEARCH_LOCK_EXTRA_UNKNOWN")
            edges.extend(optional[extra])
        for edge in edges:
            marker = edge.get("marker")
            if marker and not any(
                Marker(marker).evaluate({**environment, "extra": extra})
                for extra in (extras or {""})
            ):
                ignored.append({"parent": name, "name": edge["name"], "marker": marker})
                continue
            pending.append((canonicalize_name(edge["name"]), frozenset(edge.get("extra", []))))
    required = [
        {
            "name": name,
            "locked_version": packages[name]["version"],
            "installed_version": installed.get(name),
            "status": "MATCH"
            if installed.get(name) == packages[name]["version"]
            else "MISSING"
            if name not in installed
            else "VERSION_MISMATCH",
        }
        for name in sorted(active)
    ]
    return {
        "environment": environment,
        "required": required,
        "missing_required": [r for r in required if r["status"] == "MISSING"],
        "mismatched_required": [r for r in required if r["status"] == "VERSION_MISMATCH"],
        "ignored_edges": ignored,
        "inactive_lock_packages": sorted(packages.keys() - active),
        "metadata_consistent": all(r["status"] == "MATCH" for r in required),
        "import_abi_verified": False,
        "container_environment_verified": False,
    }


def research_output_schema() -> DataSchema:
    """Static top-level projection of the inspected ResearchSearchResult model."""
    return DataSchema(
        fields={
            name: DataField(type=kind)
            for name, kind in {
                "original_question": "string",
                "session_id": "string",
                "domain": "object",
                "strategy": "object",
                "papers": "array",
                "assessment": "object",
                "execution_status": "string",
                "limitations": "array",
            }.items()
        },
        allow_extra=True,
    )


def inspect_research_output(raw: bytes, *, question: str, provider: str) -> dict:
    """Validate captured output without issuing runtime evidence or authority."""
    if len(raw) > 1024**2 or provider not in {"mock", "crossref"} or not 0 < len(question) <= 4000:
        raise ValueError("RESEARCH_OUTPUT_BOUNDARY_INVALID")

    def nonfinite(_):
        raise ValueError("RESEARCH_NONFINITE_JSON")

    value = json.loads(raw, parse_constant=nonfinite)
    value = validate_record(value, research_output_schema(), csv_input=False)
    if (
        value["original_question"] != question
        or value["execution_status"] not in {"completed", "partial", "failed", "cancelled"}
        or not value["session_id"]
        or not isinstance(value["domain"].get("primary"), str)
        or value.get("evidence_verified") is not False
        or value.get("claim_verified") is not False
        or not isinstance(value.get("attempts"), list)
        or not value["attempts"]
        or any(
            not isinstance(attempt, dict)
            or not isinstance(attempt.get("plan"), dict)
            or attempt["plan"].get("providers") != [provider]
            for attempt in value["attempts"]
        )
        or (provider == "mock" and value["papers"])
    ):
        raise ValueError("RESEARCH_OUTPUT_CONTRACT_MISMATCH")
    return {
        "schema_valid": True,
        "provider": provider,
        "processing_status": value["execution_status"],
        "paper_count": len(value["papers"]),
        "real_retrieval_observed": provider == "crossref" and bool(value["papers"]),
        "runtime_evidence_verified": False,
        "standalone_e2e_verified": False,
        "scope": "Captured JSON only; Runner receipt, process and resource evidence required",
    }
