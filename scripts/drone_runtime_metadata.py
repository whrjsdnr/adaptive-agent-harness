"""Exact nine-version JSON-only adapter for the existing metadata Session runner."""

import argparse
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.runtime.managed import implementation_hash

OPERATION = "DRONE_X86_EXACT_ROOT_METADATA_ONLY_V1"
NAMES = frozenset(
    {
        "ultralytics",
        "opencv-python",
        "yt-dlp",
        "matplotlib",
        "numpy",
        "torch",
        "torchvision",
        "pyside6",
        "pymavlink",
    }
)


def roots(source):
    raw, _ = read_regular(source, "requirements-macos-tested.txt", 1024**2, reject_hardlinks=True)
    values = []
    for line in raw.decode().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        req = Requirement(line)
        specs = list(req.specifier)
        if (
            req.url
            or req.marker
            or req.extras
            or len(specs) != 1
            or specs[0].operator != "=="
            or "*" in specs[0].version
        ):
            raise ValueError("DRONE_METADATA_EXACT_PIN_REQUIRED")
        values.append((canonicalize_name(req.name), str(Version(specs[0].version))))
    if len(values) != 9 or {n for n, _ in values} != NAMES:
        raise ValueError("DRONE_METADATA_ROOT_SET")
    return tuple(values)


def requests(source):
    return [
        {"name": n, "version": v, "url": f"https://pypi.org/pypi/{n}/{v}/json"}
        for n, v in roots(source)
    ]


def prepare(output, source):
    from scripts.vision_dependency_metadata import ACTIONS, curl_arguments, save, sha

    project = Path.cwd()
    output = output.absolute()
    source = source.absolute()
    if not output.is_relative_to(project / "artifacts"):
        raise ValueError("DRONE_METADATA_OUTPUT_SCOPE")
    no_symlink_ancestors(output)
    no_symlink_ancestors(source)
    reqs = requests(source)
    bound = [
        Path(__file__).absolute(),
        project / "scripts/vision_dependency_metadata.py",
        project / "src/adaptive_agent_harness/advisor/acquisition.py",
        source / "requirements-macos-tested.txt",
        source / "requirements.txt",
    ]
    scope = {
        "operation": OPERATION,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "source_root": str(source),
        "execution_root": str(output / "execution"),
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "maximum_seconds": 600,
        "maximum_requests": 9,
        "body_limit_bytes": 4 * 1024**2,
        "maximum_response_bytes": 36 * 1024**2,
        "requests": reqs,
        "commands": [curl_arguments(r["url"]) for r in reqs],
        "implementation_sha256": implementation_hash(),
        "curl_sha256": sha("/usr/bin/curl"),
        "bound_files": {str(p): sha(p) for p in bound},
        "target": {
            "python": "3.12.14",
            "architecture": "x86_64",
            "libc_candidate_ceiling": "glibc2.39",
            "compute": "CPU_CANDIDATE_ONLY",
        },
        "exclusions": [
            "Wheel/sdist downloads",
            "package installation",
            "image build/pull",
            "Docker/Gazebo/ROS/Agent/QEMU execution",
            "retries",
            "redirects",
            "TLS bypass",
            "automatic Linux version substitution",
        ],
        "resource_scope": "JSON metadata only; no Runtime CPU/RAM or installation approval",
        "version_origin": "Original Mac observation; Linux availability and transitive compatibility unverified",
    }
    output.mkdir(mode=0o700, parents=True)
    save(
        output,
        "prepared-ledger.json",
        {"status": "PREPARED", "requests_used": 0, "session_id": scope["session_id"]},
    )
    scope["bound_files"][str(output / "prepared-ledger.json")] = sha(
        output / "prepared-ledger.json"
    )
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "approvals": [
            IntegrationApproval(
                action=a,
                subject_sha256=content_hash(scope),
                approved_by="USER_APPROVAL_REQUIRED",
                expires_at=scope["expires_at"],
                status="REQUESTED",
            ).model_dump(mode="json")
            for a in sorted(ACTIONS)
        ],
    }
    save(output, "execution-approval-request.json", review)
    return {
        "review": str(output / "execution-approval-request.json"),
        "sha256": sha(output / "execution-approval-request.json"),
        "expires_at": scope["expires_at"],
        "status": review["status"],
    }


