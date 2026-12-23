"""Pinned Phase20D inputs for the existing Wheel controller; no import-time I/O."""

import hashlib
import json
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.wheel_policy import DistributionSourceApproval
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular

OPERATION = "REAL_DRONE_37_WHEELS_ACQUISITION_STATIC_ONLY_V1"
RECOVERY_OPERATION = "REAL_DRONE_34_REMAINING_WITH_LOCAL_PACKAGING_EXACT_CERTIFI_STATIC_V1"
DIAGNOSTIC_OPERATION = "REAL_DRONE_26_PINNED_WHEELS_QUARANTINE_DIAGNOSTICS_V1"
DIAGNOSTIC_RECOVERY_OPERATION = "REAL_DRONE_15_REMAINING_METADATA_DIAGNOSTICS_V1"
PRIOR = Path("artifacts/phase20c-real-runtime-20261102/r5-final")
TOTAL = 633119731
MAX_SECONDS = 28800
EXPANDED_LIMIT = 2 * 1024**3
DISK_RESERVE = TOTAL + EXPANDED_LIMIT + 1024**3


def is_operation(operation):
    return operation in {
        OPERATION,
        RECOVERY_OPERATION,
        DIAGNOSTIC_OPERATION,
        DIAGNOSTIC_RECOVERY_OPERATION,
    }


def is_diagnostic_operation(operation):
    return operation in {DIAGNOSTIC_OPERATION, DIAGNOSTIC_RECOVERY_OPERATION}


def collection_contract(*, metadata_diagnostics=False):
    contract = {
        "scope": "PINNED_ARCHIVES_READ_ONLY_QUARANTINE_DIAGNOSTICS_ONLY",
        "content_and_native_policy_blocks": "RECORD_BLOCKED_CONTINUE_FIXED_LIST_NO_REUSE",
        "tls_sha_record_zip_path_link_ownership_audit_cleanup_failure": "HALT",
        "policy_exceptions_granted": False,
        "installation_authorized": False,
        "runtime_authorized": False,
        "additional_packages_or_urls_authorized": False,
    }

    if metadata_diagnostics:
        contract["publisher_graph_difference"] = (
            "RECORD_BLOCKED_NO_NEW_URLS_NO_INSTALL_OR_LOCK_AUTHORITY"
        )
    return contract


def diagnostic_recovery_inputs():
    """Preserve the 11 downloaded archives and the terminated 45-event session."""
    from scripts.vision_dependency_metadata import sha
    from scripts.vision_wheel_acquisition import restore

    rows, cached, bound = diagnostic_inputs()
    previous = Path("artifacts/phase20d-overnight-20261102/batch-diagnostics-recovery/review-final")
    review = previous / "execution-approval-request.json"
    if sha(review) != "830f27a6768d92068e0c3e448cadf041832d1b72fbb9e044338c6b1fcab2e805":
        raise ValueError("METADATA_RECOVERY_PREVIOUS_REVIEW_CHANGED")
    root = previous / "execution"
    proof = restore(root)
    final = json.loads((root / "final-report.json").read_bytes())
    if (
        final["status"] != "HALTED"
        or final["requests_used"] != 11
        or final["secondary_errors"]
        or proof["audit"]["events"] != 45
    ):
        raise ValueError("METADATA_RECOVERY_PREVIOUS_SESSION_CHANGED")
    preserved = {
        "receipt.json": "e61727c04beda4d69dfcb887b3e1559a1fe897d9dc81eb5066d23af2259cb96f",
        "ledger.json": "5a6aebe0b5040957d0481f3bfe1efa5941e1d996c2d7dbd2820065253a140fa2",
        "final-report.json": "793d31321710adfbf4f5bb8ab79638e76dadd44367b94074f1491d7c84759fd4",
        "audit.sqlite3": "eb9f9668e16ac88673aad53ac34c0ec94c5285cfdec0c4cddb839da67f454bb5",
    }
    for name, digest in preserved.items():
        path = root / name
        no_symlink_ancestors(path.absolute())
        if sha(path) != digest:
            raise ValueError("METADATA_RECOVERY_PREVIOUS_EVIDENCE_CHANGED")
        bound[str(path.absolute())] = digest
    for index, row in enumerate(rows[:11]):
        path = (root / "quarantine" / row["filename"]).absolute()
        no_symlink_ancestors(path)
        report_path = root / f"wheel-{index}.json"
        report = json.loads(report_path.read_bytes())
        if report["artifact"]["sha256"] != row["sha256"] or not report["record"]["record_valid"]:
            raise ValueError("METADATA_RECOVERY_CACHED_REPORT_CHANGED")
        with regular_file(path.parent, path.name) as stream:
            st = os.fstat(stream.fileno())
            if (
                st.st_uid != os.getuid()
                or st.st_nlink != 1
                or st.st_mode & 0o022
                or st.st_size != row["size_bytes"]
                or hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]
            ):
                raise ValueError("METADATA_RECOVERY_CACHED_WHEEL_CHANGED")
        cached.append({"path": str(path), "artifact": row})
        bound[str(report_path.absolute())] = sha(report_path)
    bound[str(review.absolute())] = sha(review)
    remaining = rows[11:]
    if (
        len(remaining) != 15
        or len(cached) != 33
        or sum(r["size_bytes"] for r in remaining) != 467052338
    ):
        raise ValueError("METADATA_RECOVERY_FIXED_REMAINING_BUDGET")
    return remaining, cached, bound


