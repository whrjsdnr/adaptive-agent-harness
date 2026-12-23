"""Static, target-tagged uv-lock and local wheel resolution. No downloads/imports."""

import hashlib
import stat
import tomllib
import zipfile
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.tags import parse_tag
from packaging.utils import canonicalize_name, canonicalize_version, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts import AgentProfile, TargetProfile
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.distributions import (
    DistributionVariant,
    HardwareEnvironmentOption,
    HardwareResolutionPlan,
    PackageHardwareEvidence,
)
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    CompatibilityUnitResult,
    DependencyEdge,
    DependencyReconciliation,
    DependencyResolution,
    DistributionMetadata,
    EnvironmentCandidate,
    EnvironmentResolutionPlan,
    EnvironmentSearchOption,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.harness import (
    reject_credentials,
    relative_source_path,
)
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
    DistributionSourceApproval,
    PthAnalysis,
    PthExceptionApproval,
    PthStartupValidation,
    PublicCertificateStaticApproval,
)
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import read_regular

from .wheel_policy import (
    analyze_pth,
    authorize_packaging_content,
    authorize_pth,
    validate_cached_provenance,
    validate_distribution_request,
)


def read_distribution_metadata(root: Path, relative: str) -> DistributionMetadata:
    """Read cache evidence only; never reference another environment's site-packages."""
    if "site-packages" in (root / relative).parts:
        raise ValueError("EXISTING_SITE_PACKAGES_FORBIDDEN")
    raw, _ = read_regular(root.absolute(), relative, 2 * 1024**2)
    msg = BytesParser().parsebytes(raw)
    requirements = tuple(msg.get_all("Requires-Dist", []))
    if any(Requirement(value).url for value in requirements):
        raise ValueError("METADATA_DIRECT_DEPENDENCY_FORBIDDEN")
    return DistributionMetadata(
        name=canonicalize_name(msg["Name"]),
        version=str(Version(msg["Version"])),
        requires_python=msg.get("Requires-Python"),
        requirements=requirements,
        provides_extras=tuple(msg.get_all("Provides-Extra", [])),
        sha256=hashlib.sha256(raw).hexdigest(),
        reference=str(root / relative),
        origin="UNBOUND_CACHE",
    )


def project_metadata(raw: bytes, reference: str) -> DistributionMetadata:
    """Interpret PEP 621 literal metadata without executing a build backend."""
    document = tomllib.loads(raw.decode())["project"]
    if document.get("dynamic"):
        raise ValueError("DYNAMIC_PROJECT_METADATA_UNSUPPORTED")
    requirements = list(document.get("dependencies", []))
    optional = document.get("optional-dependencies", {})
    for extra, values in optional.items():
        for value in values:
            req = Requirement(value)
            marker = f"({req.marker}) and " if req.marker else ""
            req.marker = None
            requirements.append(str(req) + "; " + marker + f"extra == '{extra}'")
    if any(Requirement(value).url for value in requirements):
        raise ValueError("PROJECT_DIRECT_DEPENDENCY_FORBIDDEN")
    return DistributionMetadata(
        name=canonicalize_name(document["name"]),
        version=str(Version(document["version"])),
        requires_python=document.get("requires-python"),
        requirements=tuple(requirements),
        provides_extras=tuple(optional),
        sha256=hashlib.sha256(raw).hexdigest(),
        reference=reference,
        origin="PROJECT",
    )


def _marker_key(nodes):
    """Normalize boolean grouping without changing AND/OR precedence or comparisons."""

    def combine(operator, children):
        flattened = []
        for child in children:
            if child[0] == operator:
                flattened.extend(child[1])
            else:
                flattened.append(child)
        if len(flattened) == 1:
            return flattened[0]
        return (operator, tuple(sorted(flattened)))

    groups, current = [], []
    for node in nodes:
        if node == "or":
            groups.append(combine("and", current))
            current = []
        elif node != "and":
            current.append(
                _marker_key(node)
                if isinstance(node, list)
                else ("comparison", tuple((type(part).__name__, str(part)) for part in node))
            )
    groups.append(combine("and", current))
    return combine("or", groups)


def requirement_semantic_key(value):
    from packaging.requirements import Requirement

    r = Requirement(value)
    return (
        canonicalize_name(r.name),
        tuple(sorted({canonicalize_name(x) for x in r.extras})),
        tuple(
            sorted(
                (
                    s.operator,
                    s.version
                    if s.operator == "==="
                    else canonicalize_version(s.version, strip_trailing_zero=s.operator != "~="),
                )
                for s in r.specifier
            )
        ),
        r.url or "",
        _marker_key(r.marker._markers) if r.marker else (),
    )


def metadata_semantically_equal(left: DistributionMetadata, right: DistributionMetadata) -> bool:
    """Metadata agreement only; SHA/provenance/ABI approval remains a separate gate."""
    from packaging.specifiers import SpecifierSet

    return (
        canonicalize_name(left.name) == canonicalize_name(right.name)
        and Version(left.version) == Version(right.version)
        and SpecifierSet(left.requires_python or "") == SpecifierSet(right.requires_python or "")
        and sorted(requirement_semantic_key(r) for r in left.requirements)
        == sorted(requirement_semantic_key(r) for r in right.requirements)
        and sorted(canonicalize_name(e) for e in left.provides_extras)
        == sorted(canonicalize_name(e) for e in right.provides_extras)
    )


def canonical_version_map(values: dict[str, str]) -> dict[str, str]:
    """Do not silently overwrite conflicting aliases such as foo_bar/foo-bar."""
    result = {}
    for name, value in values.items():
        key = canonicalize_name(name)
        if key in result and Version(result[key]) != Version(value):
            raise ValueError("AMBIGUOUS_CANONICAL_PACKAGE_VERSION")
        result.setdefault(key, value)
    return result


@dataclass(frozen=True)
class LocalWheel:
    artifact: WheelArtifact
    requirements: tuple[str, ...]
    requires_python: str | None = None
    agent_source_sha256: str | None = None
    provides_extras: tuple[str, ...] = ()


@dataclass(frozen=True)
class WheelAudit:
    """Archive/metadata evidence only; never installation or startup authority."""

    distribution: LocalWheel
    startup_hooks: tuple[PthAnalysis, ...]
    policy_findings: tuple[str, ...] = ()
    installation_authorized: Literal[False] = False


