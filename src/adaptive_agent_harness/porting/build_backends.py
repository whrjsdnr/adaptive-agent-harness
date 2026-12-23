"""Pinned PEP 517 input validation, shared by planning and safe staging; no execution."""

import base64
import csv
import hashlib
import io
import os
import stat
import zipfile
from pathlib import Path, PurePosixPath

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename

from adaptive_agent_harness.harness._utils import read_regular

from .dependencies import inspect_wheel

HATCHLING_VERSIONS = {
    "hatchling": "1.27.0",
    "packaging": "26.3",
    "pathspec": "0.12.1",
    "pluggy": "1.6.0",
    "trove-classifiers": "2026.9.21.13",
}


def verified_members(root: Path, wheel, *, limit: int = 16 * 1024**2) -> dict[str, bytes]:
    """Validate complete RECORD before extraction. Never import an archive's code."""
    raw, _ = read_regular(root, wheel.filename, limit, reject_hardlinks=True)
    if len(raw) != wheel.size_bytes or hashlib.sha256(raw).hexdigest() != wheel.sha256:
        raise ValueError("BACKEND_WHEEL_HASH_MISMATCH")
    name, version, _, _ = parse_wheel_filename(wheel.filename)
    prefix = f"{name.replace('-', '_')}-{version}.dist-info/"
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        infos = z.infolist()
        if len(infos) > 10000 or sum(i.file_size for i in infos) > limit:
            raise ValueError("BUILD_ARCHIVE_LIMIT")
        if len({i.filename for i in infos}) != len(infos):
            raise ValueError("BUILD_ARCHIVE_DUPLICATE")
        files = {}
        for i in infos:
            path = PurePosixPath(i.filename)
            mode = i.external_attr >> 16
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in i.filename
                or str(path) != i.filename.rstrip("/")
                or stat.S_ISLNK(mode)
                or (stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)))
                or path.suffix == ".pth"
                or any(p.endswith(".data") for p in path.parts)
                or (".dist-info/" in i.filename and not i.filename.startswith(prefix))
            ):
                raise ValueError("BUILD_ARCHIVE_PATH_DENIED")
            if not i.is_dir():
                files[i.filename] = z.read(i)
    record = prefix + "RECORD"
    if record not in files:
        raise ValueError("WHEEL_RECORD_REQUIRED")
    rows = _record_rows(files[record], set(files))
    for path, digest, size in rows:
        if path == record:
            if digest or size:
                raise ValueError("WHEEL_RECORD_SELF_HASH")
            continue
        expected = "sha256=" + base64.urlsafe_b64encode(
            hashlib.sha256(files[path]).digest()
        ).decode().rstrip("=")
        if digest != expected or size != str(len(files[path])):
            raise ValueError("WHEEL_RECORD_HASH_MISMATCH")
    return files


def validate_hatchling(request, build: dict) -> dict[str, bytes]:
    wheels = (request.backend, *request.backend_dependencies)
    versions = {canonicalize_name(w.name): w.version for w in wheels}
    if len(wheels) != 5 or versions != HATCHLING_VERSIONS or request.backend.name != "hatchling":
        raise ValueError("HATCHLING_CLOSURE_NOT_PINNED")
    requirements = [Requirement(s) for s in build["requires"]]
    if (
        len(requirements) != 5
        or {canonicalize_name(q.name): str(q.specifier) for q in requirements}
        != {n: "==" + v for n, v in versions.items()}
        or any(q.url or q.marker or q.extras for q in requirements)
    ):
        raise ValueError("HATCHLING_BUILD_REQUIREMENTS_MISMATCH")
    env = default_environment() | {
        "python_version": "3.12",
        "python_full_version": request.target.python_version,
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_machine": "x86_64",
        "extra": "",
    }
    merged = {}
    for w in wheels:
        item = inspect_wheel(Path(request.backend_root), w.filename, expected=w)
        if item.requires_python and request.target.python_version not in SpecifierSet(
            item.requires_python
        ):
            raise ValueError("HATCHLING_PYTHON_CONFLICT")
        if not any(
            str(t) in request.target.compatible_tags for t in parse_wheel_filename(w.filename)[3]
        ):
            raise ValueError("HATCHLING_TAG_CONFLICT")
        for text in item.requirements:
            q = Requirement(text)
            if q.marker and not q.marker.evaluate(env):
                continue
            if (
                q.url
                or q.extras
                or canonicalize_name(q.name) not in versions
                or versions[canonicalize_name(q.name)] not in q.specifier
            ):
                raise ValueError("HATCHLING_DEPENDENCY_CONFLICT")
        members = verified_members(Path(request.backend_root), w)
        if set(merged) & set(members):
            raise ValueError("HATCHLING_FILE_COLLISION")
        merged.update(members)
    return merged


