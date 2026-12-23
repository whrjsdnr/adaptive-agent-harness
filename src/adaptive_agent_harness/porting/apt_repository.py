"""Manifest-bound, signed file repositories. No package installation or authority."""

import gzip
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from adaptive_agent_harness.contracts.apt_repository import (
    DebianPackageLock,
    DevTestReleaseFreshnessException,
    LocalAPTRepository,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors


def plan_ros_apt_source_blobs(tree: dict) -> dict:
    """Plan bounded, immutable official source/key reads from supplied tree data.

    No request or trust decision is made here. A caller still needs a valid
    session covering tree discovery and these exact repository blob objects.
    """
    from pathlib import PurePosixPath

    api = "https://api.github.com/repos/ros-infrastructure/ros-apt-source/git/"
    if (
        not re.fullmatch(r"[a-f0-9]{40}", str(tree.get("sha", "")))
        or tree.get("url") != api + "trees/" + tree["sha"]
        or tree.get("truncated") is not False
        or not isinstance(tree.get("tree"), list)
        or len(tree["tree"]) > 4096
    ):
        raise ValueError("ROS_SOURCE_TREE_INVALID_OR_TRUNCATED")
    candidates = []
    seen = set()
    for item in tree["tree"]:
        name = item.get("path", "")
        path = PurePosixPath(name)
        if (
            not name
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != name
            or name in seen
            or not re.fullmatch(r"[A-Za-z0-9_./+~-]+", name)
        ):
            raise ValueError("ROS_SOURCE_TREE_PATH_INVALID")
        seen.add(name)
        lower = name.lower()
        source = lower.endswith(
            (".list", ".sources", ".list.in", ".sources.in", ".template", ".tmpl")
        )
        key = lower.endswith((".gpg", ".asc", ".key"))
        build = path.name in {"Earthfile", "rules", "postinst", "postinst.in"}
        key_policy = "key" in lower and lower.endswith((".md", ".rst", ".txt"))
        if not (source or key or build or key_policy):
            continue
        if item.get("type") != "blob" or item.get("mode") not in {"100644", "100755"}:
            raise ValueError("ROS_SOURCE_LINK_OR_OBJECT_FORBIDDEN")
        digest = item.get("sha", "")
        size = item.get("size")
        if (
            not re.fullmatch(r"[a-f0-9]{40}", str(digest))
            or type(size) is not int
            or not 0 <= size <= 1024**2
            or item.get("url") != api + "blobs/" + digest
        ):
            raise ValueError("ROS_SOURCE_BLOB_INVALID")
        priority = (
            0 if source and "ros2" in lower else 1 if key else 2 if source else 3 if build else 4
        )
        candidates.append(
            {
                "path": name,
                "git_blob_sha": digest,
                "size_bytes": size,
                "url": item["url"],
                "priority": priority,
            }
        )
    ordered = sorted(candidates, key=lambda row: (row["priority"], row["path"]))
    # Aliased paths referring to identical bytes need only one HTTP request.
    unique = {row["git_blob_sha"]: row for row in reversed(ordered)}
    ordered = sorted(unique.values(), key=lambda row: (row["priority"], row["path"]))
    return {
        "tree_sha": tree["sha"],
        "selected": ordered[:8],
        "deferred": ordered[8:],
        "maximum_blob_requests": 8,
        "coverage_complete": len(ordered) <= 8,
        "source_or_key_trust_verified": False,
        "execution_authority": False,
    }


def inspect_ros_source_blob(response: dict, planned: dict) -> tuple[bytes, dict]:
    """Check supplied GitHub blob bytes, retaining SHA-256; never execute them."""
    import base64
    import binascii

    if (
        response.get("encoding") != "base64"
        or response.get("sha") != planned["git_blob_sha"]
        or response.get("url") != planned["url"]
        or type(response.get("size")) is not int
        or response["size"] != planned["size_bytes"]
        or not 0 <= response["size"] <= 1024**2
        or not isinstance(response.get("content"), str)
        or len(response["content"]) > 2 * 1024**2
    ):
        raise ValueError("ROS_SOURCE_BLOB_RESPONSE_INVALID")
    try:
        raw = base64.b64decode("".join(response["content"].split()), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("ROS_SOURCE_BLOB_ENCODING_INVALID") from exc
    digest = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    if len(raw) != response["size"] or digest != planned["git_blob_sha"]:
        raise ValueError("ROS_SOURCE_BLOB_HASH_OR_SIZE_CHANGED")
    return raw, {
        **planned,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "git_blob_verified": True,
        "source_or_key_trust_verified": False,
        "execution_authority": False,
    }


def redact_repository_proxy(value: str | None) -> dict:
    """Summarize an explicit proxy without retaining credentials or URL extras."""
    if not value:
        return {"configured": False}
    try:
        parsed = urlsplit(value if "://" in value else "http://" + value)
        if parsed.scheme not in {"http", "https", "socks4", "socks5", "socks5h"}:
            raise ValueError("PROXY_SCHEME_UNKNOWN")
        if not parsed.hostname:
            raise ValueError("PROXY_HOST_MISSING")
        return {
            "configured": True,
            "parse_valid": True,
            "scheme": parsed.scheme,
            "host": parsed.hostname,
            "port": parsed.port,
            "credentials_present": parsed.username is not None or parsed.password is not None,
            "url_extras_redacted": True,
        }
    except ValueError:
        return {"configured": True, "parse_valid": False, "value_redacted": True}


def diagnose_repository_tls(
    url: str,
    curl_exit: int,
    curl_error: str,
    *,
    certificate: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Offline classification of supplied evidence; never resolve or connect.

    curl 60 alone does not distinguish CA, expiry and name failures. A supplied
    getpeercert-style dictionary permits name/time comparison only, not chain
    validation or proof that it came from the failed connection.
    """
    import ssl

    try:
        parsed = urlsplit(url)
        allowed = {
            "/ros2/ubuntu/dists/noble/InRelease",
            "/ros2/ubuntu/dists/noble/main/binary-amd64/Packages.gz",
        }
        official = (
            parsed.scheme == "https"
            and parsed.hostname == "packages.ros.org"
            and parsed.port in {None, 443}
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and parsed.path in allowed
        )
    except ValueError:
        official = False
    if not official:
        raise ValueError("ROS_METADATA_URL_NOT_REVIEWED")
    reason = "UNKNOWN"
    error = curl_error.lower()
    if curl_exit == 60:
        if "no alternative certificate subject name matches" in error:
            reason = "HOSTNAME_MISMATCH"
        elif "certificate has expired" in error or "certificate is not yet valid" in error:
            reason = "CERTIFICATE_TIME_INVALID"
        elif any(
            x in error for x in ("unable to get local issuer", "self-signed", "unable to verify")
        ):
            reason = "CA_CHAIN_UNTRUSTED"
    supplied_name = "UNKNOWN"
    supplied_time = "UNKNOWN"
    if certificate is not None:
        # This diagnostic is restricted to one fixed DNS hostname. Accept only
        # its exact SAN or the single-label wildcard covering that hostname;
        # do not build a general TLS verifier or fall back to a conflicting CN.
        names = [
            value.lower()
            for kind, value in certificate.get("subjectAltName", ())
            if kind == "DNS" and isinstance(value, str)
        ]
        supplied_name = (
            "MATCH"
            if any(name in {"packages.ros.org", "*.ros.org"} for name in names)
            else "MISMATCH_OR_MISSING_NAME"
        )
        before, after = certificate.get("notBefore"), certificate.get("notAfter")
        if before and after:
            instant = now or datetime.now(UTC)
            if instant.tzinfo is None:
                raise ValueError("TLS_DIAGNOSTIC_UTC_REQUIRED")
            try:
                valid = (
                    ssl.cert_time_to_seconds(before)
                    <= instant.timestamp()
                    <= ssl.cert_time_to_seconds(after)
                )
                supplied_time = "WITHIN_VALIDITY" if valid else "OUTSIDE_VALIDITY"
            except ValueError:
                supplied_time = "INVALID_CERTIFICATE_TIME"
    return {
        "requested_hostname": "packages.ros.org",
        "url_within_reviewed_official_scope": True,
        "curl_exit": curl_exit,
        "observed_failure": reason,
        "supplied_certificate_name": supplied_name,
        "supplied_certificate_time": supplied_time,
        "peer_certificate_provenance_verified": False,
        "chain_trust_verified": False,
        "connection_ip": None,
        "underlying_cause": "UNKNOWN",
        "network_requests": 0,
        "execution_authority": False,
    }


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def parse_deb822(raw: bytes) -> list[dict[str, str]]:
    """Reject ambiguous duplicate fields instead of silently overwriting them."""
    result = []
    for paragraph in raw.decode("utf-8").strip().split("\n\n"):
        fields: dict[str, str] = {}
        key = None
        for line in paragraph.splitlines():
            if line.startswith((" ", "\t")) and key:
                fields[key] += "\n" + line
            elif ":" in line:
                key, value = line.split(":", 1)
                value = value.removeprefix(" ")
                if key in fields or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", key):
                    raise ValueError("APT_INDEX_AMBIGUOUS_FIELD")
                fields[key] = value
            else:
                raise ValueError("APT_INDEX_INVALID_LINE")
        if fields:
            result.append(fields)
    return result


def iter_deb822_file(
    path: Path, *, maximum_record_bytes: int = 1024**2
) -> Iterator[dict[str, str]]:
    """Reuse strict parsing one bounded record at a time for large cached indexes."""
    if not 1024 <= maximum_record_bytes <= 1024**2:
        raise ValueError("APT_RECORD_LIMIT_INVALID")
    no_symlink_ancestors(path.absolute())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_size > 256 * 1024**2
        ):
            raise ValueError("APT_STREAM_INDEX_UNSAFE_OR_OVERSIZED")
        record = bytearray()
        while line := stream.readline(maximum_record_bytes + 1):
            if line in {b"\n", b"\r\n"}:
                if record:
                    yield from parse_deb822(bytes(record))
                    record.clear()
            else:
                if len(record) + len(line) > maximum_record_bytes:
                    raise ValueError("APT_STREAM_RECORD_TOO_LARGE")
                record.extend(line)
        if record:
            yield from parse_deb822(bytes(record))


def validate_package_index(raw: bytes, packages: tuple[DebianPackageLock, ...]) -> None:
    expected = {p.package: p for p in packages}
    if len(expected) != len(packages):
        raise ValueError("APT_DUPLICATE_PACKAGE")
    seen = set()
    for row in parse_deb822(raw):
        name = row.get("Package")
        if name not in expected or name in seen:
            raise ValueError("APT_INDEX_PACKAGE_SET_MISMATCH")
        seen.add(name)
        item = expected[name]
        if any(
            row.get(key) != value
            for key, value in {
                "Version": item.version,
                "Architecture": item.architecture,
                "Filename": f"pool/{item.sha256}.deb",
                "Size": str(item.size_bytes),
                "SHA256": item.sha256,
            }.items()
        ):
            raise ValueError("APT_INDEX_MANIFEST_MISMATCH")
    if seen != set(expected):
        raise ValueError("APT_INDEX_MISSING_PACKAGE")


def _copy_locked(source: Path, target: Path, item: DebianPackageLock) -> None:
    no_symlink_ancestors(source)
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size != item.size_bytes
        ):
            raise ValueError("APT_PAYLOAD_FILE_INVALID")
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(os.dup(descriptor), "rb") as stream, target.open("xb") as output:
            while block := stream.read(1024 * 1024):
                size += len(block)
                if size > item.size_bytes:
                    raise ValueError("APT_PAYLOAD_SIZE_LIMIT")
                digest.update(block)
                output.write(block)
        after = os.fstat(descriptor)
        attributes = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if (
            any(getattr(before, key) != getattr(after, key) for key in attributes)
            or size != item.size_bytes
            or digest.hexdigest() != item.sha256
        ):
            raise ValueError("APT_PAYLOAD_HASH_OR_IDENTITY_CHANGED")
        target.chmod(0o644)  # Only a new copy inside a private outer directory.
    finally:
        os.close(descriptor)


def _control(path: Path) -> dict[str, str]:
    # Parsing a control archive does not run its maintainer scripts.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        subprocess.run(
            ["/usr/bin/dpkg-deb", "--field", str(path)],
            stdout=output,
            stderr=errors,
            timeout=15,
            check=True,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        if output.tell() > 1024**2 or errors.tell() > 65536:
            raise ValueError("APT_CONTROL_OUTPUT_LIMIT")
        output.seek(0)
        rows = parse_deb822(output.read())
    if len(rows) != 1:
        raise ValueError("APT_CONTROL_INVALID")
    return rows[0]


def build_repository(
    source: Path, destination: Path, packages: tuple[DebianPackageLock, ...]
) -> bytes:
    """Create copies and an exact Packages index; never execute a package."""
    if not packages or len({p.package for p in packages}) != len(packages):
        raise ValueError("APT_PACKAGE_SET_INVALID")
    if len({p.filename for p in packages}) != len(packages):
        raise ValueError("APT_DUPLICATE_FILENAME")
    no_symlink_ancestors(destination)
    destination.mkdir(mode=0o755)  # Exclusive creation; keep failures for inspection.
    (destination / "pool").mkdir(mode=0o755)
    chunks = []
    allowed = (
        "Package",
        "Version",
        "Architecture",
        "Maintainer",
        "Installed-Size",
        "Depends",
        "Pre-Depends",
        "Provides",
        "Conflicts",
        "Breaks",
        "Replaces",
        "Multi-Arch",
        "Essential",
        "Section",
        "Priority",
        "Description",
    )
    for item in sorted(packages, key=lambda row: row.package):
        target = destination / "pool" / f"{item.sha256}.deb"
        _copy_locked(source / item.filename, target, item)
        control = _control(target)
        if any(
            control.get(key) != value
            for key, value in {
                "Package": item.package,
                "Version": item.version,
                "Architecture": item.architecture,
            }.items()
        ):
            raise ValueError("APT_CONTROL_LOCK_MISMATCH")
        fields = {key: control[key] for key in allowed if key in control}
        fields.update(
            Filename=f"pool/{item.sha256}.deb", Size=str(item.size_bytes), SHA256=item.sha256
        )
        chunks.append("".join(f"{key}: {value}\n" for key, value in fields.items()) + "\n")
    raw = "".join(chunks).encode()
    validate_package_index(raw, packages)
    (destination / "Packages").write_bytes(raw)
    (destination / "Packages.gz").write_bytes(gzip.compress(raw, mtime=0))
    return raw


def sign_repository(
    repository: Path, packages: tuple[DebianPackageLock, ...]
) -> LocalAPTRepository:
    """Ephemeral signing key authenticates this derived index, not upstream provenance."""
    no_symlink_ancestors(repository)
    validate_package_index((repository / "Packages").read_bytes(), packages)
    now = datetime.now(UTC)
    lines = [
        "Origin: AAH-Manifest-Locked-Local",
        "Label: AAH-Offline",
        "Architectures: amd64 all",
        f"Date: {format_datetime(now)}",
        f"Valid-Until: {format_datetime(now + timedelta(hours=24))}",
        "SHA256:",
    ]
    for name in ("Packages", "Packages.gz"):
        path = repository / name
        lines.append(f" {_hash(path)} {path.stat().st_size} {name}")
    release = repository / "Release"
    with release.open("x") as output:
        output.write("\n".join(lines) + "\n")
    with tempfile.TemporaryDirectory(prefix="aah-local-apt-key-") as home:
        prefix = ["/usr/bin/gpg", "--no-options", "--homedir", home, "--batch"]

        def gpg(args: list[str]) -> bytes:
            return subprocess.run(
                prefix + args,
                capture_output=True,
                check=True,
                timeout=30,
                env={"PATH": "/usr/bin:/bin", "LANG": "C"},
            ).stdout

        try:
            gpg(
                [
                    "--pinentry-mode",
                    "loopback",
                    "--passphrase",
                    "",
                    "--quick-generate-key",
                    "AAH Local Repository <offline@example.invalid>",
                    "ed25519",
                    "sign",
                    "1d",
                ]
            )
            listing = gpg(["--with-colons", "--list-keys"]).decode()
            fingerprint = next(
                line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")
            )
            key = gpg(["--export-options", "export-minimal", "--export", fingerprint])
            with (repository / "repository-key.gpg").open("xb") as output:
                output.write(key)
            gpg(
                [
                    "--local-user",
                    fingerprint,
                    "--digest-algo",
                    "SHA256",
                    "--clearsign",
                    "--output",
                    str(repository / "InRelease"),
                    str(release),
                ]
            )
        finally:
            subprocess.run(
                ["/usr/bin/gpgconf", "--homedir", home, "--kill", "gpg-agent"],
                capture_output=True,
                timeout=5,
                check=False,
            )
    manifest = LocalAPTRepository(
        packages=packages,
        packages_sha256=_hash(repository / "Packages"),
        release_sha256=_hash(release),
        inrelease_sha256=_hash(repository / "InRelease"),
        keyring_sha256=_hash(repository / "repository-key.gpg"),
        signing_fingerprint=fingerprint,
    )
    with (repository / "repository-manifest.json").open("x") as output:
        output.write(manifest.model_dump_json(indent=2))
    for name in ("Release", "InRelease", "repository-key.gpg", "Packages", "Packages.gz"):
        (repository / name).chmod(0o644)
    verify_repository(repository, manifest)
    return manifest


def verify_repository(repository: Path, manifest: LocalAPTRepository) -> None:
    no_symlink_ancestors(repository)
    expected = {
        "Packages": manifest.packages_sha256,
        "Release": manifest.release_sha256,
        "InRelease": manifest.inrelease_sha256,
        "repository-key.gpg": manifest.keyring_sha256,
    }
    for name, digest in expected.items():
        path = repository / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_nlink != 1
            or _hash(path) != digest
        ):
            raise ValueError("APT_REPOSITORY_METADATA_CHANGED")
    release = parse_deb822((repository / "Release").read_bytes())[0]
    rows = release.get("SHA256", "").splitlines()
    entries = [row.split() for row in rows if row.strip()]
    if len(entries) != 2 or {entry[2] for entry in entries if len(entry) == 3} != {
        "Packages",
        "Packages.gz",
    }:
        raise ValueError("APT_RELEASE_INDEX_SET_CHANGED")
    for digest, size, name in entries:
        path = repository / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_nlink != 1
            or path.stat().st_size != int(size)
            or _hash(path) != digest
        ):
            raise ValueError("APT_RELEASE_INDEX_CHANGED")
    if (
        gzip.decompress((repository / "Packages.gz").read_bytes())
        != (repository / "Packages").read_bytes()
    ):
        raise ValueError("APT_COMPRESSED_INDEX_CHANGED")
    validate_package_index((repository / "Packages").read_bytes(), manifest.packages)
    no_symlink_ancestors(repository / "pool")
    expected_files = {f"{row.sha256}.deb" for row in manifest.packages}
    if {p.name for p in (repository / "pool").iterdir()} != expected_files:
        raise ValueError("APT_REPOSITORY_PAYLOAD_SET_CHANGED")
    for row in manifest.packages:
        path = repository / "pool" / f"{row.sha256}.deb"
        if (
            path.is_symlink()
            or path.stat().st_nlink != 1
            or path.stat().st_size != row.size_bytes
            or _hash(path) != row.sha256
        ):
            raise ValueError("APT_REPOSITORY_PAYLOAD_CHANGED")
    verified = subprocess.run(
        [
            "/usr/bin/gpgv",
            "--status-fd",
            "2",
            "--keyring",
            str(repository / "repository-key.gpg"),
            "--output",
            "-",
            str(repository / "InRelease"),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )
    if (
        verified.stdout != (repository / "Release").read_bytes()
        or f"[GNUPG:] VALIDSIG {manifest.signing_fingerprint} ".encode() not in verified.stderr
    ):
        raise ValueError("APT_RELEASE_SIGNATURE_IDENTITY_CHANGED")


def write_apt_configuration(
    state: Path, repository: Path, manifest: LocalAPTRepository, status: Path
) -> Path:
    """Separate lists/cache/config and caller-supplied status; no host APT hooks."""
    verify_repository(repository, manifest)
    for path in (state, repository, status):
        if (
            not path.is_absolute()
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(path))
            or ".." in path.parts
        ):
            raise ValueError("APT_CONFIGURATION_PATH_INVALID")
        no_symlink_ancestors(path)
    state.mkdir(mode=0o700)
    for relative in (
        "etc/parts",
        "etc/preferences.d",
        "lists/partial",
        "cache/archives/partial",
        "log",
    ):
        (state / relative).mkdir(parents=True, mode=0o700)
    source = (
        f"deb [arch=amd64 signed-by={repository}/repository-key.gpg] {repository.as_uri()} ./\n"
    )
    (state / "etc/sources.list").write_text(source)
    config = state / "apt.conf"
    config.write_text(
        f'Dir::Etc "{state}/etc";\nDir::Etc::main "-";\nDir::Etc::parts "{state}/etc/parts";\n'
        'Dir::Etc::sourcelist "sources.list";\nDir::Etc::sourceparts "-";\n'
        f'Dir::State "{state}";\nDir::State::lists "{state}/lists";\n'
        f'Dir::State::status "{status}";\nDir::Cache "{state}/cache";\nDir::Log "{state}/log";\n'
        'APT::Architecture "amd64";\nAPT::Architectures { "amd64"; };\n'
        'Acquire::Languages "none";\nAcquire::Check-Valid-Until "true";\n'
        'Acquire::AllowInsecureRepositories "false";\nAPT::Get::AllowUnauthenticated "false";\n'
    )
    return config


def pinned_install_arguments(manifest: LocalAPTRepository, *, simulate: bool) -> list[str]:
    """file:// acquisition copies only authenticated local payloads; no loose deb argv."""
    return [
        "/usr/bin/apt-get",
        "--simulate" if simulate else "--yes",
        "--no-remove",
        "--no-install-recommends",
        "install",
        *(f"{row.package}={row.version}" for row in manifest.packages),
    ]


def validate_install_plan(raw: str, manifest: LocalAPTRepository) -> None:
    """An APT simulation must propose exactly the locked package/version set."""
    validate_package_install_plan(raw, manifest.packages)


def validate_package_install_plan(raw: str, packages: tuple[DebianPackageLock, ...]) -> None:
    """Reuse exact-plan validation before DEB acquisition/local repo creation."""
    observed = {}
    for line in raw.splitlines():
        if line.startswith("Remv "):
            raise ValueError("APT_PLAN_REMOVAL_FORBIDDEN")
        if not line.startswith("Inst "):
            continue
        match = re.match(r"^Inst (\S+)(?: \[[^]]+\])? \((\S+) ", line)
        if not match or match[1] in observed:
            raise ValueError("APT_PLAN_AMBIGUOUS")
        observed[match[1]] = match[2]
    if len({row.package for row in packages}) != len(packages) or observed != {
        row.package: row.version for row in packages
    }:
        raise ValueError("APT_PLAN_NOT_EXACT_LOCK")


def write_cached_solver_configuration(
    state: Path,
    installed: bytes,
    indexes: tuple[tuple[Path, str, str, str, str], ...],
    *,
    platform_scope: str = "ROS_NOBLE_AMD64",
) -> Path:
    """Seed private APT state from authenticated-by-caller historical indexes.

    This prepares simulation only, never authenticates metadata or acquires it.
    Entries are (file, SHA256, official URI, suite, component). Acquisition
    methods only advertise capabilities and reject URIs; no host hooks/network.
    """
    if platform_scope not in {"ROS_NOBLE_AMD64", "DEBIAN_TRIXIE_ARM64"}:
        raise ValueError("APT_SOLVER_PLATFORM_SCOPE_INVALID")
    arm64 = platform_scope == "DEBIAN_TRIXIE_ARM64"
    architecture = "arm64" if arm64 else "amd64"
    if not state.is_absolute() or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(state)):
        raise ValueError("APT_CONFIGURATION_PATH_INVALID")
    no_symlink_ancestors(state)
    installed_rows = parse_deb822(installed)
    if arm64 and any(r.get("Architecture") not in {"arm64", "all"} for r in installed_rows):
        raise ValueError("APT_SOLVER_INSTALLED_ARCHITECTURE")
    entries = []
    names = set()
    for path, digest, uri, suite, component in indexes:
        context_valid = (
            uri == "https://deb.debian.org/debian" and suite == "trixie" and component == "main"
            if arm64
            else uri
            in {
                "http://packages.ros.org/ros2/ubuntu",
                "http://archive.ubuntu.com/ubuntu",
                "http://security.ubuntu.com/ubuntu",
            }
            and suite in {"noble", "noble-updates", "noble-security"}
            and component in {"main", "universe"}
        )
        if not context_valid or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("APT_SOLVER_INDEX_CONTEXT_INVALID")
        no_symlink_ancestors(path)
        info = path.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > 256 * 1024**2
            or _hash(path) != digest
        ):
            raise ValueError("APT_SOLVER_INDEX_INTEGRITY_FAILED")
        name = uri.partition("://")[2].replace("/", "_")
        name += f"_dists_{suite}_{component}_binary-{architecture}_Packages"
        if name in names:
            raise ValueError("APT_SOLVER_DUPLICATE_INDEX")
        names.add(name)
        entries.append((path, digest, uri, suite, component, name, info))
    state.mkdir(mode=0o700)
    for relative in (
        "etc/parts",
        "etc/preferences.d",
        "etc/trusted.gpg.d",
        "methods",
        "lists/partial",
        "cache/archives/partial",
        "log",
    ):
        (state / relative).mkdir(parents=True, mode=0o700)
    # APT queries method capabilities even for --simulate. Supply a protocol
    # endpoint with no acquisition implementation, rather than a real HTTP tool.
    deny_method = state / "methods/http"
    deny_method.write_text(
        "#!/usr/bin/python3\nimport pathlib, signal, sys\n"
        "signal.signal(signal.SIGINT, lambda *_: sys.exit(0))\n"
        'print("100 Capabilities\\nVersion: 1.0\\nSingle-Instance: true\\n", flush=True)\n'
        "message = []\n"
        "for line in sys.stdin:\n"
        "    if line.strip():\n"
        '        message.append(line.rstrip("\\n"))\n'
        "        continue\n"
        '    if message and message[0].startswith("600 "):\n'
        '        uri = next((s[5:] for s in message if s.startswith("URI: ")), "")\n'
        '        with pathlib.Path(__file__).with_name("denied-requests.log").open("a") as f:\n'
        '            f.write(uri + "\\n")\n'
        '        print("400 URI Failure\\nURI: " + uri + "\\nMessage: Offline acquisition forbidden\\n", flush=True)\n'
        "    message = []\n"
    )
    deny_method.chmod(0o500)
    if arm64:
        https_deny = state / "methods/https"
        https_deny.write_bytes(deny_method.read_bytes())
        https_deny.chmod(0o500)
    (state / "status").write_bytes(installed)
    sources = []
    for path, digest, uri, suite, component, name, info in entries:
        output = state / "lists" / name
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            if os.fstat(source.fileno()) != info:
                # atime may have changed during hashing; compare identities below.
                current = os.fstat(source.fileno())
                if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                ):
                    raise ValueError("APT_SOLVER_INDEX_CHANGED_DURING_COPY")
            src = gzip.GzipFile(fileobj=source) if path.suffix == ".gz" else source
            with output.open("xb") as dst:
                # A bounded streaming copy avoids retaining the Universe descriptions.
                total = 0
                while chunk := src.read(1024**2):
                    total += len(chunk)
                    if total > 256 * 1024**2:
                        raise ValueError("APT_SOLVER_INDEX_TOO_LARGE")
                    dst.write(chunk)
            if src is not source:
                src.close()
        current = path.lstat()
        if (
            current.st_dev,
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
            current.st_nlink,
        ) != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, 1) or _hash(path) != digest:
            raise ValueError("APT_SOLVER_INDEX_CHANGED_DURING_COPY")
        sources.append(f"deb [arch={architecture}] {uri} {suite} {component}\n")
    (state / "etc/sources.list").write_text("".join(sources))
    (state / "etc/trusted.gpg").write_bytes(b"")
    pins = []
    for row in parse_deb822(installed):
        if row.get("Status", "").split()[1:] != ["ok", "installed"]:
            continue
        name, version = row["Package"], row["Version"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name) or not re.fullmatch(
            r"[0-9][A-Za-z0-9.+:~\-]*", version
        ):
            raise ValueError("APT_SOLVER_STATUS_IDENTITY_INVALID")
        pins.append(f"Package: {name}\nPin: version {version}\nPin-Priority: 1001\n\n")
    (state / "etc/preferences").write_text("".join(pins))
    config = state / "apt.conf"
    config.write_text(
        f'Dir::Etc "{state}/etc";\nDir::Etc::main "-";\n'
        f'Dir::Etc::parts "{state}/etc/parts";\n'
        'Dir::Etc::sourcelist "sources.list";\nDir::Etc::sourceparts "-";\n'
        'Dir::Etc::preferences "preferences";\n'
        f'Dir::State "{state}";\nDir::State::lists "{state}/lists";\n'
        f'Dir::State::status "{state}/status";\n'
        f'Dir::Cache "{state}/cache";\nDir::Log "{state}/log";\n'
        f'Dir::Bin::Methods "{state}/methods";\n'
        f'APT::Architecture "{architecture}";\nAPT::Architectures {{ "{architecture}"; }};\n'
        'APT::Install-Recommends "false";\nAPT::Install-Suggests "false";\n'
        'Acquire::Languages "none";\nAcquire::AllowInsecureRepositories "false";\n'
        'APT::Get::AllowUnauthenticated "false";\n'
        'Debug::NoLocking "true";\n'
    )
    return config