def audit_wheel(
    root: Path,
    filename: str,
    *,
    expected: WheelArtifact,
    max_bytes: int = 4 * 1024**3,
    certificate_approval: PublicCertificateStaticApproval | None = None,
    static_environment_sha256: str | None = None,
    collect_policy_blocks: bool = False,
) -> WheelAudit:
    """Inspect pinned original metadata even when startup policy blocks installation.

    Reuse the full archive/path/hash/metadata/tag checks without executing hooks
    or manufacturing exceptions. Every installer still calls inspect_wheel.
    """
    hooks: list[PthAnalysis] = []
    findings: list[str] = []
    distribution = _inspect_wheel(
        root,
        filename,
        expected=expected,
        max_bytes=max_bytes,
        _startup_audit=hooks,
        _policy_audit=findings,
        _static_certificate_approval=certificate_approval,
        _static_environment_sha256=static_environment_sha256,
        _static_policy_collection=collect_policy_blocks,
    )
    return WheelAudit(distribution, tuple(hooks), tuple(findings))


def inspect_wheel(
    root: Path,
    filename: str,
    *,
    max_bytes: int = 4 * 1024**3,
    agent: AgentProfile | None = None,
    expected: WheelArtifact | None = None,
    pth_approvals: tuple[PthExceptionApproval, ...] = (),
    startup_validations: tuple[PthStartupValidation, ...] = (),
    runtime_sha256: str | None = None,
    credential_reviews: tuple[CredentialContentReview, ...] = (),
    credential_approvals: tuple[CredentialContentApproval, ...] = (),
) -> LocalWheel:
    return _inspect_wheel(
        root,
        filename,
        max_bytes=max_bytes,
        agent=agent,
        expected=expected,
        pth_approvals=pth_approvals,
        startup_validations=startup_validations,
        runtime_sha256=runtime_sha256,
        credential_reviews=credential_reviews,
        credential_approvals=credential_approvals,
    )


