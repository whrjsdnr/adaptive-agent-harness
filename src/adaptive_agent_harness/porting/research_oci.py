"""Seal an already installed Research environment without executing or installing it.

RECORD verifies local consistency, not publisher authenticity. The resulting bytes
still require an approved OCI import/ABI probe; this module grants no authority.
"""

import base64
import csv
import hashlib
import io
import json
import os
import stat
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from uuid import UUID

from packaging.utils import canonicalize_name


def _read(root: Path, relative: str, limit: int = 16 * 1024**2) -> bytes:
    path = PurePosixPath(relative)
    if (
        path.is_absolute()
        or not path.parts
        or any(p in {"", ".", ".."} for p in relative.split("/"))
    ):
        raise ValueError("RESEARCH_UNSAFE_PATH")
    parent_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        for part in path.parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = next_fd
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("RESEARCH_FILE_LIMIT_OR_TYPE")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("RESEARCH_FILE_LIMIT_OR_TYPE")
        return raw
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent_fd)


def seal_installed_runtime(site: Path, required: dict[str, str]) -> tuple[dict[str, bytes], dict]:
    """Copy only locked, RECORD-hashed runtime data; never load .pth or Agent modules.

    Console scripts outside site-packages and editable .pth files are deliberately
    omitted. Original console bytes and source are separately bound by the caller.
    Input hardlinks are read-only; output must be written as independent files.
    """
    if site.is_symlink() or site.resolve() != site.absolute():
        raise ValueError("RESEARCH_SITE_LINK_REJECTED")
    required = {canonicalize_name(k): v for k, v in required.items()}
    discovered = {}
    for directory in sorted(site.glob("*.dist-info")):
        metadata = _read(site, f"{directory.name}/METADATA")
        message = BytesParser().parsebytes(metadata)
        name = canonicalize_name(message["Name"])
        if name not in required:
            continue
        if name in discovered or message["Version"] != required[name]:
            raise ValueError("RESEARCH_INSTALLED_VERSION_MISMATCH")
        discovered[name] = directory.name
    if set(discovered) != set(required):
        raise ValueError("RESEARCH_REQUIRED_DISTRIBUTION_MISSING")
    files, skipped, records = {}, [], {}
    total = 0
    for name, directory in discovered.items():
        record_name = f"{directory}/RECORD"
        record = _read(site, record_name)
        records[name] = hashlib.sha256(record).hexdigest()
        for relative, checksum, size in csv.reader(io.StringIO(record.decode())):
            # Installed console scripts point outside site-packages. They must not
            # become paths in a COPY payload; the reviewed native CLI is separate.
            if relative.startswith("../../../bin/"):
                skipped.append({"path": relative, "reason": "EXTERNAL_CONSOLE_SCRIPT"})
                continue
            if not checksum and relative.endswith(".pyc"):
                skipped.append({"path": relative, "reason": "UNHASHED_BYTECODE"})
                continue
            raw = _read(site, relative)
            if relative == record_name:
                if checksum or size:
                    raise ValueError("RESEARCH_RECORD_SELF_HASH")
            elif not checksum:
                raise ValueError("RESEARCH_UNHASHED_RUNTIME_FILE")
            else:
                algorithm, expected = checksum.split("=", 1)
                if algorithm not in {"sha256", "sha384", "sha512"}:
                    raise ValueError("RESEARCH_RECORD_HASH_ALGORITHM")
                actual = base64.urlsafe_b64encode(hashlib.new(algorithm, raw).digest()).decode()
                if actual.rstrip("=") != expected or int(size) != len(raw):
                    raise ValueError("RESEARCH_RECORD_MISMATCH")
            if relative.endswith(".pth"):
                skipped.append({"path": relative, "reason": "NO_EDITABLE_PATH_EXECUTION"})
                continue
            if ".agents" in PurePosixPath(relative).parts:
                skipped.append({"path": relative, "reason": "NON_RUNTIME_PACKAGE_DOCUMENTATION"})
                continue
            target = "python-env/" + relative
            if target in files and files[target] != raw:
                raise ValueError("RESEARCH_PAYLOAD_COLLISION")
            if target not in files:
                total += len(raw)
            if total > 64 * 1024**2:
                raise ValueError("RESEARCH_RUNTIME_TOTAL_LIMIT")
            files[target] = raw
    manifest = {
        "required": required,
        "record_sha256": records,
        "files": {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())},
        "bytes": total,
        "skipped": skipped,
        "oci_import_verified": False,
        "authority": False,
    }
    return files, manifest


def verify_sealed_runtime(root: Path, manifest: dict) -> None:
    """Recheck copied bytes, exact fileset, and absence of links before build."""
    if root.is_symlink() or root.resolve() != root.absolute() or not root.is_dir():
        raise ValueError("RESEARCH_LINK_OR_MISSING_ROOT")
    expected = manifest["files"]
    actual = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in (*dirs, *files):
            if (Path(directory) / name).is_symlink():
                raise ValueError("RESEARCH_LINK_REJECTED")
        actual.update(str((Path(directory) / name).relative_to(root)) for name in files)
    if actual != set(expected):
        raise ValueError("RESEARCH_SEALED_FILESET_CHANGED")
    for relative, digest in expected.items():
        if hashlib.sha256(_read(root, relative)).hexdigest() != digest:
            raise ValueError("RESEARCH_SEALED_BYTES_CHANGED")


def manifest_bytes(value: dict) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()