def diagnostic_inputs():
    """Reuse all eight files from the second HALTED session, including blocked httpx."""
    from scripts.vision_dependency_metadata import sha
    from scripts.vision_wheel_acquisition import restore

    rows, cached, bound = recovery_inputs()
    previous = Path("artifacts/phase20d-overnight-20261102/review-recovery")
    review = previous / "execution-approval-request.json"
    if sha(review) != "5a33c8dd6c8d3100612f6248aa47cf0b5ac120e8593bbaed610f171a7a6e8c97":
        raise ValueError("DIAGNOSTIC_PREVIOUS_REVIEW_CHANGED")
    root = previous / "execution"
    proof = restore(root)
    final = json.loads((root / "final-report.json").read_bytes())
    if (
        final["status"] != "HALTED"
        or final["requests_used"] != 8
        or final["secondary_errors"]
        or proof["audit"]["events"] != 32
    ):
        raise ValueError("DIAGNOSTIC_PREVIOUS_SESSION_CHANGED")
    preserved = {
        "receipt.json": "4488ef7810a271037138cc12a81efee27dc7399f03eca4e35eb02f11a4bed406",
        "ledger.json": "14d2e99a8fc411257491e9c6881f331e4b42be8a81d8a728cf5e5ad630d7c9a5",
        "final-report.json": "3407cc718a5ce5a398e08d63f14e0d341912fd8c9381f4b3a2a77db6f34839e6",
        "audit.sqlite3": "f2fb2fbb5abed04f39aa7cbae26e60f92aad8ce4eb6f88f404120f1eba9aa47d",
    }
    for name, digest in preserved.items():
        path = root / name
        no_symlink_ancestors(path.absolute())
        if sha(path) != digest:
            raise ValueError("DIAGNOSTIC_PREVIOUS_EVIDENCE_CHANGED")
        bound[str(path.absolute())] = digest
    for index, row in enumerate(rows[:8]):
        path = (root / "quarantine" / row["filename"]).absolute()
        no_symlink_ancestors(path)
        report_path = root / f"wheel-{index}.json"
        report = json.loads(report_path.read_bytes())
        if report["artifact"]["sha256"] != row["sha256"] or not report["record"]["record_valid"]:
            raise ValueError("DIAGNOSTIC_CACHED_REPORT_CHANGED")
        with regular_file(path.parent, path.name) as stream:
            st = os.fstat(stream.fileno())
            if (
                st.st_uid != os.getuid()
                or st.st_nlink != 1
                or st.st_mode & 0o022
                or st.st_size != row["size_bytes"]
                or hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]
            ):
                raise ValueError("DIAGNOSTIC_CACHED_WHEEL_CHANGED")
        cached.append({"path": str(path), "artifact": row})
        bound[str(report_path.absolute())] = sha(report_path)
    bound[str(review.absolute())] = sha(review)
    remaining = rows[8:]
    if (
        len(remaining) != 26
        or len(cached) != 22
        or sum(r["size_bytes"] for r in remaining) != 625501021
    ):
        raise ValueError("DIAGNOSTIC_FIXED_REMAINING_BUDGET")
    return remaining, cached, bound