def _inspect_wheel(
    root: Path,
    filename: str,
    *,
    max_bytes: int = 4 * 1024**3,
    agent: AgentProfile | None = None,
    expected: WheelArtifact | None = None,
    pth_approvals: tuple[PthExceptionApproval, ...] = (),
    startup_validations: tuple[PthStartupValidation, ...] = (),
    runtime_sha256: str | None = None,
    credential_reviews: tuple[CredentialContentReview, ...] = (),
    credential_approvals: tuple[CredentialContentApproval, ...] = (),
    _startup_audit: list[PthAnalysis] | None = None,
    _policy_audit: list[str] | None = None,
    _static_certificate_approval: PublicCertificateStaticApproval | None = None,
    _static_environment_sha256: str | None = None,
    _static_policy_collection: bool = False,
) -> LocalWheel:
    if _static_policy_collection and (
        _startup_audit is None
        or _policy_audit is None
        or agent is not None
        or _static_certificate_approval is not None
    ):
        raise ValueError("QUARANTINE_DIAGNOSTIC_AUDIT_ONLY_NO_EXCEPTIONS")
    if _static_certificate_approval is not None:
        from .public_certificate import require_wheel

        if _startup_audit is None or _policy_audit is None or agent is not None:
            raise ValueError("PUBLIC_CERTIFICATE_STATIC_AUDIT_ONLY")
        require_wheel(_static_certificate_approval, expected, _static_environment_sha256)
    relative_source_path(filename)
    if Path(filename).name != filename:
        raise ValueError("WHEEL_BASENAME_REQUIRED")
    name, version, _, filename_tags = parse_wheel_filename(filename)
    if expected is not None:
        expected = WheelArtifact.model_validate_json(expected.model_dump_json())
        if expected.filename != filename:
            raise ValueError("WHEEL_FILENAME_MISMATCH")
        if expected.source_url:
            validate_cached_provenance(expected)
    with regular_file(root.absolute(), filename) as stream:
        size = 0
        digest = hashlib.sha256()
        while chunk := stream.read(1024**2):
            size += len(chunk)
            if size > max_bytes:
                raise ValueError("WHEEL_SIZE_LIMIT")
            digest.update(chunk)
        if expected and (size != expected.size_bytes or digest.hexdigest() != expected.sha256):
            raise ValueError("WHEEL_HASH_OR_SIZE_MISMATCH")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > 200000 or sum(e.file_size for e in entries) > 8 * 1024**3:
                raise ValueError("WHEEL_EXPANSION_LIMIT")
            if len({e.filename for e in entries}) != len(entries):
                raise ValueError("WHEEL_DUPLICATE_ENTRY")
            pth = []
            for entry in entries:
                if _static_policy_collection:
                    from adaptive_agent_harness.runtime.installation_files import relative

                    relative(entry.filename.rstrip("/"))
                    mode = entry.external_attr >> 16
                    if stat.S_ISLNK(mode) or (
                        stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))
                    ):
                        raise ValueError("WHEEL_UNSAFE_ARCHIVE_TYPE")
                path_blocked = False
                if (
                    _static_certificate_approval is not None
                    and entry.filename == _static_certificate_approval.member_path
                ):
                    from .public_certificate import require_member

                    if entry.file_size != _static_certificate_approval.member_bytes:
                        raise ValueError("PUBLIC_CERTIFICATE_MEMBER_CHANGED")
                    require_member(
                        _static_certificate_approval,
                        entry.filename,
                        archive.read(entry),
                        mode=entry.external_attr >> 16,
                    )
                else:
                    try:
                        relative_source_path(entry.filename.rstrip("/"))
                    except ValueError:
                        if not _static_policy_collection:
                            raise
                        path_blocked = True
                        _policy_audit.append(
                            "PATH_POLICY_REJECTED:member-sha256="
                            + hashlib.sha256(entry.filename.encode()).hexdigest()
                        )
                if Path(entry.filename).suffix.lower() in (
                    ".py",
                    ".pyi",
                    ".h",
                    ".hpp",
                    ".c",
                    ".cc",
                    ".cpp",
                    ".rs",
                    ".json",
                    ".toml",
                    ".yaml",
                    ".yml",
                    ".cfg",
                    ".ini",
                    ".md",
                    ".pth",
                ):
                    if entry.file_size > 16 * 1024**2:
                        if not _static_policy_collection:
                            raise ValueError("WHEEL_TEXT_SCAN_LIMIT")
                        _policy_audit.append(
                            "CONTENT_SCAN_SIZE_UNKNOWN:member-sha256="
                            + hashlib.sha256(entry.filename.encode()).hexdigest()
                        )
                        continue
                    try:
                        if (
                            _static_certificate_approval is not None
                            and entry.filename == _static_certificate_approval.test_marker_path
                        ):
                            from .public_certificate import require_test_marker

                            require_test_marker(
                                _static_certificate_approval,
                                entry.filename,
                                archive.read(entry),
                                mode=entry.external_attr >> 16,
                            )
                        else:
                            authorize_packaging_content(
                                entry.filename,
                                archive.read(entry),
                                name=name,
                                version=str(version),
                                wheel_sha256=digest.hexdigest(),
                                runtime_sha256=runtime_sha256,
                                reviews=credential_reviews,
                                approvals=credential_approvals,
                            )
                    except ValueError:
                        if _policy_audit is None:
                            raise
                        # Record only a relative member reference, never content or exception text.
                        try:
                            reference = reject_credentials(entry.filename)
                        except ValueError:
                            reference = (
                                "member-sha256="
                                + hashlib.sha256(entry.filename.encode()).hexdigest()
                            )
                        _policy_audit.append("CONTENT_POLICY_REJECTED:" + reference)
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise ValueError("WHEEL_EXTERNAL_PATH_OR_STARTUP_HOOK")
                if Path(entry.filename).name in (
                    "sitecustomize.py",
                    "usercustomize.py",
                    "_virtualenv.py",
                ):
                    if not _static_policy_collection:
                        raise ValueError("WHEEL_EXTERNAL_PATH_OR_STARTUP_HOOK")
                    _policy_audit.append(
                        "STARTUP_MODULE_REVIEW_REQUIRED:member-sha256="
                        + hashlib.sha256(entry.filename.encode()).hexdigest()
                    )
                if entry.filename.lower().endswith(".pth"):
                    if _static_policy_collection and (path_blocked or entry.file_size > 65536):
                        _policy_audit.append(
                            "PTH_POLICY_REVIEW_REQUIRED:member-sha256="
                            + hashlib.sha256(entry.filename.encode()).hexdigest()
                        )
                        continue
                    if entry.file_size > 65536:
                        raise ValueError("PTH_SIZE_LIMIT")
                    pth.append(analyze_pth(entry.filename, archive.read(entry)))
            if _startup_audit is None:
                authorize_pth(
                    tuple(pth),
                    name=name,
                    version=str(version),
                    wheel_sha256=digest.hexdigest(),
                    approvals=pth_approvals,
                    validations=startup_validations,
                    runtime_sha256=runtime_sha256,
                )
            else:
                _startup_audit.extend(pth)
            metadata = [
                e
                for e in entries
                if len(Path(e.filename).parts) == 2 and e.filename.endswith(".dist-info/METADATA")
            ]
            if len(metadata) != 1 or metadata[0].file_size > 2 * 1024**2:
                raise ValueError("WHEEL_METADATA_REQUIRED")
            msg = BytesParser().parsebytes(archive.read(metadata[0]))
            metadata_digest = hashlib.sha256(archive.read(metadata[0])).hexdigest()
            dist_name, dist_version = Path(metadata[0].filename).parts[0][:-10].rsplit("-", 1)
            if canonicalize_name(dist_name) != name or Version(dist_version) != version:
                raise ValueError("WHEEL_METADATA_IDENTITY_MISMATCH")
            if expected and metadata_digest != expected.metadata_sha256:
                raise ValueError("WHEEL_METADATA_HASH_MISMATCH")
            wheel_entries = [
                e
                for e in entries
                if len(Path(e.filename).parts) == 2 and e.filename.endswith(".dist-info/WHEEL")
            ]
            if expected or wheel_entries:
                if len(wheel_entries) != 1 or wheel_entries[0].file_size > 65536:
                    raise ValueError("WHEEL_TAG_METADATA_REQUIRED")
                wheel_msg = BytesParser().parsebytes(archive.read(wheel_entries[0]))
                internal_tags = set().union(*(parse_tag(t) for t in wheel_msg.get_all("Tag", [])))
                if (
                    Path(wheel_entries[0].filename).parent != Path(metadata[0].filename).parent
                    or internal_tags != filename_tags
                    or not wheel_msg.get("Wheel-Version", "").startswith("1.")
                ):
                    raise ValueError("WHEEL_INTERNAL_TAG_MISMATCH")
            if canonicalize_name(msg["Name"]) != name or Version(msg["Version"]) != version:
                raise ValueError("WHEEL_METADATA_IDENTITY_MISMATCH")
            requirements = tuple(msg.get_all("Requires-Dist", []))
            for value in requirements:
                if Requirement(value).url:
                    raise ValueError("WHEEL_DIRECT_DEPENDENCY_FORBIDDEN")
            if agent is not None:
                source_expected = {
                    n.removeprefix("src/"): h
                    for n, h in agent.source.file_hashes.items()
                    if n.startswith("src/") and n.endswith(".py")
                }
                actual = {
                    e.filename
                    for e in entries
                    if e.filename.endswith(".py") and ".dist-info/" not in e.filename
                }
                if not source_expected or actual != set(source_expected):
                    raise ValueError("AGENT_WHEEL_SOURCE_INVENTORY_MISMATCH")
                for source_name, source_digest in source_expected.items():
                    item = archive.getinfo(source_name)
                    if (
                        item.file_size > 2 * 1024**2
                        or hashlib.sha256(archive.read(item)).hexdigest() != source_digest
                    ):
                        raise ValueError("AGENT_WHEEL_SOURCE_MISMATCH")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest.hexdigest():
            raise ValueError("WHEEL_CHANGED_DURING_INSPECTION")
    return LocalWheel(
        expected
        or WheelArtifact(
            name=name,
            version=str(version),
            filename=filename,
            sha256=digest.hexdigest(),
            size_bytes=size,
            origin="LOCAL",
            metadata_sha256=metadata_digest,
        ),
        requirements,
        msg.get("Requires-Python"),
        agent.source.content_sha256 if agent else None,
        tuple(msg.get_all("Provides-Extra", [])),
    )