def validate(review, path, expected_sha, grants):
    from scripts.vision_dependency_metadata import ACTIONS, curl_arguments, sha

    path = path.absolute()
    scope = review["scope"]
    if sha(path) != expected_sha or scope["operation"] != OPERATION or scope["mode"] != "DEV_TEST":
        raise ValueError("DRONE_METADATA_REVIEW_SHA_OR_OPERATION")
    source = Path(scope["source_root"])
    no_symlink_ancestors(source)
    if (
        datetime.now(UTC) >= datetime.fromisoformat(scope["expires_at"])
        or content_hash(scope) != review["scope_sha256"]
    ):
        raise ValueError("DRONE_METADATA_EXPIRY_OR_SCOPE")
    reqs = requests(source)
    expected = {
        "execution_root": str(path.parent / "execution"),
        "target": {
            "python": "3.12.14",
            "architecture": "x86_64",
            "libc_candidate_ceiling": "glibc2.39",
            "compute": "CPU_CANDIDATE_ONLY",
        },
        "maximum_seconds": 600,
        "maximum_requests": 9,
        "body_limit_bytes": 4 * 1024**2,
        "maximum_response_bytes": 36 * 1024**2,
        "requests": reqs,
        "commands": [curl_arguments(r["url"]) for r in reqs],
    }
    if (
        any(scope.get(k) != v for k, v in expected.items())
        or scope["implementation_sha256"] != implementation_hash()
        or scope["curl_sha256"] != sha("/usr/bin/curl")
    ):
        raise ValueError("DRONE_METADATA_REQUEST_CONTRACT")
    required = {
        str(Path(__file__).absolute()),
        str(Path.cwd() / "scripts/vision_dependency_metadata.py"),
        str(Path.cwd() / "src/adaptive_agent_harness/advisor/acquisition.py"),
        str(source / "requirements-macos-tested.txt"),
        str(source / "requirements.txt"),
        str(path.parent / "prepared-ledger.json"),
    }
    if set(scope["bound_files"]) != required:
        raise ValueError("DRONE_METADATA_FILE_COVERAGE")
    for name, digest in scope["bound_files"].items():
        p = Path(name)
        raw, _ = read_regular(p.parent, p.name, 16 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("DRONE_METADATA_BOUND_FILE_CHANGED")
    if len(grants) != 4 or {g["action"] for g in grants} != ACTIONS:
        raise ValueError("DRONE_METADATA_APPROVAL_COVERAGE")
    for raw in grants:
        g = IntegrationApproval.model_validate(raw)
        if g.review_sha256 != expected_sha or g.expires_at > datetime.fromisoformat(
            scope["expires_at"]
        ):
            raise ValueError("DRONE_METADATA_APPROVAL_BINDING")
        g.require(g.action, review["scope_sha256"])
    return review


def select(raw, name, version):
    """Publisher candidates only. Large ML wheel sizes confer no download permission."""
    if name not in NAMES or len(raw) > 4 * 1024**2:
        raise ValueError("DRONE_METADATA_IDENTITY_OR_SIZE")
    doc = json.loads(raw)
    info = doc["info"]
    if canonicalize_name(info["name"]) != name or str(Version(info["version"])) != version:
        raise ValueError("DRONE_METADATA_IDENTITY")
    platforms = [f"manylinux_2_{v}_x86_64" for v in range(5, 40)] + [
        "manylinux2014_x86_64",
        "manylinux2010_x86_64",
        "manylinux1_x86_64",
    ]
    allowed = set(cpython_tags((3, 12), platforms=platforms)) | set(
        compatible_tags((3, 12), interpreter="cp312", platforms=platforms)
    )
    from urllib.parse import urlsplit

    candidates = []
    for row in doc["urls"]:
        if row.get("packagetype") != "bdist_wheel" or row.get("yanked") is not False:
            continue
        pn, pv, _, tags = parse_wheel_filename(row["filename"])
        if pn != name or str(pv) != version or not tags.intersection(allowed):
            continue
        u = urlsplit(row["url"])
        digest = row["digests"]["sha256"]
        size = row["size"]
        if (
            u.scheme != "https"
            or u.netloc != "files.pythonhosted.org"
            or u.query
            or u.fragment
            or not u.path.startswith("/packages/")
            or "%" in u.path
            or ".." in u.path.split("/")
            or "\\" in u.path
            or u.path.rsplit("/", 1)[-1] != row["filename"]
        ):
            raise ValueError("DRONE_METADATA_WHEEL_URL")
        if (
            len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
            or type(size) is not int
            or not 0 < size <= 4 * 1024**3
        ):
            raise ValueError("DRONE_METADATA_WHEEL_HASH_SIZE")
        specs = [info.get("requires_python"), row.get("requires_python")]
        if any(s and Version("3.12.14") not in SpecifierSet(s) for s in specs):
            continue
        candidates.append(
            {
                "filename": row["filename"],
                "url": row["url"],
                "sha256": digest,
                "size_bytes": size,
                "tags": sorted(map(str, tags)),
                "requires_python": row.get("requires_python"),
                "python_abi_status": "CANDIDATE_TAGS_ONLY",
            }
        )
    requires = info.get("requires_dist")
    if requires is not None:
        if not isinstance(requires, list) or len(requires) > 512:
            raise ValueError("DRONE_METADATA_REQUIREMENTS_LIMIT")
        for text in requires:
            if Requirement(text).url:
                raise ValueError("DRONE_METADATA_DIRECT_REQUIREMENT_REVIEW")
    return {
        "name": name,
        "version": version,
        "metadata_sha256": hashlib.sha256(raw).hexdigest(),
        "requires_python": info.get("requires_python"),
        "requires_dist": requires,
        "wheel_candidates": sorted(candidates, key=lambda r: r["filename"]),
        "status": "PUBLISHER_CANDIDATES_ONLY" if candidates else "NO_MATCHING_WHEEL_CANDIDATE",
        "artifact_verified": False,
        "dependency_lock_verified": False,
        "runtime_verified": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output, args.source), indent=2))