def diagnostic_closure(reports):
    """Evaluate all original metadata while keeping policy findings non-installable."""
    import platform

    from packaging.tags import sys_tags

    from adaptive_agent_harness.contracts.environment import (
        CompatibilityTarget,
        DistributionMetadata,
    )
    from adaptive_agent_harness.contracts.profiles import AgentProfile
    from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver

    agent = AgentProfile.model_validate_json(
        Path(
            "artifacts/phase20c-real-runtime-20261102/manifests/current-agent-profile.json"
        ).read_bytes()
    )
    known = {r["artifact"]["name"]: r for r in reports}
    if len(reports) != 48 or len(known) != 48:
        raise ValueError("DIAGNOSTIC_CLOSURE_INCOMPLETE")
    supported = set(sys_tags())
    tags = tuple(
        sorted(
            {
                str(t)
                for r in reports
                for t in parse_wheel_filename(r["artifact"]["filename"])[3]
                if t in supported
            }
        )
    )
    target = CompatibilityTarget(python_version=platform.python_version(), compatible_tags=tags)
    metadata = tuple(
        DistributionMetadata(
            name=r["artifact"]["name"],
            version=r["artifact"]["version"],
            requires_python=r["requires_python"],
            requirements=tuple(r["requirements"]),
            provides_extras=tuple(r.get("provides_extras", ())),
            sha256=r["artifact"]["metadata_sha256"],
            reference=r["artifact"]["filename"],
            origin="WHEEL",
        )
        for r in reports
    )
    lock = "".join(
        "[[package]]\nname = "
        + json.dumps(r["artifact"]["name"])
        + "\nversion = "
        + json.dumps(r["artifact"]["version"])
        + "\n\n"
        for r in reports
    ).encode()
    result = EnvironmentDependencyResolver().reconcile(
        agent,
        locks=(lock,),
        python_version=target.python_version,
        compatible_tags=tags,
        metadata=metadata,
        static_target=target,
    )
    return {
        "status": "BLOCKED_NOT_INSTALLABLE",
        "scope": "48_ORIGINAL_METADATA_CONSTRAINTS_AND_QUARANTINE_POLICY_FINDINGS_ONLY",
        "constraint_result": result.model_dump(mode="json"),
        "policy_blocks": {
            name: r["policy_findings"] for name, r in known.items() if r["policy_findings"]
        },
        "dependency_lock_verified": False,
        "installation_authorized": False,
        "runtime_verified": False,
    }


def recovery_inputs():
    """Revalidate the terminated session; never resume it or download its two files."""
    from scripts.vision_dependency_metadata import sha
    from scripts.vision_wheel_acquisition import restore

    rows, local, bound = inputs()
    previous = Path("artifacts/phase20d-vision-runtime-20261102/review-acquisition")
    review = previous / "execution-approval-request.json"
    if sha(review) != "ae1ceb0d00ccb388cd09d33124bb982ed3c3ec548076086fde5dfe152c188b63":
        raise ValueError("CERTIFI_PRIOR_REVIEW_CHANGED")
    execution = previous / "execution"
    proof = restore(execution)
    final = json.loads((execution / "final-report.json").read_bytes())
    if (
        final["status"] != "HALTED"
        or final["requests_used"] != 2
        or final["secondary_errors"]
        or proof["audit"]["events"] != 16
        or proof["requests_used"] != 2
    ):
        raise ValueError("CERTIFI_PRIOR_SESSION_CHANGED")
    accepted = json.loads((execution / "wheel-0.json").read_bytes())
    if accepted["artifact"]["name"] != "anyio" or not accepted["static_artifact_verified"]:
        raise ValueError("CERTIFI_PRIOR_ANYIO_CHANGED")
    remaining = []
    for row in rows:
        if row["name"] not in {"anyio", "certifi", "packaging"}:
            remaining.append(row)
            continue
        path = (
            Path("artifacts/phase8f-r1-release-20261019/backend-acquisition-once") / row["filename"]
            if row["name"] == "packaging"
            else execution / "quarantine" / row["filename"]
        ).absolute()
        no_symlink_ancestors(path)
        with regular_file(path.parent, path.name) as stream:
            st = os.fstat(stream.fileno())
            if (
                st.st_size != row["size_bytes"]
                or st.st_uid != os.getuid()
                or st.st_nlink != 1
                or st.st_mode & 0o022
                or hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]
            ):
                raise ValueError("CERTIFI_PRIOR_ARTIFACT_CHANGED")
        local.append({"path": str(path), "artifact": row})
    if len(remaining) != 34 or sum(r["size_bytes"] for r in remaining) != 632720172:
        raise ValueError("CERTIFI_REMAINING_BUDGET_CHANGED")
    preserved = {
        "receipt.json": "87958fe6a58221a098ea385bb18d24554d852d4d686e6ba6d2314d870c96bfcd",
        "ledger.json": "f41b2710c9befc0000aba079a17fd8622f63f1817335ad8923eb5ed80aa7a313",
        "final-report.json": "e3efaec2e24df0e79d4ff80e389087516e6985cbe679df9ba83d7610e776b8d5",
        "audit.sqlite3": "c67326d48cb6007ca2faf7c51d0c133a4373a9ad517d0b036d19a49d349694fa",
        "wheel-0.json": "6b3cf0e860c30a89991b051290ba3b31c191a87fc575e79184939187c836b78a",
    }
    for filename, expected in preserved.items():
        path = execution / filename
        no_symlink_ancestors(path.absolute())
        if sha(path) != expected:
            raise ValueError("CERTIFI_PRIOR_CLOSED_EVIDENCE_CHANGED")
        bound[str(path.absolute())] = expected
    bound[str(review.absolute())] = sha(review)
    packaging_receipt = Path(
        "artifacts/phase8f-r1-release-20261019/backend-acquisition-once/receipt.json"
    ).absolute()
    no_symlink_ancestors(packaging_receipt)
    bound[str(packaging_receipt)] = sha(packaging_receipt)
    return remaining, local, bound