def parse_new_install_plan(
    raw: str, installed: bytes, *, architecture: str = "amd64"
) -> dict[str, str]:
    """Reject removal, replacement, duplicate or off-target simulation actions."""
    if architecture not in {"amd64", "arm64"}:
        raise ValueError("APT_PLAN_TARGET_ARCHITECTURE")
    existing = {row["Package"] for row in parse_deb822(installed)}
    result = {}
    for line in raw.splitlines():
        if line.startswith("Remv "):
            raise ValueError("APT_PLAN_REMOVAL_FORBIDDEN")
        if line.startswith("Conf ") and line.split()[1].split(":")[0] in existing:
            raise ValueError("APT_PLAN_EXISTING_PACKAGE_CHANGE_FORBIDDEN")
        if not line.startswith("Inst "):
            continue
        match = re.fullmatch(
            rf"Inst ([a-z0-9][a-z0-9+.-]*)(?: \[[^]]+\])? \((\S+) .*\[({architecture}|all)\]\)",
            line,
        )
        if not match or match[1] in result:
            raise ValueError("APT_PLAN_AMBIGUOUS_OR_FOREIGN_ARCHITECTURE")
        if match[1] in existing:
            raise ValueError("APT_PLAN_EXISTING_PACKAGE_CHANGE_FORBIDDEN")
        result[match[1]] = match[2]
    if not result:
        raise ValueError("APT_PLAN_NO_NEW_PACKAGES")
    return result