class EnvironmentDependencyResolver:
    def search_hardware(
        self,
        agent: AgentProfile,
        target: TargetProfile,
        *,
        context: CompatibilityTarget,
        locks: tuple[bytes, ...],
        metadata: tuple[DistributionMetadata, ...],
        variants: tuple[DistributionVariant, ...],
        options: tuple[HardwareEnvironmentOption, ...],
        hardware_evidence: tuple[PackageHardwareEvidence, ...] = (),
        extra_requirements: tuple[str, ...] = (),
        current_versions: dict[str, str] | None = None,
        available_wheels: tuple[WheelArtifact, ...] = (),
        max_search_steps: int = 1000,
    ) -> HardwareResolutionPlan:
        """Plan distributions using TargetProfile facts; never download or install."""
        from .distributions import search_hardware

        return search_hardware(
            self,
            agent,
            target,
            context=context,
            locks=locks,
            metadata=metadata,
            variants=variants,
            options=options,
            hardware_evidence=hardware_evidence,
            extra_requirements=extra_requirements,
            current_versions=current_versions,
            available_wheels=available_wheels,
            max_search_steps=max_search_steps,
        )

    def search(
        self,
        agent: AgentProfile,
        *,
        locks: tuple[bytes, ...],
        metadata: tuple[DistributionMetadata, ...],
        options: tuple[EnvironmentSearchOption, ...],
        current_python: str,
        current_versions: dict[str, str],
        max_search_steps: int = 1000,
        available_wheels: tuple[WheelArtifact, ...] = (),
    ) -> EnvironmentResolutionPlan:
        """Plan only: finite caller-declared interfaces and recorded metadata versions.

        A static-compatible result does not grant installation or execution authority.
        Agent requirements remain mandatory in every unit that imports its package.
        """
        if not 1 <= len(options) <= 32 or len({o.candidate_id for o in options}) != len(options):
            raise ValueError("INVALID_COMPATIBILITY_OPTIONS")
        if not 1 <= max_search_steps <= 10000:
            raise ValueError("INVALID_RESOLUTION_SEARCH_BUDGET")
        if not 1 <= len(locks) <= 32 or len(metadata) > 4096:
            raise ValueError("COMPATIBILITY_INPUT_LIMIT")
        options = tuple(
            EnvironmentSearchOption.model_validate_json(o.model_dump_json()) for o in options
        )
        current_versions = canonical_version_map(current_versions)
        acquired = {(w.filename, w.sha256) for w in available_wheels}
        packages = {}
        for raw in locks:
            rows = tomllib.loads(raw.decode()).get("package", [])
            if len(rows) > 2000:
                raise ValueError("LOCK_PACKAGE_LIMIT")
            for row in rows:
                key = (canonicalize_name(row["name"]), row.get("version"))
                if key in packages:
                    old = packages[key]
                    if old.get("dependencies", []) != row.get("dependencies", []):
                        raise ValueError("AMBIGUOUS_LOCK_GRAPH")
                    wheels = {w["url"].rsplit("/", 1)[-1]: w for w in old.get("wheels", [])}
                    for wheel in row.get("wheels", []):
                        filename = wheel["url"].rsplit("/", 1)[-1]
                        if filename in wheels and (
                            wheels[filename]["hash"],
                            wheels[filename]["size"],
                        ) != (wheel["hash"], wheel["size"]):
                            raise ValueError("AMBIGUOUS_LOCK_WHEEL")
                        wheels[filename] = wheel
                    packages[key] = old | {"wheels": list(wheels.values())}
                else:
                    packages[key] = row
        candidates = []
        remaining = max_search_steps
        for option in options:
            if option.agent_source_sha256 != agent.source.content_sha256:
                raise ValueError("COMPATIBILITY_SOURCE_MISMATCH")
            reasons, reports, notes = [], [], []
            if option.agent_modification_required:
                reasons.append("AGENT_SOURCE_MODIFICATION_NOT_ALLOWED")
            if option.preserves_required_features != "YES":
                reasons.append("REQUIRED_FEATURES_NOT_PRESERVED_OR_UNCONFIRMED")
            if option.strategy in ("OPTIONAL_BACKEND", "SPLIT") and not option.interface_evidence:
                reasons.append("CALL_PATH_EVIDENCE_REQUIRED")
            if option.strategy == "SPLIT" and option.split_boundary is None:
                reasons.append("SPLIT_COMMUNICATION_CONTRACT_REQUIRED")
            for unit in option.units:
                if not unit.imports_agent and not option.interface_evidence:
                    reasons.append("STANDALONE_WORKER_EVIDENCE_REQUIRED")
                profile = agent
                if not unit.imports_agent:
                    # Explicit independent worker roots; never remove Agent constraints
                    # from a unit which imports Agent code.
                    profile = agent.model_copy(
                        update={
                            "dependencies": (),
                            "requirements": agent.requirements.model_copy(
                                update={
                                    "python_specifier": type(agent.requirements.python_specifier)()
                                }
                            ),
                        }
                    )
                if remaining <= 0:
                    result = DependencyReconciliation(
                        status="SEARCH_LIMIT",
                        search_steps=0,
                        reasons=("RESOLUTION_SEARCH_BUDGET_EXHAUSTED",),
                    )
                else:
                    result = self.reconcile(
                        profile,
                        locks=locks,
                        metadata=metadata,
                        python_version=unit.target.python_version,
                        compatible_tags=unit.target.compatible_tags,
                        extra_requirements=unit.requirements,
                        static_target=unit.target,
                        max_search_steps=remaining,
                    )
                    remaining -= result.search_steps
                selected = result.selected_versions
                if not selected:
                    notes.append("DEPENDENCY_DIFF_AND_ARCHIVE_INVENTORY_UNRESOLVED:" + unit.name)
                diff = (
                    {
                        n: (current_versions.get(n), selected.get(n))
                        for n in sorted(set(current_versions) | set(selected))
                        if current_versions.get(n) != selected.get(n)
                    }
                    if selected
                    else {}
                )
                wheels, builds, unknowns = [], [], []
                for name, version in sorted(selected.items()):
                    package = packages[(name, version)]
                    source = package.get("source", {})
                    if "editable" in source or "virtual" in source or "directory" in source:
                        builds.append(name + "==" + version)
                    ranked = []
                    ranks = {tag: i for i, tag in enumerate(unit.target.compatible_tags)}
                    for entry in package.get("wheels", []):
                        filename = unquote(urlsplit(entry["url"]).path.rsplit("/", 1)[-1])
                        rank = min(
                            (
                                ranks[str(t)]
                                for t in parse_wheel_filename(filename)[3]
                                if str(t) in ranks
                            ),
                            default=None,
                        )
                        if rank is not None:
                            ranked.append((rank, filename, entry))
                    if ranked:
                        _, filename, entry = min(ranked, key=lambda v: (v[0], v[1]))
                        wheels.append(
                            WheelArtifact(
                                name=name,
                                version=version,
                                filename=filename,
                                sha256=entry["hash"].removeprefix("sha256:"),
                                size_bytes=entry["size"],
                                source_url=entry["url"],
                            )
                        )
                    elif not any(b == name + "==" + version for b in builds):
                        unknowns.append("COMPATIBLE_WHEEL_REQUIRED:" + name)
                reports.append(
                    CompatibilityUnitResult(
                        unit=unit,
                        reconciliation=result,
                        dependency_diff=diff,
                        required_wheels=tuple(wheels),
                        new_downloads=tuple(
                            w for w in wheels if (w.filename, w.sha256) not in acquired
                        ),
                        wheel_builds=tuple(builds),
                        unknowns=tuple(unknowns),
                    )
                )
            states = {r.reconciliation.status for r in reports}
            status = (
                "CONFLICT"
                if "CONFLICT" in states
                else "BLOCKED"
                if reasons
                else "NEEDS_EVIDENCE"
                if states != {"SATISFIABLE"} or any(r.unknowns for r in reports)
                else "STATIC_COMPATIBLE"
            )
            refs = set(option.interface_evidence)
            refs.update(e.reference for r in reports for e in r.reconciliation.edges)
            reasons.extend(r for report in reports for r in report.reconciliation.reasons)
            reasons.extend(notes)
            candidates.append(
                EnvironmentCandidate(
                    option=option,
                    status=status,
                    units=tuple(reports),
                    python_changes=tuple(
                        f"{u.name}: {current_python} -> {u.target.python_version}"
                        for u in option.units
                        if u.target.python_version != current_python
                    ),
                    evidence_references=tuple(sorted(refs)),
                    reasons=tuple(sorted(set(reasons))),
                    risks=(
                        "NATIVE_ABI_AND_SHARED_LIBRARIES_NOT_EXECUTION_TESTED",
                        "CPU_RAM_DISK_AND_VALIDATION_COST_UNMEASURED",
                        "FUNCTIONAL_AND_POLICY_EQUIVALENCE_NOT_EXECUTION_TESTED",
                        "RUNTIME_AVAILABILITY_AND_TARGET_COMPATIBILITY_REQUIRE_VALIDATION",
                    )
                    + (
                        ("IPC_SERIALIZATION_LATENCY_AND_PRIVATE_FILE_LIFECYCLE_REQUIRE_VALIDATION",)
                        if option.strategy == "SPLIT"
                        else ()
                    ),
                    declared_wheel_bytes=sum(
                        w.size_bytes for r in reports for w in r.required_wheels
                    ),
                )
            )
        eligible = [c for c in candidates if c.status == "STATIC_COMPATIBLE"]
        # Least structural change first, then fewer acquisitions; not a performance prediction.
        best = min(
            eligible,
            key=lambda c: (
                len(c.units),
                len(c.python_changes),
                sum(len(r.dependency_diff) for r in c.units),
                c.declared_wheel_bytes,
                c.option.candidate_id,
            ),
            default=None,
        )
        return EnvironmentResolutionPlan(
            agent_source_sha256=agent.source.content_sha256,
            lock_sha256=tuple(hashlib.sha256(raw).hexdigest() for raw in locks),
            metadata_sha256={
                canonicalize_name(m.name) + "==" + m.version: m.sha256 for m in metadata
            },
            status="PLAN_AVAILABLE" if best else "BLOCKED",
            candidates=tuple(candidates),
            recommended_candidate_id=best.option.candidate_id if best else None,
            installation_steps=(
                "Review exact dependency diff, source and metadata hashes",
                "Approve missing metadata/acquisition separately; pin wheel and runtime hashes",
                "Build source wheels and create a new isolated environment only after approval",
            ),
            validation_steps=(
                "Verify wheel metadata closure, Python tags, ABI and read-only source/model hashes",
                "Approve and run imports, model loading, inference and runtime gates in order",
                "Compare functional/security equivalence before benchmarking or optimization",
            ),
            rollback_steps=(
                "Never alter the original Agent, models or prior environments",
                "Retain failure evidence; clean only the new managed candidate after identity checks",
                "Do not activate or automatically retry an unvalidated environment",
            ),
            approval_required=(
                "Metadata discovery/download with exact URL and byte limits",
                "Pinned package installation and source wheel builds",
                "Docker image build and each Agent validation execution scope",
            ),
        )

    def reconcile(
        self,
        agent: AgentProfile,
        *,
        locks: tuple[bytes, ...],
        python_version: str,
        compatible_tags: tuple[str, ...],
        metadata: tuple[DistributionMetadata, ...],
        extra_requirements: tuple[str, ...] = (),
        local_wheels: tuple[LocalWheel, ...] = (),
        max_search_steps: int = 1000,
        static_target: CompatibilityTarget | None = None,
    ) -> DependencyReconciliation:
        """Bounded constraint search over recorded versions, preserving lock order.

        Lock edges do not encode full Requires-Dist bounds. Missing/unbound
        metadata stays explicit and cannot establish installation success.
        """
        from packaging.specifiers import SpecifierSet

        if not 1 <= max_search_steps <= 10000:
            raise ValueError("INVALID_RESOLUTION_SEARCH_BUDGET")
        # A runtime snapshot binding is static evidence, never an installer input.
        if static_target is None and any(m.origin == "BOUND_RUNTIME" for m in metadata):
            raise ValueError("RUNTIME_BINDING_STATIC_RESOLUTION_ONLY")
        # Reuse target/lock validation and wheel provenance rules.
        if static_target is None:
            self.resolve(
                agent,
                locks=locks,
                python_version=python_version,
                compatible_tags=compatible_tags,
                extra_requirements=extra_requirements,
                local_wheels=local_wheels,
            )
        else:
            if (python_version, compatible_tags) != (
                static_target.python_version,
                static_target.compatible_tags,
            ):
                raise ValueError("STATIC_TARGET_MISMATCH")
            if agent.requirements.python_specifier.value and Version(
                python_version
            ) not in SpecifierSet(agent.requirements.python_specifier.value):
                return DependencyReconciliation(
                    status="CONFLICT",
                    search_steps=0,
                    reasons=(
                        "AGENT_PYTHON_INCOMPATIBLE:" + agent.requirements.python_specifier.value,
                    ),
                )
        available = {}
        packages = {}
        for raw in locks:
            rows = tomllib.loads(raw.decode()).get("package", [])
            if len(rows) > 2000:
                raise ValueError("LOCK_PACKAGE_LIMIT")
            for package in rows:
                name = canonicalize_name(package["name"])
                version = package.get("version")
                if version:
                    if version not in available.setdefault(name, []):
                        available[name].append(version)
                    packages.setdefault((name, version), package)
        observed = {}
        for item in metadata:
            item = DistributionMetadata.model_validate_json(item.model_dump_json())
            key = (canonicalize_name(item.name), item.version)
            if key in observed and (
                observed[key].sha256 != item.sha256
                or not metadata_semantically_equal(observed[key], item)
            ):
                raise ValueError("AMBIGUOUS_DISTRIBUTION_METADATA")
            observed[key] = item
        roots = []
        for dep in agent.dependencies:
            if dep.direct_reference:
                raise ValueError("DIRECT_DEPENDENCY_REQUIRES_REVIEW")
            roots.append(
                dep.name
                + ("[" + ",".join(dep.extras) + "]" if dep.extras else "")
                + dep.specifier
                + ("; " + dep.marker if dep.marker else "")
            )
        roots.extend(extra_requirements)
        environment = default_environment() | {
            "python_version": ".".join(python_version.split(".")[:2]),
            "python_full_version": python_version,
            "sys_platform": "linux",
            "os_name": "posix",
            "platform_system": "Linux",
            "platform_machine": "x86_64",
            "implementation_name": "cpython",
            "implementation_version": python_version,
        }
        if static_target:
            platform = static_target.sys_platform
            environment.update(
                sys_platform=platform,
                os_name="nt" if platform == "win32" else "posix",
                platform_system={"linux": "Linux", "win32": "Windows", "darwin": "Darwin"}[
                    platform
                ],
                platform_machine=static_target.architecture,
            )
            for field in ("os", "architecture"):
                expected = getattr(agent.requirements, field).value
                actual = (
                    environment["platform_system"] if field == "os" else static_target.architecture
                )
                aliases = {"amd64": "x86_64", "arm64": "aarch64", "windows": "windows"}
                if expected and aliases.get(expected.lower(), expected.lower()) != aliases.get(
                    actual.lower(), actual.lower()
                ):
                    return DependencyReconciliation(
                        status="CONFLICT",
                        search_steps=0,
                        reasons=("AGENT_TARGET_INCOMPATIBLE:" + field,),
                    )
        steps = 0
        failures = set()
        conflict_edges = []

        def graph(selected):
            pending = [("ROOT", text, ("",), "ROOT", "explicit requirements") for text in roots]
            constraints, extras, edges, unknown = {}, {}, [], set()
            expanded = set()
            while pending:
                if len(edges) > 10000:
                    raise ValueError("DEPENDENCY_GRAPH_LIMIT")
                parent, text, context, evidence, reference = pending.pop()
                req = Requirement(text)
                if req.url:
                    raise ValueError("DIRECT_DEPENDENCY_REQUIRES_REVIEW")
                if (
                    static_target
                    and req.marker
                    and any(
                        field in str(req.marker)
                        for field in ("platform_release", "platform_version")
                    )
                ):
                    # Do not substitute the development host's kernel for this target.
                    failures.add("TARGET_KERNEL_MARKER_EVIDENCE_REQUIRED:" + str(req))
                    return None
                active = not req.marker or any(
                    req.marker.evaluate(environment | {"extra": e}) for e in context
                )
                edges.append(
                    DependencyEdge(
                        parent=parent,
                        requirement=str(req),
                        active=active,
                        evidence=evidence,
                        reference=reference,
                    )
                )
                if not active:
                    continue
                name = canonicalize_name(req.name)
                constraints.setdefault(name, []).append(req.specifier)
                if len(constraints) > 256:
                    raise ValueError("DEPENDENCY_GRAPH_LIMIT")
                extras.setdefault(name, set()).update(req.extras)
                if name not in selected:
                    continue
                version = selected[name]
                key = (name, version, tuple(sorted(extras[name])))
                if key in expanded:
                    continue
                expanded.add(key)
                item = observed.get((name, version))
                if item:
                    if item.requires_python and Version(python_version) not in SpecifierSet(
                        item.requires_python
                    ):
                        failures.add(
                            "PYTHON_VERSION_INCOMPATIBLE:"
                            + name
                            + "=="
                            + version
                            + ":"
                            + item.requires_python
                        )
                        conflict_edges[:] = edges + [
                            DependencyEdge(
                                parent=name + "==" + version,
                                requirement="Requires-Python " + item.requires_python,
                                active=True,
                                evidence="METADATA",
                                reference=item.reference,
                            )
                        ]
                        return None
                    if extras[name] - set(item.provides_extras):
                        unknown.add("EXTRA_METADATA_REQUIRED:" + name)
                    deps, kind, ref = item.requirements, "METADATA", item.reference
                    if item.origin == "UNBOUND_CACHE":
                        unknown.add("WHEEL_METADATA_BINDING_REQUIRED:" + name)
                else:
                    unknown.add("REQUIRES_DIST_METADATA_REQUIRED:" + name)
                    package = packages[(name, version)]
                    rows = list(package.get("dependencies", []))
                    rows.extend(
                        d
                        for extra in extras[name]
                        for d in package.get("optional-dependencies", {}).get(extra, [])
                    )
                    deps = tuple(
                        d["name"]
                        + ("[" + ",".join(d["extra"]) + "]" if d.get("extra") else "")
                        + ("==" + d["version"] if d.get("version") else "")
                        + ("; " + d["marker"] if d.get("marker") else "")
                        for d in rows
                    )
                    kind, ref = "LOCK_EDGE", name + "==" + version
                pending.extend(
                    (name + "==" + version, text, tuple(extras[name]) or ("",), kind, ref)
                    for text in deps
                )
            return constraints, edges, unknown

        def search(selected):
            nonlocal steps
            steps += 1
            if steps > max_search_steps:
                raise OverflowError
            result = graph(selected)
            if result is None:
                return None
            constraints, edges, unknown = result
            for name, bounds in constraints.items():
                if name in selected and not all(s.contains(selected[name]) for s in bounds):
                    failures.add("UNSATISFIED_REQUIREMENT:" + name)
                    conflict_edges[:] = edges
                    return None
            unresolved = [name for name in constraints if name not in selected]
            if not unresolved:
                return selected, edges, unknown
            domains = {
                name: [
                    v
                    for v in available.get(name, ())
                    if all(s.contains(v) for s in constraints[name])
                    and (static_target is None or (name, v) in observed)
                ]
                for name in unresolved
            }
            name = min(unresolved, key=lambda n: (len(domains[n]), n))
            if name not in available:
                failures.add("MISSING_LOCK_PACKAGE:" + name)
            if (
                static_target
                and not domains[name]
                and any(
                    all(s.contains(v) for s in constraints[name]) and (name, v) not in observed
                    for v in available.get(name, ())
                )
            ):
                failures.add("VERSION_METADATA_REQUIRED:" + name)
            for version in domains[name]:
                found = search(selected | {name: version})
                if found:
                    return found
            failures.add("NO_RECORDED_COMPATIBLE_VERSION:" + name)
            if not conflict_edges:
                conflict_edges[:] = edges
            return None

        try:
            found = search({})
        except OverflowError:
            return DependencyReconciliation(
                status="SEARCH_LIMIT",
                search_steps=steps,
                reasons=("RESOLUTION_SEARCH_BUDGET_EXHAUSTED",),
            )
        if found is None:
            return DependencyReconciliation(
                status="UNKNOWN"
                if any(
                    r.startswith(
                        (
                            "MISSING_LOCK_PACKAGE:",
                            "VERSION_METADATA_REQUIRED:",
                            "TARGET_KERNEL_MARKER_EVIDENCE_REQUIRED:",
                        )
                    )
                    for r in failures
                )
                else "CONFLICT",
                search_steps=steps,
                reasons=tuple(sorted(failures)),
                edges=tuple(conflict_edges),
            )
        selected, edges, unknowns = found
        if static_target:
            # Broader runtime/OS searches never create an installable specification.
            return DependencyReconciliation(
                status="UNKNOWN" if unknowns else "SATISFIABLE",
                selected_versions=selected,
                edges=tuple(edges),
                reasons=tuple(sorted(unknowns)),
                search_steps=steps,
                alternatives={
                    n: tuple(v for v in vs if (n, v) in observed)
                    for n, vs in sorted(available.items())
                    if n in selected and len(vs) > 1
                },
            )
        pins = tuple(name + "==" + version for name, version in sorted(selected.items()))
        resolution = self.resolve(
            agent,
            locks=locks,
            python_version=python_version,
            compatible_tags=compatible_tags,
            extra_requirements=extra_requirements + pins,
            local_wheels=local_wheels,
        )
        wheels = []
        for wheel in resolution.wheels:
            item = observed.get((canonicalize_name(wheel.name), wheel.version))
            wheels.append(
                wheel.model_copy(update={"metadata_sha256": item.sha256})
                if item and item.origin != "PROJECT"
                else wheel
            )
        resolution = resolution.model_copy(
            update={
                "wheels": tuple(wheels),
                "unknowns": tuple(sorted(set(resolution.unknowns) | unknowns)),
            }
        )
        return DependencyReconciliation(
            status="UNKNOWN" if unknowns else "SATISFIABLE",
            resolution=resolution,
            selected_versions=selected,
            alternatives={
                n: tuple(vs) for n, vs in sorted(available.items()) if n in selected and len(vs) > 1
            },
            edges=tuple(edges),
            reasons=tuple(sorted(unknowns)),
            search_steps=steps,
        )

    def resolve(
        self,
        agent: AgentProfile,
        *,
        locks: tuple[bytes, ...],
        python_version: str,
        compatible_tags: tuple[str, ...],
        extra_requirements: tuple[str, ...] = (),
        local_wheels: tuple[LocalWheel, ...] = (),
        distribution_sources: tuple[DistributionSourceApproval, ...] = (),
    ) -> DependencyResolution:
        """Resolve exact locked versions; unsupported markers/targets stay explicit."""
        if not compatible_tags or not python_version.startswith("3.12."):
            raise ValueError("EXPLICIT_PYTHON_TARGET_REQUIRED")
        from packaging.specifiers import SpecifierSet

        if agent.requirements.python_specifier.value and Version(
            python_version
        ) not in SpecifierSet(agent.requirements.python_specifier.value):
            raise ValueError("AGENT_PYTHON_INCOMPATIBLE")
        packages = {}
        for data in locks:
            document = tomllib.loads(data.decode())
            if len(document.get("package", [])) > 2000:
                raise ValueError("LOCK_PACKAGE_LIMIT")
            for item in document.get("package", []):
                key = (canonicalize_name(item["name"]), item.get("version"))
                if key in packages:
                    old = packages[key]
                    # Merge identical registry entries; reject ambiguous dependency graphs.
                    if old.get("dependencies", []) != item.get("dependencies", []):
                        raise ValueError("AMBIGUOUS_LOCK_GRAPH")
                    by_name = {w["url"].rsplit("/", 1)[-1]: w for w in old.get("wheels", [])}
                    for wheel in item.get("wheels", []):
                        filename = wheel["url"].rsplit("/", 1)[-1]
                        if filename in by_name and by_name[filename]["hash"] != wheel["hash"]:
                            raise ValueError("AMBIGUOUS_LOCK_WHEEL")
                        by_name[filename] = wheel
                    old["wheels"] = list(by_name.values())
                else:
                    packages[key] = item
        local = {canonicalize_name(w.artifact.name): w for w in local_wheels}
        if len(local) != len(local_wheels):
            raise ValueError("AMBIGUOUS_LOCAL_WHEEL")
        environment = default_environment() | {
            "python_version": ".".join(python_version.split(".")[:2]),
            "python_full_version": python_version,
            "sys_platform": "linux",
            "os_name": "posix",
            "platform_machine": "x86_64",
        }
        # This first adapter explicitly supports the Linux amd64 SOC trial only.
        if not all(t.endswith(("x86_64", "any")) for t in compatible_tags):
            raise ValueError("UNSUPPORTED_RESOLUTION_TARGET")
        pending = []
        for dep in agent.dependencies:
            if dep.direct_reference:
                pending.append(
                    (None, "DIRECT_DEPENDENCY_REQUIRES_REVIEW:" + canonicalize_name(dep.name))
                )
            else:
                text = (
                    dep.name
                    + ("[" + ",".join(dep.extras) + "]" if dep.extras else "")
                    + dep.specifier
                )
                pending.append((Requirement(text + ("; " + dep.marker if dep.marker else "")), ""))
        pending += [(Requirement(value), "") for value in extra_requirements]
        root_constraints = {}
        for req, _ in pending:
            if (
                req is not None
                and not req.url
                and (not req.marker or req.marker.evaluate(environment))
            ):
                root_constraints.setdefault(canonicalize_name(req.name), []).append(req.specifier)

        def package_requirements(package, extras):
            metadata = package.get("metadata", {}).get("requires-dist")
            if metadata is not None:
                return tuple(
                    d["name"]
                    + ("[" + ",".join(d["extras"]) + "]" if d.get("extras") else "")
                    + d.get("specifier", "")
                    + ("; " + d["marker"] if d.get("marker") else "")
                    for d in metadata
                )
            rows = list(package.get("dependencies", []))
            optional = package.get("optional-dependencies", {})
            if extras - optional.keys():
                unknowns.add("EXTRA_METADATA_REQUIRED:" + package["name"])
            rows += [d for extra in extras for d in optional.get(extra, [])]
            return tuple(
                d["name"]
                + ("[" + ",".join(d["extra"]) + "]" if d.get("extra") else "")
                + ("==" + d["version"] if d.get("version") else "")
                + ("; " + d["marker"] if d.get("marker") else "")
                for d in rows
            )

        def enqueue(deps, extras):
            for dep in deps:
                parsed = Requirement(dep)
                if parsed.marker:
                    if not any(
                        parsed.marker.evaluate(environment | {"extra": e})
                        for e in (extras or ("",))
                    ):
                        continue
                    parsed.marker = None
                pending.append((parsed, ""))

        selected = {}
        expanded = set()
        missing = set()
        unknowns = set()
        selected_extras = {}
        ranks = {tag: i for i, tag in enumerate(compatible_tags)}
        while pending:
            if len(expanded) > 4096 or len(pending) > 10000:
                raise ValueError("DEPENDENCY_GRAPH_LIMIT")
            req, unknown = pending.pop()
            if req is None:
                unknowns.add(unknown)
                continue
            if req.marker and not req.marker.evaluate(environment):
                continue
            name = canonicalize_name(req.name)
            if req.url:
                unknowns.add("DIRECT_DEPENDENCY_REQUIRES_REVIEW:" + name)
                continue
            choices = [
                p
                for (n, v), p in packages.items()
                if n == name
                and v
                and req.specifier.contains(v)
                and all(s.contains(v) for s in root_constraints.get(name, ()))
            ]
            if name in selected:
                choices = [
                    p for p in choices if Version(p["version"]) == Version(selected[name].version)
                ]
            local_item = local.get(name)
            if local_item and (
                not req.specifier.contains(local_item.artifact.version)
                or not all(
                    s.contains(local_item.artifact.version) for s in root_constraints.get(name, ())
                )
            ):
                raise ValueError("LOCAL_WHEEL_VERSION_CONFLICT")
            if len(choices) != 1 and not local_item:
                missing.add("LOCK_VERSION_REQUIRED:" + name)
                continue
            package = choices[0] if len(choices) == 1 else None
            if local_item:
                wheel = local_item.artifact
                if not any(str(t) in ranks for t in parse_wheel_filename(wheel.filename)[3]):
                    missing.add("COMPATIBLE_LOCAL_WHEEL_REQUIRED:" + name)
                    continue
                if local_item.requires_python and Version(python_version) not in SpecifierSet(
                    local_item.requires_python
                ):
                    raise ValueError("WHEEL_PYTHON_INCOMPATIBLE")
                if (
                    name == canonicalize_name(agent.project_name.value or "unknown")
                    and local_item.agent_source_sha256 != agent.source.content_sha256
                ):
                    unknowns.add("AGENT_WHEEL_SOURCE_BINDING_REQUIRED:" + name)
                if package and Version(package["version"]) != Version(wheel.version):
                    raise ValueError("LOCAL_LOCK_VERSION_CONFLICT")
                deps = local_item.requirements
            elif package:
                candidates = []
                for entry in package.get("wheels", []):
                    filename = unquote(urlsplit(entry["url"]).path.rsplit("/", 1)[-1])
                    _, _, _, tags = parse_wheel_filename(filename)
                    rank = min((ranks[str(t)] for t in tags if str(t) in ranks), default=None)
                    if rank is not None:
                        candidates.append((rank, filename, entry))
                if not candidates:
                    missing.add("COMPATIBLE_WHEEL_REQUIRED:" + name)
                    key = (name, "missing-wheel", tuple(sorted(req.extras)))
                    if key not in expanded:
                        enqueue(package_requirements(package, req.extras), req.extras)
                    expanded.add(key)
                    continue
                _, filename, entry = min(candidates, key=lambda x: (x[0], x[1]))
                approvals = [a for a in distribution_sources if a.url == entry["url"]]
                if len(approvals) > 1:
                    raise ValueError("AMBIGUOUS_DISTRIBUTION_SOURCE_APPROVAL")
                wheel = WheelArtifact(
                    name=name,
                    version=package["version"],
                    filename=filename,
                    sha256=entry["hash"].removeprefix("sha256:"),
                    size_bytes=entry["size"],
                    source_url=entry["url"],
                    source_approval=approvals[0] if approvals else None,
                    metadata_sha256=approvals[0].metadata_sha256 if approvals else None,
                )
                validate_distribution_request(wheel, entry["url"])
                deps = package_requirements(package, req.extras)
            if name in selected and content_hash(
                selected[name].model_dump(mode="json")
            ) != content_hash(wheel.model_dump(mode="json")):
                raise ValueError("RESOLVED_VERSION_CONFLICT")
            selected[name] = wheel
            selected_extras[name] = tuple(
                sorted(set(selected_extras.get(name, ())).union(req.extras))
            )
            key = (name, tuple(sorted(req.extras)))
            if key in expanded:
                continue
            expanded.add(key)
            enqueue(deps, req.extras)
        return DependencyResolution(
            requirements=agent.dependencies,
            extra_requirements=extra_requirements,
            selected_extras=selected_extras,
            wheels=tuple(selected[n] for n in sorted(selected)),
            lock_sha256=tuple(hashlib.sha256(b).hexdigest() for b in locks),
            missing=tuple(sorted(missing)),
            unknowns=tuple(sorted(unknowns)),
        )