def certificate_environment(execution_root, commands):
    import platform

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.runtime.managed import implementation_hash

    return {
        "mode": "DEV_TEST",
        "purpose": "READ_ONLY_ARCHIVE_STATIC_AUDIT_NOT_RUNTIME_TRUST",
        "os": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "uid": os.getuid(),
        "gid": os.getgid(),
        "project": str(Path.cwd()),
        "execution_root": str(execution_root),
        "mount": "NONE_NO_EXTRACTION_NO_INSTALLATION",
        "trust_store": "UNCHANGED",
        "tls_verification": "HOST_DEFAULT_ENABLED_NOT_CERTIFI_PAYLOAD",
        "implementation_sha256": implementation_hash(),
        "commands_sha256": content_hash(commands),
    }


def certificate_contract(environment):
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.wheel_policy import PublicCertificateStaticApproval

    return {
        "status": "REQUESTED_NOT_APPROVED",
        "environment": environment,
        "environment_sha256": content_hash(environment),
        "name": "certifi",
        "version": "2026.10.23",
        "wheel_sha256": PublicCertificateStaticApproval.model_fields["wheel_sha256"].default,
        "member_path": "certifi/cacert.pem",
        "member_sha256": PublicCertificateStaticApproval.model_fields["member_sha256"].default,
        "member_bytes": 235863,
        "certificate_blocks": 118,
        "test_marker_review": {
            "path": "certifi/tests/test_certify.py",
            "sha256": "7c179d1edf37f7e912b133663735fb46c6338d5d0e5f8915d11c3bc287d227b8",
            "bytes": 467,
            "mode": "0100755_ARCHIVE_ONLY_NOT_EXECUTION_PERMISSION",
            "line": 13,
            "scope": "ONE_EXACT_ASSERTION_LITERAL_ONLY_REMAINDER_SCANNED_NO_EXECUTION",
        },
        "purpose": "ONE_WHEEL_EXACT_PEM_AND_ONE_ASSERTION_STATIC_ONLY",
        "installation_authorized": False,
        "trust_store_modification_authorized": False,
        "x509_chain_trust_verified": False,
    }


def authorized_certificate(scope, review_sha256, grants):
    """Only the exact validated controller review may map user grants to this contract."""
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.contracts.wheel_policy import PublicCertificateStaticApproval

    if scope["operation"] != RECOVERY_OPERATION or not grants:
        raise ValueError("PUBLIC_CERTIFICATE_EXPLICIT_REVIEW_REQUIRED")
    parsed = [IntegrationApproval.model_validate(g) for g in grants]
    if len(parsed) != 4 or {g.action.value for g in parsed} != {
        "SESSION_OPEN",
        "CONNECT_NETWORK",
        "INVOKE_TOOL",
        "TERMINATE_AGENT",
    }:
        raise ValueError("PUBLIC_CERTIFICATE_EXPLICIT_REVIEW_REQUIRED")
    for grant in parsed:
        if grant.review_sha256 != review_sha256:
            raise ValueError("PUBLIC_CERTIFICATE_REVIEW_SHA_MISMATCH")
        grant.require(grant.action, content_hash(scope))
    return PublicCertificateStaticApproval(
        decision="APPROVED",
        approved_by=grants[0]["approved_by"],
        expires_at=scope["expires_at"],
        review_sha256=review_sha256,
        environment_sha256=scope["certificate_static_review"]["environment_sha256"],
    )


