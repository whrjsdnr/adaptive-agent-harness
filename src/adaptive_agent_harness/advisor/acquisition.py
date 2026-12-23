"""Static acquisition checks. These functions confer no installation/execution authority."""

import hashlib
from urllib.parse import unquote, urlsplit

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts.laya_readiness import ModelAcquisitionFile


def select_vision_pypi_wheel(raw: bytes, name: str, version: str) -> dict:
    """Select one fixed-version CP312 Linux Wheel from saved publisher JSON.

    No request or code execution. Metadata selection is not RECORD/content/ABI
    verification, and never authorizes a download or installation.
    """
    import json

    from packaging.tags import compatible_tags, cpython_tags

    if (name, version) not in {("pandas", "2.2.2"), ("matplotlib", "3.8.4")}:
        raise ValueError("VISION_METADATA_ROOT_NOT_APPROVED")
    if len(raw) > 4 * 1024**2:
        raise ValueError("VISION_METADATA_SIZE")
    data = json.loads(raw)
    info = data["info"]
    if canonicalize_name(info["name"]) != name or info["version"] != version:
        raise ValueError("VISION_METADATA_IDENTITY")
    platforms = [f"manylinux_2_{v}_x86_64" for v in range(5, 40)] + [
        "manylinux2014_x86_64",
        "manylinux2010_x86_64",
        "manylinux1_x86_64",
    ]
    tags = set(cpython_tags((3, 12), platforms=platforms)) | set(
        compatible_tags((3, 12), interpreter="cp312", platforms=platforms)
    )
    matches = []
    for row in data["urls"]:
        if row.get("packagetype") != "bdist_wheel" or row.get("yanked") is not False:
            continue
        wn, wv, _, wt = parse_wheel_filename(row["filename"])
        if wn != name or str(wv) != version or not wt.intersection(tags):
            continue
        url = urlsplit(row["url"])
        if (
            url.scheme != "https"
            or url.hostname != "files.pythonhosted.org"
            or url.username
            or url.password
            or url.port
            or url.query
            or url.fragment
            or not url.path.startswith("/packages/")
            or "%" in url.path
            or ".." in url.path.split("/")
            or "\\" in url.path
            or url.path.rsplit("/", 1)[-1] != row["filename"]
        ):
            raise ValueError("VISION_METADATA_WHEEL_SOURCE")
        digest = row["digests"]["sha256"]
        size = row["size"]
        if (
            len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
            or type(size) is not int
            or not 0 < size <= 128 * 1024**2
        ):
            raise ValueError("VISION_METADATA_WHEEL_HASH_SIZE")
        for constraint in (info.get("requires_python"), row.get("requires_python")):
            if not constraint or Version("3.12.3") not in SpecifierSet(constraint):
                raise ValueError("VISION_METADATA_REQUIRES_PYTHON")
        requires = info.get("requires_dist")
        if not isinstance(requires, list) or len(requires) > 256:
            raise ValueError("VISION_METADATA_REQUIREMENTS_UNKNOWN")
        for requirement in requires:
            if Requirement(requirement).url:
                raise ValueError("VISION_METADATA_DIRECT_DEPENDENCY")
        matches.append(
            {
                "name": name,
                "version": version,
                "filename": row["filename"],
                "url": row["url"],
                "sha256": digest,
                "size_bytes": size,
                "requires_python": row["requires_python"],
                "requires_dist": requires,
                "tags": sorted(map(str, wt)),
                "metadata_sha256": hashlib.sha256(raw).hexdigest(),
                "origin": "PUBLISHER_JSON_NOT_ORIGINAL_WHEEL_VERIFICATION",
                "original_Wheel_RECORD_content_ABI_verified": False,
                "execution_authority": False,
            }
        )
    if len(matches) != 1:
        raise ValueError("VISION_METADATA_UNIQUE_CP312_WHEEL_REQUIRED")
    return matches[0]


