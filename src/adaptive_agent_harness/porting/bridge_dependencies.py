"""Installed-evidence comparison using Debian APT semantics, never an APT solver.

No installation, Docker, network, version selection or global import side effect.
The existing isolated APT simulation remains the final resolution authority.
"""

import hashlib
import importlib.machinery
import importlib.util
import re
from collections import Counter, deque
from pathlib import Path

from adaptive_agent_harness.contracts.apt_repository import (
    DebianInstalledSnapshot,
    DebianPackageLock,
    DebianRepositorySnapshot,
)
from adaptive_agent_harness.contracts.base import content_hash


class AptRelations:
    """Optional existing system python-apt; no sys.path mutation or package install."""

    def __init__(self, *, architecture: str = "amd64"):
        if architecture not in {"amd64", "arm64"}:
            raise ValueError("APT_RELATIONS_ARCHITECTURE")
        self.architecture = architecture
        spec = importlib.machinery.PathFinder.find_spec(
            "apt_pkg", ["/usr/lib/python3/dist-packages"]
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("SYSTEM_APT_RELATIONS_UNAVAILABLE")
        self.backend = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.backend)
        self.backend.init_config()
        self.backend.init_system()
        self.evidence = {
            "version": self.backend.VERSION,
            "module_sha256": hashlib.sha256(Path(self.backend.__file__).read_bytes()).hexdigest(),
            "cache_opened": False,
            "installed_or_downloaded": False,
        }

    def parse(self, expression: str):
        return self.backend.parse_depends(expression, False, self.architecture)

    def satisfies(self, version: str, operator: str, required: str) -> bool:
        return not operator or self.backend.check_dep(version, operator, required)