def inputs():
    """Validate exact saved candidates, without granting source or runtime authority."""
    from scripts.vision_dependency_metadata import sha

    files = [PRIOR / "artifact-acquisition-plan.json", PRIOR / "all-candidates.json"]
    documents = []
    for path in files:
        no_symlink_ancestors(path.absolute())
        raw, _ = read_regular(path.parent, path.name, 4 * 1024**2, reject_hardlinks=True)
        documents.append(json.loads(raw))
    plan, candidates = documents
    candidates = candidates["packages"]
    if len(candidates) != 48 or len({r["name"] for r in candidates}) != 48:
        raise ValueError("DRONE_CANDIDATE_SET")
    rows = []
    reused = []
    tags = set(sys_tags())
    for candidate in candidates:
        identity = {
            k: candidate[k] for k in ("name", "version", "filename", "sha256", "size_bytes")
        }
        name, version, _, wheel_tags = parse_wheel_filename(identity["filename"])
        if (
            name != canonicalize_name(identity["name"])
            or version != Version(identity["version"])
            or not wheel_tags & tags
        ):
            raise ValueError("DRONE_WHEEL_TARGET_TAG")
        if candidate["local_reuse_candidate"]:
            identity.update(
                {k: candidate[k] for k in ("source_url", "metadata_sha256", "source_evidence")}
            )
            # Historic evidence remains evidence, never a new startup approval.
            WheelArtifact(**identity)
            source = Path(candidate["local_path"])
            no_symlink_ancestors(source)
            with regular_file(source.parent, source.name) as stream:
                st = os.fstat(stream.fileno())
                if (
                    st.st_size != identity["size_bytes"]
                    or st.st_uid != os.getuid()
                    or st.st_nlink != 1
                    or st.st_mode & 0o022
                    or hashlib.file_digest(stream, "sha256").hexdigest() != identity["sha256"]
                ):
                    raise ValueError("DRONE_LOCAL_ARTIFACT_CHANGED")
            reused.append({"path": str(source), "artifact": identity})
            continue
        url = candidate["url"]
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc not in {"files.pythonhosted.org", "download-r2.pytorch.org"}
            or parsed.query
            or parsed.fragment
            or ".." in Path(unquote(parsed.path)).parts
            or "\\" in unquote(parsed.path)
            or Path(unquote(parsed.path)).name != identity["filename"]
            or candidate.get("yanked") is not False
            or len(identity["sha256"]) != 64
            or any(c not in "0123456789abcdef" for c in identity["sha256"])
            or type(identity["size_bytes"]) is not int
            or not 0 < identity["size_bytes"] <= 256 * 1024**2
        ):
            raise ValueError("DRONE_EXACT_SOURCE_CONTRACT")
        identity.update(source_url=url, metadata_sha256=candidate["metadata_sha256"])
        if parsed.netloc == "download-r2.pytorch.org" and (
            candidate["name"] not in {"torch", "torchvision"}
            or not parsed.path.startswith("/whl/cpu/")
            or not candidate["version"].endswith("+cpu")
        ):
            raise ValueError("DRONE_CPU_SOURCE_SCOPE")
        rows.append(identity)
    if (
        len(rows) != 37
        or len(reused) != 11
        or sum(r["size_bytes"] for r in rows) != TOTAL
        or sum(r["artifact"]["size_bytes"] for r in reused) != 10573839
    ):
        raise ValueError("DRONE_BATCH_BUDGET")
    expected = [
        {
            **{k: r[k] for k in ("name", "version", "filename", "sha256", "size_bytes")},
            "url": r["source_url"],
        }
        for r in rows
    ]
    if expected != [
        {k: r[k] for k in ("name", "version", "filename", "sha256", "size_bytes", "url")}
        for r in plan["new_artifacts"]
    ]:
        raise ValueError("DRONE_PRIOR_PLAN_CHANGED")
    # Preserve all publisher bodies and earlier closure verdicts used by this plan.
    files.extend([PRIOR / "aah-resolver.json", PRIOR / "integrity-cleanup.json"])
    manifest = PRIOR / "evidence-manifest.json"
    no_symlink_ancestors(manifest.absolute())
    raw, _ = read_regular(manifest.parent, manifest.name, 4 * 1024**2, reject_hardlinks=True)
    recorded = {r["path"]: r for r in json.loads(raw)["files"]}
    for p in files:
        r = recorded[str(p)]
        if p.stat().st_size != r["bytes"] or sha(p) != r["sha256"]:
            raise ValueError("DRONE_PRIOR_EVIDENCE_CHANGED")
    files.append(manifest)
    for r in candidates:
        if not r["local_reuse_candidate"]:
            p = PRIOR.parent / r["metadata_source"]
            no_symlink_ancestors(p.absolute())
            files.append(p)
    return rows, reused, {str(p.absolute()): sha(p) for p in dict.fromkeys(files)}