def validate_wheel_closure(
    resolution: DependencyResolution, distributions: tuple[LocalWheel, ...], *, python_version: str
) -> tuple[str, tuple[str, ...], dict[str, tuple[str, ...]]]:
    """Reuse exact METADATA constraints for installation and static batch planning."""
    from packaging.markers import Marker
    from packaging.specifiers import SpecifierSet

    versions = {canonicalize_name(w.name): w.version for w in resolution.wheels}
    env = default_environment() | {
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
        "python_version": "3.12",
        "python_full_version": python_version,
    }
    status = "SATISFIABLE"
    reasons = []
    graph = {name: set() for name in versions}
    if (
        resolution.missing
        or resolution.unknowns
        or len(distributions) != len(versions)
        or {(canonicalize_name(d.artifact.name), d.artifact.version) for d in distributions}
        != set(versions.items())
    ):
        status = "UNKNOWN"
        reasons.append("DEPENDENCY_INPUTS_INCOMPLETE")
    for dist in distributions:
        parent = canonicalize_name(dist.artifact.name)
        if parent not in versions or dist.artifact.version != versions[parent]:
            status = "CONFLICT"
            reasons.append("DISTRIBUTION_PIN_MISMATCH:" + parent)
            continue
        for raw in dist.requirements:
            req = Requirement(raw)
            extras = ("", *resolution.selected_extras.get(parent, ()))
            if req.marker and not any(req.marker.evaluate(env | {"extra": e}) for e in extras):
                continue
            name = canonicalize_name(req.name)
            graph[parent].add(name)
            if (
                req.url
                or name not in versions
                or Version(versions[name]) not in req.specifier
                or not set(req.extras).issubset(resolution.selected_extras.get(name, ()))
            ):
                status = "CONFLICT"
                reasons.append("DEPENDENCY_CONSTRAINT_UNSATISFIED:" + parent)
    for dep in resolution.requirements:
        if dep.marker and not Marker(dep.marker).evaluate(env):
            continue
        name = canonicalize_name(dep.name)
        if (
            dep.direct_reference
            or name not in versions
            or Version(versions[name]) not in SpecifierSet(dep.specifier)
            or not set(dep.extras).issubset(resolution.selected_extras.get(name, ()))
        ):
            status = "CONFLICT"
            reasons.append("ROOT_DEPENDENCY_CONSTRAINT_UNSATISFIED:" + name)
    for raw in resolution.extra_requirements:
        req = Requirement(raw)
        if req.marker and not req.marker.evaluate(env):
            continue
        name = canonicalize_name(req.name)
        if (
            req.url
            or name not in versions
            or Version(versions[name]) not in req.specifier
            or not set(req.extras).issubset(resolution.selected_extras.get(name, ()))
        ):
            status = "CONFLICT"
            reasons.append("EXTRA_ROOT_DEPENDENCY_CONSTRAINT_UNSATISFIED:" + name)
    return status, tuple(sorted(set(reasons))), {n: tuple(sorted(d)) for n, d in graph.items()}