def acquisition_closure(packages: list[dict], roots: tuple[str, ...]) -> dict:
    """Resolve only a pinned no-extra CPU metadata set; never query an index.

    Publisher metadata permits acquisition planning. Original Wheel metadata and
    RECORD must still be verified after acquisition, before installation review.
    Missing Requires-Python remains UNKNOWN, without preventing byte acquisition.
    """
    env = default_environment() | {
        "python_version": "3.12",
        "python_full_version": "3.12.14",
        "extra": "",
    }
    if env["sys_platform"] != "linux" or env["platform_machine"] != "x86_64":
        raise ValueError("ACQUISITION_PLATFORM_MISMATCH")
    selected = {}
    for p in packages:
        name = canonicalize_name(p["name"])
        if name in selected:
            raise ValueError("ACQUISITION_DUPLICATE_PACKAGE")
        wn, wv, _, tags = parse_wheel_filename(p["filename"])
        if wn != name or wv != Version(p["version"]) or not tags.intersection(sys_tags()):
            raise ValueError("ACQUISITION_WHEEL_IDENTITY_OR_ABI")
        if name.startswith("nvidia") or (name == "torch" and wv.local != "cpu"):
            raise ValueError("ACQUISITION_CPU_ONLY_REQUIRED")
        if p["requires_python"] and not SpecifierSet(p["requires_python"]).contains("3.12.14"):
            raise ValueError("ACQUISITION_REQUIRES_PYTHON_MISMATCH")
        if not p.get("local_path"):
            u = urlsplit(p["url"])
            if (
                u.scheme != "https"
                or u.hostname != "files.pythonhosted.org"
                or u.query
                or u.fragment
                or u.username
                or u.port
                or unquote(u.path.rsplit("/", 1)[-1]) != p["filename"]
            ):
                raise ValueError("ACQUISITION_UNAPPROVED_SOURCE")
        if len(p["sha256"]) != 64 or any(c not in "0123456789abcdef" for c in p["sha256"]):
            raise ValueError("ACQUISITION_SHA256_REQUIRED")
        if type(p["size_bytes"]) is not int or p["size_bytes"] <= 0:
            raise ValueError("ACQUISITION_SIZE_REQUIRED")
        selected[name] = p
    queue = [Requirement(r) for r in roots]
    visited, edges = set(), []
    while queue:
        r = queue.pop(0)
        if r.marker and not r.marker.evaluate(env):
            continue
        n = canonicalize_name(r.name)
        if r.url or r.extras:
            raise ValueError("ACQUISITION_DIRECT_REFERENCE_OR_EXTRA")
        if n not in selected:
            raise ValueError("ACQUISITION_DEPENDENCY_MISSING:" + n)
        if Version(selected[n]["version"]) not in r.specifier:
            raise ValueError("ACQUISITION_DEPENDENCY_CONFLICT:" + n)
        edges.append({"name": n, "requirement": str(r)})
        if n in visited:
            continue
        visited.add(n)
        queue.extend(Requirement(t) for t in selected[n]["requires_dist"])
    return {
        "status": "PINNED_METADATA_ACQUISITION_LOCK",
        "python": "3.12.14",
        "extras": [],
        "roots": list(roots),
        "packages": [selected[n] for n in sorted(visited)],
        "edges": edges,
        "excluded_unused": sorted(set(selected) - visited),
        "requires_python_unknown": sorted(
            n for n in visited if selected[n]["requires_python"] is None
        ),
        "original_wheel_closure_verified": False,
        "execution_authority": False,
    }


def verify_model_bytes(member: ModelAcquisitionFile, raw: bytes) -> dict:
    """Small JSON-only verification; large published files are hashed by streaming transport."""
    member = ModelAcquisitionFile.model_validate_json(member.model_dump_json())
    if member.publisher_sha256 is not None or not member.path.endswith(".json"):
        raise ValueError("ACQUISITION_SMALL_GIT_JSON_ONLY")
    if len(raw) != member.size_bytes or len(raw) > 65536:
        raise ValueError("ACQUISITION_MODEL_SIZE_MISMATCH")
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    if blob != member.git_blob_oid:
        raise ValueError("ACQUISITION_GIT_BLOB_MISMATCH")
    return {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "git_blob_verified": True,
        "execution_authority": False,
    }