def compare_bridge_dependencies(
    installed: DebianInstalledSnapshot,
    repositories: tuple[DebianRepositorySnapshot, ...],
    *,
    target_image_id: str,
    target_version: str,
    target_sha256: str,
    relations: AptRelations | None = None,
) -> dict:
    """Classify edges and inventory candidates without guessing a minimal install set."""
    apt = relations or AptRelations()
    image_evidence = installed.image_id == target_image_id and installed.source in {
        "IMAGE_PARTIAL_QUERY",
        "IMAGE_DPKG_STATUS",
    }
    available = {}
    for repo in repositories:
        for row in repo.rows:
            available.setdefault(row.get("Package"), []).append((row, repo))
    current = [r for r in installed.rows if r["Status"].split()[1:] == ["ok", "installed"]]

    def matches(row, name, operator, version):
        base, _, qualifier = name.partition(":")
        architecture = row.get("Architecture")
        if architecture not in {"amd64", "all"}:
            return None  # Cross-architecture satisfaction is not established here.
        if qualifier and qualifier not in {"amd64", "native"}:
            return None  # :any/Multi-Arch selection is deferred to APT simulation.
        if row.get("Package") == base:
            return "PACKAGE" if apt.satisfies(row["Version"], operator, version) else False
        for group in apt.parse(row.get("Provides", "")):
            for provided, provided_version, provided_operator in group:
                if provided == base and (
                    not operator
                    or (
                        provided_operator == "="
                        and provided_version
                        and apt.satisfies(provided_version, operator, version)
                    )
                ):
                    return "PROVIDES"
        return False

    def conflicts(candidate):
        found = []
        for field in ("Conflicts", "Breaks"):
            for group in apt.parse(candidate.get(field, "")):
                for name, version, operator in group:
                    for row in current:
                        if matches(row, name, operator, version):
                            found.append(
                                {
                                    "field": field,
                                    "package": row["Package"],
                                    "direction": "CANDIDATE_TO_INSTALLED",
                                }
                            )
            for row in current:
                for group in apt.parse(row.get(field, "")):
                    for name, version, operator in group:
                        if matches(candidate, name, operator, version):
                            found.append(
                                {
                                    "field": field,
                                    "package": row["Package"],
                                    "direction": "INSTALLED_TO_CANDIDATE",
                                }
                            )
        return found

    def edge(group):
        alternatives, satisfied = [], []
        for name, version, operator in group:
            base = name.split(":")[0]
            qualifier = name.partition(":")[2]
            architecture_known = qualifier in {"", "amd64", "native"}
            observed = []
            for row in current:
                result = matches(row, name, operator, version)
                if result in {"PACKAGE", "PROVIDES"}:
                    item = {"package": row["Package"], "version": row["Version"], "via": result}
                    satisfied.append(item)
                if row["Package"] == base:
                    observed.append(
                        {
                            "version": row["Version"],
                            "architecture": row["Architecture"],
                            "satisfied": result,
                        }
                    )
            candidates = []
            for row, repo in available.get(base, []):
                if not architecture_known:
                    continue
                if row.get("Architecture") not in {"amd64", "all"}:
                    continue
                if not apt.satisfies(row["Version"], operator, version):
                    continue
                candidates.append(
                    {
                        "version": row["Version"],
                        "origin": repo.origin,
                        "authenticated": repo.authenticated,
                        "conflicts": conflicts(row),
                    }
                )
            alternatives.append(
                {
                    "name": name,
                    "operator": operator,
                    "version": version,
                    "architecture_selection": "AMD64_OR_ALL" if architecture_known else "UNKNOWN",
                    "installed": observed,
                    "repository_candidates": candidates,
                }
            )
        classification = "UNKNOWN"
        if image_evidence and satisfied:
            classification = (
                "VIRTUAL_SATISFIED"
                if all(x["via"] == "PROVIDES" for x in satisfied)
                else "INSTALLED_SATISFIED"
            )
        elif image_evidence:
            observed = [r for a in alternatives for r in a["installed"]]
            choices = [
                r for a in alternatives for r in a["repository_candidates"] if r["authenticated"]
            ]
            if observed and all(r["satisfied"] is False for r in observed):
                classification = "VERSION_MISMATCH"
            elif installed.complete and choices:
                classification = (
                    "CONFLICT" if all(r["conflicts"] for r in choices) else "NEW_REQUIRED"
                )
        return {
            "classification": classification,
            "alternatives": alternatives,
            "installed_satisfaction_evidence": satisfied,
            "provider_coverage_complete": installed.complete,
        }

    target = [
        (r, repo)
        for r, repo in available.get("ros-jazzy-ros-gz-bridge", [])
        if r.get("Version") == target_version
        and r.get("SHA256") == target_sha256
        and r.get("Architecture") == "amd64"
        and repo.authenticated
    ]
    if len(target) != 1:
        raise ValueError("AUTHENTICATED_BRIDGE_CANDIDATE_NOT_UNIQUE")
    pending = deque(target)
    visited, records, edges = set(), [], []
    while pending and len(visited) < 10000:
        row, repo = pending.popleft()
        identity = (row["Package"], row["Version"], row["Architecture"], repo.index_sha256)
        if identity in visited:
            continue
        visited.add(identity)
        path = row.get("Filename", "")
        if not re.fullmatch(r"pool/[A-Za-z0-9_+./~%-]+\.deb", path) or ".." in Path(path).parts:
            raise ValueError("DEPENDENCY_PACKAGE_PATH_INVALID")
        lock = DebianPackageLock(
            package=row["Package"],
            version=row["Version"],
            architecture=row["Architecture"],
            filename=Path(path).name,
            size_bytes=int(row["Size"]),
            sha256=row["SHA256"],
        )
        records.append(
            {
                **lock.model_dump(mode="json", exclude={"created_at", "schema_version"}),
                "official_provider": repo.source_uri,
                "index_sha256": repo.index_sha256,
                "metadata_authenticated": repo.authenticated,
                "repository_filename": path,
                "depends": row.get("Depends"),
                "pre_depends": row.get("Pre-Depends"),
                "provides": row.get("Provides"),
                "conflicts": row.get("Conflicts"),
                "breaks": row.get("Breaks"),
                "existing_installation": "UNKNOWN"
                if not image_evidence
                else "OBSERVED_EXACT"
                if any(
                    r["Package"] == row["Package"]
                    and r["Version"] == row["Version"]
                    and r["Architecture"] == row["Architecture"]
                    for r in current
                )
                else "NOT_CONFIRMED",
                "ABI": "UNKNOWN",
            }
        )
        for field in ("Depends", "Pre-Depends"):
            for group in apt.parse(row.get(field, "")):
                result = edge(group)
                edges.append(
                    {
                        "parent": row["Package"],
                        "parent_version": row["Version"],
                        "field": field,
                        **result,
                    }
                )
                # Already satisfied edges add no new candidate installation obligations.
                if result["classification"] in {"INSTALLED_SATISFIED", "VIRTUAL_SATISFIED"}:
                    continue
                for name, version, operator in group:
                    if name.partition(":")[2] not in {"", "amd64", "native"}:
                        continue
                    for child, child_repo in available.get(name.split(":")[0], []):
                        if (
                            child_repo.authenticated
                            and child.get("Architecture") in {"amd64", "all"}
                            and apt.satisfies(child["Version"], operator, version)
                        ):
                            pending.append((child, child_repo))
    return {
        "snapshot_sha256": content_hash(installed.model_dump(mode="json")),
        "installed_source": installed.source,
        "target_image_evidence": image_evidence,
        "full_target_status_verified": image_evidence and installed.complete,
        "relation_backend": apt.evidence,
        "classifications": dict(Counter(x["classification"] for x in edges)),
        "edges": edges,
        "candidate_lock_records": records,
        "truncated": bool(pending),
        "candidate_lock_sha256": content_hash(records),
        "target_package_state": "OBSERVED_ABSENT"
        if image_evidence and "ros-jazzy-ros-gz-bridge" in installed.explicitly_absent
        else "NOT_CONFIRMED_ABSENT",
        "candidate_records_are_not_an_install_plan": True,
        "target_conflicts": conflicts(target[0][0]),
        "APT_solution_verified": False,
        "lock_verified": False,
        "ABI_verified": False,
        "new_DEB_count": None,
        "new_DEB_bytes": None,
        "status": "BLOCKED_EXACT_STATUS_AND_APT_SOLUTION_REQUIRED",
    }


def verify_bridge_candidate_records(records: list[dict], expected_sha256: str) -> None:
    """Verify a prepared candidate inventory; this never upgrades it to a solved lock."""
    if content_hash(records) != expected_sha256:
        raise ValueError("BRIDGE_CANDIDATE_LOCK_CHANGED")
    for row in records:
        DebianPackageLock.model_validate(
            {
                key: row[key]
                for key in (
                    "package",
                    "version",
                    "architecture",
                    "filename",
                    "size_bytes",
                    "sha256",
                )
            }
        )