def _require_release_exception(
    policy: DevTestReleaseFreshnessException,
    approval: IntegrationApproval | None,
    *,
    execution_mode: str,
    session_id: UUID | None,
    run_id: UUID | None,
    review_sha256: str | None,
    now: datetime,
) -> str:
    if (
        execution_mode != "DEV_TEST"
        or session_id != policy.session_id
        or run_id != policy.run_id
        or not policy.valid_from <= now < policy.expires_at
    ):
        raise ValueError("RELEASE_EXCEPTION_MODE_CONTEXT_OR_WINDOW_INVALID")
    if (
        approval is None
        or review_sha256 is None
        or not re.fullmatch(r"[a-f0-9]{64}", review_sha256)
        or approval.review_sha256 != review_sha256
    ):
        raise ValueError("RELEASE_EXCEPTION_EXPLICIT_APPROVAL_REQUIRED")
    digest = content_hash(policy.model_dump(mode="json"))
    approval.require(IntegrationAction.TOOL, digest, now=now)
    return digest


def claim_devtest_release_exception(
    policy: DevTestReleaseFreshnessException,
    approval: IntegrationApproval,
    *,
    release_proof: dict,
    execution_mode: str,
    session_id: UUID,
    run_id: UUID,
    review_sha256: str,
    now: datetime | None = None,
) -> dict:
    """Durably consume one Packages request before dispatch, never reset a claim.

    The executor must first COMMIT its Critical Audit and independently validate
    normal session/tool grants. Re-verifying local bytes may reuse the proof;
    another download cannot reuse this exclusive claim, including after restart.
    """
    instant = now or datetime.now(UTC)
    digest = _require_release_exception(
        policy,
        approval,
        execution_mode=execution_mode,
        session_id=session_id,
        run_id=run_id,
        review_sha256=review_sha256,
        now=instant,
    )
    if (
        release_proof.get("freshness_exception_sha256") != digest
        or release_proof.get("inrelease_sha256") != policy.release_sha256
        or not release_proof.get("signature_verified")
        or not release_proof.get("historical_snapshot_accepted")
    ):
        raise ValueError("RELEASE_EXCEPTION_ACCEPTED_PROOF_REQUIRED")
    root = Path(policy.output_root)
    no_symlink_ancestors(root)
    st = root.stat()
    if not root.is_dir() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("RELEASE_EXCEPTION_PRIVATE_ROOT_REQUIRED")
    claim = {
        "policy_sha256": digest,
        "approval_id": str(approval.approval_id),
        "session_id": str(session_id),
        "run_id": str(run_id),
        "release_sha256": policy.release_sha256,
        "purpose": policy.purpose,
        "packages_requests_consumed": 1,
        "claimed_at": instant.isoformat(),
    }
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        held = os.fstat(directory)
        if (held.st_dev, held.st_ino) != (st.st_dev, st.st_ino):
            raise ValueError("RELEASE_EXCEPTION_ROOT_REPLACED")
        fd = os.open(
            "freshness-exception-used.json",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory,
        )
        with os.fdopen(fd, "w") as stream:
            json.dump(claim, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(directory)
    finally:
        os.close(directory)
    return claim


def inspect_upstream_release_signature(
    inrelease: Path,
    keyring: Path,
    *,
    keyring_sha256: str,
    fingerprint: str,
    platform_scope: str = "ROS_NOBLE_AMD64",
) -> dict:
    """Cryptographic/platform evidence only; never a freshness acceptance."""
    from adaptive_agent_harness.harness._utils import read_regular

    if platform_scope not in {"ROS_NOBLE_AMD64", "DEBIAN_TRIXIE_ARM64"}:
        raise ValueError("UPSTREAM_SIGNATURE_PLATFORM_SCOPE")
    if not re.fullmatch(r"[0-9A-F]{40}", fingerprint) or not re.fullmatch(
        r"[a-f0-9]{64}", keyring_sha256
    ):
        raise ValueError("UPSTREAM_SIGNATURE_SCOPE_INVALID")
    signed, _ = read_regular(inrelease.parent, inrelease.name, 1024**2, reject_hardlinks=True)
    key, _ = read_regular(keyring.parent, keyring.name, 1024**2, reject_hardlinks=True)
    if not signed.startswith(
        b"-----BEGIN PGP SIGNED MESSAGE-----\n"
    ) or not signed.rstrip().endswith(b"-----END PGP SIGNATURE-----"):
        raise ValueError("UPSTREAM_INRELEASE_FORMAT_INVALID")
    if hashlib.sha256(key).hexdigest() != keyring_sha256:
        raise ValueError("UPSTREAM_KEYRING_CHANGED")
    with tempfile.TemporaryDirectory(prefix="aah-ros-release-", dir="/tmp") as tmp:
        home = Path(tmp)
        (home / "keyring.gpg").write_bytes(key)
        (home / "InRelease").write_bytes(signed)
        result = subprocess.run(
            [
                "/usr/bin/gpgv",
                "--homedir",
                str(home),
                "--status-fd",
                "2",
                "--keyring",
                str(home / "keyring.gpg"),
                "--output",
                "-",
                str(home / "InRelease"),
            ],
            capture_output=True,
            check=True,
            timeout=15,
        )
    status = result.stderr.decode(errors="replace").splitlines()
    signatures = [line.split()[2:] for line in status if line.startswith("[GNUPG:] VALIDSIG ")]
    bad = {"BADSIG", "ERRSIG", "EXPKEYSIG", "EXPSIG", "REVKEYSIG", "KEYEXPIRED", "SIGEXPIRED"}
    if (
        result.returncode != 0
        or len(result.stdout) > 1024**2
        or len(result.stderr) > 65536
        or any(line.startswith("[GNUPG:] ") and line.split()[1] in bad for line in status)
        or not 1 <= len(signatures) <= (1 if platform_scope == "ROS_NOBLE_AMD64" else 8)
        or any(len(sig) < 9 for sig in signatures)
    ):
        raise ValueError("UPSTREAM_SIGNATURE_INVALID")
    sig = next(
        (s for s in signatures if s[0] == fingerprint or (len(s) >= 10 and s[9] == fingerprint)),
        signatures[0],
    )
    # VALIDSIG: signer, date, timestamp, expiry, version, reserved, algorithm,
    # digest algorithm, class, optional primary-key fingerprint.
    if (sig[0] != fingerprint and (len(sig) < 10 or sig[9] != fingerprint)) or sig[7] not in {
        "8",
        "9",
        "10",
        "11",
    }:
        raise ValueError("UPSTREAM_SIGNATURE_IDENTITY_OR_DIGEST_INVALID")
    rows = parse_deb822(result.stdout)
    if len(rows) != 1:
        raise ValueError("UPSTREAM_RELEASE_INVALID")
    release = rows[0]
    platform_valid = (
        (
            release.get("Suite") == "noble"
            and release.get("Codename") == "noble"
            and "amd64" in release.get("Architectures", "").split()
        )
        if platform_scope == "ROS_NOBLE_AMD64"
        else (
            release.get("Origin") == "Debian"
            and release.get("Suite") in {"stable", "trixie"}
            and release.get("Codename") == "trixie"
            and "arm64" in release.get("Architectures", "").split()
        )
    )
    if not platform_valid or "main" not in release.get("Components", "").split():
        raise ValueError("UPSTREAM_RELEASE_PLATFORM_INVALID")
    return {
        "signature_verified": True,
        "fingerprint": fingerprint,
        "signer_fingerprint": sig[0],
        "keyring_sha256": keyring_sha256,
        "inrelease_sha256": hashlib.sha256(signed).hexdigest(),
        "release": release,
        "gpgv_status": result.stderr.decode(errors="replace"),
        "gpgv_exit_code": result.returncode,
        "freshness_checked": False,
        "freshness_accepted": False,
        "execution_authority": False,
        "platform_scope": platform_scope,
    }


def verify_upstream_release(
    inrelease: Path,
    keyring: Path,
    *,
    keyring_sha256: str,
    fingerprint: str,
    now: datetime | None = None,
    maximum_age_seconds: int = 7 * 86400,
    previous_release_date: datetime | None = None,
    execution_mode: str = "MANAGED",
    dev_test_exception: DevTestReleaseFreshnessException | None = None,
    exception_approval: IntegrationApproval | None = None,
    session_id: UUID | None = None,
    run_id: UUID | None = None,
    review_sha256: str | None = None,
) -> dict:
    """Authenticate supplied ROS Noble metadata with bounded freshness, no network.

    Signed Date plus an age limit only bounds replay when Valid-Until is absent.
    It does not establish the newest repository state or prevent replay inside
    that window. A previously accepted Date can additionally prevent rollback.
    """
    from email.utils import parsedate_to_datetime

    instant = now or datetime.now(UTC)
    if (
        instant.tzinfo is None
        or execution_mode not in {"MANAGED", "DEV_TEST"}
        or not 0 < maximum_age_seconds <= 7 * 86400
        or not re.fullmatch(r"[0-9A-F]{40}", fingerprint)
        or not re.fullmatch(r"[a-f0-9]{64}", keyring_sha256)
        or (previous_release_date is not None and previous_release_date.tzinfo is None)
    ):
        raise ValueError("UPSTREAM_RELEASE_POLICY_INVALID")
    signature = inspect_upstream_release_signature(
        inrelease, keyring, keyring_sha256=keyring_sha256, fingerprint=fingerprint
    )
    release = signature["release"]
    try:
        date = parsedate_to_datetime(release["Date"])
        expiry = (
            parsedate_to_datetime(release["Valid-Until"]) if release.get("Valid-Until") else None
        )
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("UPSTREAM_RELEASE_DATE_INVALID") from exc
    if date.tzinfo is None or (expiry is not None and expiry.tzinfo is None):
        raise ValueError("UPSTREAM_RELEASE_DATE_INVALID")
    exception_hash = None
    if dev_test_exception is not None:
        exception_hash = _require_release_exception(
            dev_test_exception,
            exception_approval,
            execution_mode=execution_mode,
            session_id=session_id,
            run_id=run_id,
            review_sha256=review_sha256,
            now=instant,
        )
        if (
            dev_test_exception.release_sha256 != signature["inrelease_sha256"]
            or dev_test_exception.release_date != date
            or dev_test_exception.keyring_sha256 != keyring_sha256
            or dev_test_exception.signing_fingerprint != fingerprint
        ):
            raise ValueError("RELEASE_EXCEPTION_PIN_MISMATCH")
    elif exception_approval is not None:
        raise ValueError("RELEASE_EXCEPTION_POLICY_REQUIRED")
    if (date - instant).total_seconds() > 300 or (
        (instant - date).total_seconds() > maximum_age_seconds and exception_hash is None
    ):
        raise ValueError("UPSTREAM_RELEASE_DATE_OUTSIDE_WINDOW")
    if expiry is not None and (expiry <= instant or expiry <= date):
        raise ValueError("UPSTREAM_RELEASE_EXPIRED")
    if previous_release_date is not None and date < previous_release_date:
        raise ValueError("UPSTREAM_RELEASE_ROLLBACK")
    entries = {}
    for line in release.get("SHA256", "").splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if (
            len(fields) != 3
            or not re.fullmatch(r"[a-f0-9]{64}", fields[0])
            or not fields[1].isdigit()
            or fields[2] in entries
        ):
            raise ValueError("UPSTREAM_RELEASE_SHA256_INVALID")
        entries[fields[2]] = {"sha256": fields[0], "size_bytes": int(fields[1])}
    if not entries:
        raise ValueError("UPSTREAM_RELEASE_SHA256_INVALID")
    return {
        "signature_verified": True,
        "fingerprint": fingerprint,
        "signer_fingerprint": signature["signer_fingerprint"],
        "keyring_sha256": keyring_sha256,
        "inrelease_sha256": signature["inrelease_sha256"],
        "release": release,
        "sha256_entries": entries,
        "date": date.isoformat(),
        "valid_until": expiry.isoformat() if expiry else None,
        "maximum_age_seconds": maximum_age_seconds,
        "previous_date_checked": previous_release_date is not None,
        "freshness": (
            "PINNED_HISTORICAL_DEV_TEST_EXCEPTION"
            if exception_hash is not None
            else "VALID_UNTIL_AND_AGE_CHECKED"
            if expiry
            else "BOUNDED_AGE_NO_SIGNED_EXPIRY"
        ),
        "newest_state_proven": False,
        "replay_within_window_excluded": False,
        "execution_authority": False,
        "freshness_exception_sha256": exception_hash,
        "historical_snapshot_accepted": exception_hash is not None,
        "freshness_proven": False,
        "one_time_packages_claim_required": exception_hash is not None,
        "signature_evidence": signature,
    }


def _bridge_dependency_inventory(rows: list[dict]) -> dict:
    """Conservative reachable record inventory, not a replacement for APT solving.

    Keep every version/alternative expression. Missing virtual/Ubuntu/installed
    providers remain unresolved; this never selects an upgrade or proves closure.
    """
    from collections import deque

    by_name = {}
    for row in rows:
        if row.get("Architecture") in {"amd64", "all"}:
            by_name.setdefault(row.get("Package"), []).append(row)
    pending = deque(["ros-jazzy-ros-gz-bridge"])
    seen, missing, records = set(), [], []
    while pending and len(seen) < 10000:
        name = pending.popleft()
        if name in seen:
            continue
        seen.add(name)
        matches = by_name.get(name, [])
        if not matches:
            missing.append(name)
        for row in matches:
            records.append(
                {
                    key: row.get(key)
                    for key in (
                        "Package",
                        "Version",
                        "Architecture",
                        "Filename",
                        "Size",
                        "SHA256",
                        "Depends",
                        "Pre-Depends",
                        "Conflicts",
                        "Breaks",
                        "Provides",
                        "Replaces",
                    )
                }
            )
            for field in ("Depends", "Pre-Depends"):
                for part in re.split(r"[,|]", row.get(field, "")):
                    match = re.match(r"\s*([a-z0-9][a-z0-9+.-]+)(?::[a-z0-9-]+)?", part)
                    if match and match[1] not in seen:
                        pending.append(match[1])
    return {
        "reachable_records": records,
        "unresolved_package_names": sorted(missing),
        "truncated": bool(pending),
        "semantics": "ALL_CANDIDATE_ALTERNATIVES_NOT_APT_RESOLUTION",
        "version_constraints_resolved": False,
        "installed_state_compared": False,
        "conflicts_resolved": False,
        "dependency_closure_verified": False,
    }


def verify_upstream_packages_index(
    inrelease: Path,
    index: Path,
    keyring: Path,
    *,
    keyring_sha256: str,
    fingerprint: str,
    index_relative: str,
    maximum_decoded_bytes: int = 256 * 1024**2,
    now: datetime | None = None,
    previous_release_date: datetime | None = None,
    execution_mode: str = "MANAGED",
    dev_test_exception: DevTestReleaseFreshnessException | None = None,
    exception_approval: IntegrationApproval | None = None,
    session_id: UUID | None = None,
    run_id: UUID | None = None,
    review_sha256: str | None = None,
) -> dict:
    """Verify raw/gzip index bytes against signed metadata; no installable closure."""
    import io
    from pathlib import PurePosixPath

    from adaptive_agent_harness.harness._utils import read_regular

    if (
        index_relative not in {"main/binary-amd64/Packages", "main/binary-amd64/Packages.gz"}
        or not 0 < maximum_decoded_bytes <= 256 * 1024**2
    ):
        raise ValueError("UPSTREAM_INDEX_SCOPE_INVALID")
    proof = verify_upstream_release(
        inrelease,
        keyring,
        keyring_sha256=keyring_sha256,
        fingerprint=fingerprint,
        now=now,
        previous_release_date=previous_release_date,
        execution_mode=execution_mode,
        dev_test_exception=dev_test_exception,
        exception_approval=exception_approval,
        session_id=session_id,
        run_id=run_id,
        review_sha256=review_sha256,
    )
    limit = 16 * 1024**2 if index_relative.endswith(".gz") else maximum_decoded_bytes
    raw, _ = read_regular(index.parent, index.name, limit, reject_hardlinks=True)
    entry = proof["sha256_entries"].get(index_relative)
    if entry != {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}:
        raise ValueError("UPSTREAM_INDEX_HASH_OR_SIZE_INVALID")
    decoded = bytearray()
    if index_relative.endswith(".gz"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                while block := stream.read(min(65536, maximum_decoded_bytes - len(decoded) + 1)):
                    decoded.extend(block)
                    if len(decoded) > maximum_decoded_bytes:
                        raise ValueError("UPSTREAM_INDEX_DECOMPRESSION_LIMIT")
        except (OSError, EOFError) as exc:
            raise ValueError("UPSTREAM_INDEX_COMPRESSION_INVALID") from exc
    else:
        decoded.extend(raw)
    digest = hashlib.sha256(decoded).hexdigest()
    plain = proof["sha256_entries"].get("main/binary-amd64/Packages")
    if plain is not None and plain != {"sha256": digest, "size_bytes": len(decoded)}:
        raise ValueError("UPSTREAM_DECODED_INDEX_HASH_OR_SIZE_INVALID")
    rows = parse_deb822(bytes(decoded))
    candidates = []
    for row in rows:
        if row.get("Package") != "ros-jazzy-ros-gz-bridge":
            continue
        path = PurePosixPath(row.get("Filename", ""))
        if (
            path.is_absolute()
            or ".." in path.parts
            or str(path) != row.get("Filename")
            or not re.fullmatch(r"pool/[A-Za-z0-9_+./~-]+\.deb", str(path))
            or row.get("Architecture") not in {"amd64", "all"}
        ):
            raise ValueError("UPSTREAM_BRIDGE_ROW_INVALID")
        item = DebianPackageLock(
            package=row["Package"],
            version=row["Version"],
            architecture=row["Architecture"],
            filename=path.name,
            size_bytes=int(row["Size"]),
            sha256=row["SHA256"],
        )
        candidates.append(
            {
                **item.model_dump(mode="json"),
                "repository_relative_path": str(path),
                **{
                    key: row.get(key)
                    for key in (
                        "Depends",
                        "Pre-Depends",
                        "Conflicts",
                        "Breaks",
                        "Provides",
                        "Replaces",
                    )
                },
            }
        )
    return {
        "release_proof": proof,
        "index_relative": index_relative,
        "index_sha256": entry["sha256"],
        "index_bytes": len(raw),
        "decoded_sha256": digest,
        "decoded_bytes": len(decoded),
        "package_rows": len(rows),
        "packages_index_verified": True,
        "bridge_candidates": candidates,
        "dependency_analysis": _bridge_dependency_inventory(rows),
        "version_automatically_selected": False,
        "dependency_closure_verified": False,
        "runtime_installed_state_verified": False,
        "oci_abi_verified": False,
        "execution_authority": False,
    }


def lock_upstream_packages(
    inrelease: Path,
    index: Path,
    keyring: Path,
    *,
    keyring_sha256: str,
    fingerprint: str,
    index_relative: str,
    requested: dict[str, str],
) -> dict:
    """Authenticate supplied official ROS metadata and pin exact binary rows.

    No fetching, package installation, dependency resolution or ABI assumption.
    The trust-anchor digest/fingerprint must come from the reviewed input. An
    indexed package lock alone is NOT an installable transitive dependency lock.
    """
    from pathlib import PurePosixPath

    from adaptive_agent_harness.harness._utils import read_regular

    if not requested or index_relative != "main/binary-amd64/Packages":
        raise ValueError("UPSTREAM_LOCK_SCOPE_INVALID")
    proof = verify_upstream_release(
        inrelease, keyring, keyring_sha256=keyring_sha256, fingerprint=fingerprint
    )
    release = proof["release"]
    raw, _ = read_regular(index.parent, index.name, 256 * 1024**2, reject_hardlinks=True)
    if proof["sha256_entries"].get(index_relative) != {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }:
        raise ValueError("UPSTREAM_INDEX_HASH_OR_SIZE_INVALID")
    rows = parse_deb822(raw)
    locks = []
    selected = []
    for name, version in sorted(requested.items()):
        candidates = [
            row
            for row in rows
            if row.get("Package") == name
            and row.get("Version") == version
            and row.get("Architecture") in {"amd64", "all"}
        ]
        if len(candidates) != 1:
            raise ValueError("UPSTREAM_PACKAGE_NOT_UNIQUE_OR_MISSING")
        row = candidates[0]
        relative = PurePosixPath(row.get("Filename", ""))
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not str(relative).startswith("pool/")
            or not re.fullmatch(r"pool/[A-Za-z0-9_+./~-]+\.deb", row.get("Filename", ""))
            or str(relative) != row.get("Filename")
        ):
            raise ValueError("UPSTREAM_PACKAGE_PATH_INVALID")
        lock = DebianPackageLock(
            package=name,
            version=version,
            architecture=row["Architecture"],
            filename=relative.name,
            size_bytes=int(row["Size"]),
            sha256=row["SHA256"],
        )
        locks.append(
            {
                **lock.model_dump(mode="json"),
                "download_url": "https://packages.ros.org/ros2/ubuntu/" + str(relative),
            }
        )
        selected.append(
            {
                "package": name,
                "repository_relative_path": str(relative),
                "depends": row.get("Depends"),
                "pre_depends": row.get("Pre-Depends"),
                "conflicts": row.get("Conflicts"),
                "breaks": row.get("Breaks"),
                "provides": row.get("Provides"),
                "replaces": row.get("Replaces"),
            }
        )
    return {
        "status": "AUTHENTICATED_INDEX_ROWS_ONLY",
        "release_proof": proof,
        "signature_verified": True,
        "signing_fingerprint": fingerprint,
        "keyring_sha256": keyring_sha256,
        "inrelease_sha256": proof["inrelease_sha256"],
        "index_sha256": hashlib.sha256(raw).hexdigest(),
        "repository_root": "https://packages.ros.org/ros2/ubuntu",
        "release_date": release.get("Date"),
        "valid_until": release.get("Valid-Until"),
        "freshness": ("VALID_UNTIL_CHECKED" if release.get("Valid-Until") else "NO_SIGNED_EXPIRY"),
        "packages": locks,
        "dependency_rows": selected,
        "dependency_closure_verified": False,
        "oci_runtime_abi_verified": False,
        "execution_authority": False,
        "remaining": "Resolve against the exact OCI dpkg status, use the existing signed local repository and validate_install_plan; no unreviewed upgrade/removal or native/vendor substitution.",
    }