def audit_acquired_wheel(
    root,
    wheel,
    *,
    certificate_approval=None,
    static_environment_sha256=None,
    collect_policy_blocks=False,
):
    """Bind original METADATA to a publisher-hash-verified archive before policy audit.

    This is evidence acquisition, not a distribution approval or an exception to
    the managed installer's mandatory, pre-approved METADATA hash contract.
    """
    import zipfile

    from adaptive_agent_harness.data.local import regular_file
    from adaptive_agent_harness.porting.build_backends import verify_record_stream
    from adaptive_agent_harness.porting.dependencies import audit_wheel

    record = verify_record_stream(root, wheel)
    with regular_file(root.absolute(), wheel.filename) as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != wheel.sha256:
            raise ValueError("ACQUISITION_WHEEL_CHANGED")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            # Vendored distributions can carry their own METADATA. Only the
            # distribution at the archive root binds this Wheel's identity.
            metadata = [
                v
                for v in archive.infolist()
                if v.filename.endswith(".dist-info/METADATA") and v.filename.count("/") == 1
            ]
            if len(metadata) != 1 or metadata[0].file_size > 16 * 1024**2:
                raise ValueError("ACQUISITION_METADATA_INVENTORY_OR_SIZE")
            digest = hashlib.sha256(archive.read(metadata[0])).hexdigest()
    if wheel.source_approval is not None and digest != wheel.source_approval.metadata_sha256:
        raise ValueError("ACQUISITION_APPROVED_METADATA_CHANGED")
    # audit_wheel re-verifies the complete archive hash and original metadata.
    bound = wheel.model_copy(update={"metadata_sha256": digest})
    return record, audit_wheel(
        root,
        wheel.filename,
        expected=bound,
        certificate_approval=certificate_approval,
        static_environment_sha256=static_environment_sha256,
        collect_policy_blocks=collect_policy_blocks,
    )


FIXTURE_CHECKS = frozenset(
    {
        "uid",
        "caps",
        "no_new_privileges",
        "seccomp",
        "user_namespace",
        "network",
        "memory",
        "swap",
        "pids",
        "cpu",
        "root_readonly",
        "input_readonly",
        "output_writable",
    }
)


def assess_sandbox_fixture(report: dict, *, evidence_kind: str) -> dict:
    """Mock successes cannot be promoted to actual cgroup/namespace observations."""
    if evidence_kind not in {"MOCK", "UNVERIFIED"}:
        raise ValueError("FIXTURE_EVIDENCE_KIND_INVALID")
    if set(report) != {"checks", "exit_code", "cleanup_verified", "timeout", "oom_killed"}:
        raise ValueError("FIXTURE_SCHEMA_INVALID")
    if any(type(report[k]) is not bool for k in ("cleanup_verified", "timeout", "oom_killed")):
        raise ValueError("FIXTURE_SCHEMA_INVALID")
    if type(report["exit_code"]) is not int:
        raise ValueError("FIXTURE_SCHEMA_INVALID")
    checks = report.get("checks", {})
    if set(checks) != FIXTURE_CHECKS or any(type(v) is not bool for v in checks.values()):
        raise ValueError("FIXTURE_SCHEMA_INVALID")
    if report.get("timeout") is True:
        status = "TIMEOUT"
    elif report.get("oom_killed") is True:
        status = "OOM"
    elif report.get("cleanup_verified") is not True:
        status = "CLEANUP_UNKNOWN"
    elif not all(checks.values()) or report.get("exit_code") != 0:
        status = "ISOLATION_NOT_CONFIRMED"
    else:
        status = "CHECKS_PASSED"
    return {
        "status": status,
        "evidence_kind": evidence_kind,
        # Only a future approved driver's actual sandbox receipt can establish this.
        "enforcement_verified": False,
        "execution_authority": False,
    }