def _record_rows(body: bytes, files: set[str]):
    rows = list(csv.reader(io.StringIO(body.decode())))
    if any(len(row) != 3 for row in rows) or len({row[0] for row in rows}) != len(rows):
        raise ValueError("WHEEL_RECORD_INVALID")
    if {row[0] for row in rows} != files:
        raise ValueError("WHEEL_RECORD_INVENTORY_MISMATCH")
    return rows


def verify_record_stream(root: Path, wheel, *, expanded_limit=2 * 1024**3) -> dict:
    """Read-only complete RECORD audit in 1MiB chunks; grants no install/startup authority.

    Unlike verified_members this neither stages files nor holds native libraries in RAM.
    Full installation still requires the existing scanner/installer policy checks.
    """
    from adaptive_agent_harness.contracts.environment import WheelArtifact
    from adaptive_agent_harness.data.local import regular_file
    from adaptive_agent_harness.runtime.installation_files import relative

    wheel = WheelArtifact.model_validate_json(wheel.model_dump_json())
    with regular_file(root.absolute(), wheel.filename) as source:
        before = os.fstat(source.fileno())
        if before.st_nlink != 1 or before.st_uid != os.getuid() or before.st_mode & 0o022:
            raise ValueError("WHEEL_RECORD_UNSAFE_SOURCE")
        if (
            before.st_size != wheel.size_bytes
            or hashlib.file_digest(source, "sha256").hexdigest() != wheel.sha256
        ):
            raise ValueError("BACKEND_WHEEL_HASH_MISMATCH")
        source.seek(0)
        name, version, _, _ = parse_wheel_filename(wheel.filename)
        prefix = f"{name.replace('-', '_')}-{version}.dist-info/"
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            if len(infos) > 200000 or sum(i.file_size for i in infos) > expanded_limit:
                raise ValueError("BUILD_ARCHIVE_LIMIT")
            if len({i.filename for i in infos}) != len(infos):
                raise ValueError("BUILD_ARCHIVE_DUPLICATE")
            files = {}
            for i in infos:
                relative(i.filename.rstrip("/"))
                mode = i.external_attr >> 16
                if stat.S_ISLNK(mode) or (
                    stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))
                ):
                    raise ValueError("BUILD_ARCHIVE_PATH_DENIED")
                if not i.is_dir():
                    files[i.filename] = i
            record = prefix + "RECORD"
            if record not in files or files[record].file_size > 16 * 1024**2:
                raise ValueError("WHEEL_RECORD_REQUIRED")
            rows = _record_rows(archive.read(record), set(files))
            for path, digest, size in rows:
                if path == record:
                    if digest or size:
                        raise ValueError("WHEEL_RECORD_SELF_HASH")
                    continue
                hashed, count = hashlib.sha256(), 0
                with archive.open(files[path]) as body:
                    while chunk := body.read(1024**2):
                        count += len(chunk)
                        if count > files[path].file_size:
                            raise ValueError("BUILD_ARCHIVE_LIMIT")
                        hashed.update(chunk)
                expected = "sha256=" + base64.urlsafe_b64encode(hashed.digest()).decode().rstrip(
                    "="
                )
                if digest != expected or size != str(count):
                    raise ValueError("WHEEL_RECORD_HASH_MISMATCH")
        source.seek(0)
        after = os.fstat(source.fileno())
        if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) or hashlib.file_digest(source, "sha256").hexdigest() != wheel.sha256:
            raise ValueError("WHEEL_CHANGED_DURING_INSPECTION")
    return {
        "wheel_sha256": wheel.sha256,
        "members_verified": len(files),
        "expanded_bytes": sum(i.file_size for i in infos),
        "record_valid": True,
        "installation_authority": False,
        "native_execution_verified": False,
    }