def prepare_research_runtime_context(
    package: Path, destination: Path, dependencies: dict[str, bytes], manifest: dict
) -> dict:
    """Separate COPY-only image context over a verified generated Harness.

    Runtime data uses its own RECORD-bound manifest, rather than relaxing the
    Harness SourcePath rule for public CA bundles. No installation or extraction
    runs in either the build context or the original environment.
    """
    from adaptive_agent_harness.harness import ContainerHarnessBuilder
    from adaptive_agent_harness.harness._utils import write_package
    from adaptive_agent_harness.porting.px4_runtime_image import runtime_context_inventory

    verified = ContainerHarnessBuilder().verify(package)
    if set(dependencies) != set(manifest["files"]) or any(
        hashlib.sha256(raw).hexdigest() != manifest["files"][name]
        for name, raw in dependencies.items()
    ):
        raise ValueError("RESEARCH_RUNTIME_CONTEXT_BYTES_CHANGED")
    files = {entry.path: (_read(package, entry.path), entry.mode) for entry in verified.files}
    recipe = files["Dockerfile"][0].decode().splitlines()
    if any(
        line.split(" ", 1)[0]
        not in {"FROM", "COPY", "LABEL", "WORKDIR", "USER", "ENTRYPOINT", "CMD"}
        for line in recipe
    ):
        raise ValueError("RESEARCH_COPY_ONLY_REQUIRED")
    recipe.insert(1, 'COPY --chown=0:0 ["python-env/", "/opt/harness/python-env/"]')
    files["Dockerfile"] = (("\n".join(recipe) + "\n").encode(), 0o444)
    files[".dockerignore"] = (
        files[".dockerignore"][0] + b"\n!python-env/\n!python-env/**\n",
        0o444,
    )
    files.update({name: (raw, 0o444) for name, raw in dependencies.items()})
    write_package(destination.parent, destination.name, files, private=True)
    verify_sealed_runtime(
        destination / "python-env",
        {"files": {k.removeprefix("python-env/"): v for k, v in manifest["files"].items()}},
    )
    return runtime_context_inventory(destination)


def research_build_arguments(
    *,
    project: Path,
    output: Path,
    context: Path,
    session_id: UUID,
    attempt_number: int | None = None,
    local_base_root: Path | None = None,
) -> dict:
    """Render exact local-only Buildx argv without starting or configuring it."""
    from adaptive_agent_harness.harness._utils import read_regular
    from adaptive_agent_harness.runtime.buildx_session import BUILDX_BYTES, BUILDX_SHA256

    if attempt_number is not None and (
        type(attempt_number) is not int or not 1 <= attempt_number <= 3
    ):
        raise ValueError("RESEARCH_BUILD_ATTEMPT_NUMBER_INVALID")
    suffix = str(session_id) + (f"-{attempt_number:02}" if attempt_number is not None else "")

    binary = (
        project
        / "artifacts/phase13-buildkit-session-integration-20261022/tools/buildx-v0.30.1.linux-amd64"
    )
    raw, mode = read_regular(binary.parent, binary.name, 80 * 1024**2, reject_hardlinks=True)
    if (
        len(raw) != BUILDX_BYTES
        or hashlib.sha256(raw).hexdigest() != BUILDX_SHA256
        or not mode & 0o111
    ):
        raise ValueError("RESEARCH_BUILDX_BINARY_CHANGED")
    base = "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"
    reference = "aah-px4-runtime@" + base
    if local_base_root is not None and (
        not local_base_root.is_absolute()
        or not local_base_root.is_relative_to(project / "artifacts")
        or local_base_root.resolve() != local_base_root
    ):
        raise ValueError("RESEARCH_LOCAL_BASE_PATH_DENIED")
    client = output / "client-config"
    result = {
        "argv": [
            str(binary),
            "--builder",
            "default",
            "build",
            "--network=none",
            "--platform=linux/amd64",
            "--pull=false",
            "--provenance=false",
            "--sbom=false",
            "--progress=rawjson",
            "--load",
            "--file",
            "Dockerfile",
            "--tag",
            "aah-research-runtime:" + suffix,
            "--metadata-file",
            str(output / "build-metadata.json"),
            "--build-context",
            reference + "=oci-layout://" + str(local_base_root or output / "base-oci") + "@" + base,
            "--build-arg",
            "BUILDKIT_BUILD_NAME=aah-research-" + suffix,
            str(context),
        ],
        "cwd": str(context),
        "environment": {
            "PATH": "/usr/bin:/bin",
            "LANG": "C",
            "HOME": str(client),
            "DOCKER_HOST": "unix:///var/run/docker.sock",
            "DOCKER_CONFIG": str(client / "docker"),
            "BUILDX_CONFIG": str(client / "buildx"),
            "BUILDX_NO_DEFAULT_ATTESTATIONS": "1",
            "BUILDX_GIT_INFO": "0",
            "BUILDX_METADATA_PROVENANCE": "disabled",
            "EXPERIMENTAL_BUILDKIT_SOURCE_POLICY": str(output / "buildkit-source-policy.json"),
        },
        "binary_sha256": BUILDX_SHA256,
        "local_base_export": {
            "image": base,
            "archive": str(output / "local-base.tar"),
            "verified_oci_layout": str(output / "base-oci"),
            "maximum_bytes": 4 * 1024**3,
            "rate_limit_bytes_per_second": 8 * 1024**2,
        },
        "executed": False,
    }
    if local_base_root is not None:
        result.pop("local_base_export")
        result["local_base_reuse"] = {
            "root": str(local_base_root),
            "digest": base,
            "fresh_hashes_required": True,
            "export_required": False,
            "copy_required": False,
            "layer_decompression_required": False,
        }
    return result