def requirement_key(value):
    """Backward-compatible script API backed by the generic Resolver helper."""
    from adaptive_agent_harness.porting.dependencies import requirement_semantic_key

    return requirement_semantic_key(value)


def verify_publisher_binding(report, *, diagnostic_only=False):
    """Compare semantics; diagnostic graph differences never authorize installation."""
    from packaging.specifiers import SpecifierSet

    candidates = json.loads((PRIOR / "all-candidates.json").read_bytes())["packages"]
    row = next(r for r in candidates if r["name"] == report["artifact"]["name"])
    matches = sorted(requirement_key(r) for r in report["requirements"]) == sorted(
        requirement_key(r) for r in (row["requires_dist"] or [])
    ) and SpecifierSet(report["requires_python"] or "") == SpecifierSet(
        row["requires_python"] or ""
    )
    report["publisher_metadata_comparison"] = {
        "status": "SEMANTIC_MATCH" if matches else "BLOCKED_GRAPH_DIFFERENCE",
        "candidate_requires_dist": row["requires_dist"] or [],
        "candidate_requires_python": row["requires_python"],
        "installation_authorized": False,
    }
    if not matches:
        if not diagnostic_only:
            raise ValueError("DRONE_ORIGINAL_METADATA_GRAPH_CHANGED")
        report["policy_findings"].append("PUBLISHER_METADATA_GRAPH_DIFFERENCE")
        report["static_artifact_verified"] = False


def authorized_artifact(row, grants, expires_at):
    """Called only after the controller verifies all four exact review grants."""
    if urlsplit(row["source_url"]).netloc != "download-r2.pytorch.org":
        return row
    if not grants:
        raise ValueError("DRONE_SOURCE_EXPLICIT_GRANTS_REQUIRED")
    approval = DistributionSourceApproval(
        approved_by=grants[0]["approved_by"],
        expires_at=expires_at,
        url=row["source_url"],
        filename=row["filename"],
        size_bytes=row["size_bytes"],
        sha256=row["sha256"],
        metadata_sha256=row["metadata_sha256"],
        tags=tuple(sorted(str(t) for t in parse_wheel_filename(row["filename"])[3])),
    )
    return {**row, "source_approval": approval.model_dump(mode="json")}


def preflight(root):
    """Host observations, not a claim of container or cgroup enforcement."""
    import shutil

    mem = {
        k: int(v.split()[0]) * 1024
        for k, v in (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    }
    pressure = Path("/proc/pressure/memory").read_text()
    full = float(
        next(s for s in pressure.splitlines() if s.startswith("full ")).split()[1].split("=")[1]
    )
    if mem["MemAvailable"] < 3 * 1024**3 or full > 10:
        raise ValueError("DRONE_HOST_MEMORY_PROTECTION")
    free = shutil.disk_usage(root).free
    if free < DISK_RESERVE:
        raise ValueError("DRONE_DISK_RESERVE")
    vmstat = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
    return {
        "mem_available_bytes": mem["MemAvailable"],
        "swap_free_bytes": mem["SwapFree"],
        "memory_full_psi_avg10_percent": full,
        "host_oom_kill": int(vmstat["oom_kill"]),
        "disk_free_bytes": free,
        "minimum_free_bytes": DISK_RESERVE,
        "sampling": "REQUEST_BOUNDARIES_NOT_CONTINUOUS",
    }
