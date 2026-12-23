"""ARM64 system metadata over existing Debian parser/APT relations; no acquisition."""

import hashlib
import lzma
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from adaptive_agent_harness.contracts.arm64 import Arm64DebianArtifact
from adaptive_agent_harness.porting.apt_repository import (
    inspect_upstream_release_signature,
    parse_deb822,
)
from adaptive_agent_harness.porting.bridge_dependencies import AptRelations


def package_candidate(row: dict) -> dict:
    path = PurePosixPath(row["Filename"])
    decoded = unquote(str(path))
    if (
        path.is_absolute()
        or ".." in path.parts
        or str(path) != row["Filename"]
        or not re.fullmatch(r"pool/[A-Za-z0-9_+./~%-]+\.deb", str(path))
        or ".." in PurePosixPath(decoded).parts
        or PurePosixPath(decoded).parent != path.parent
        or not re.fullmatch(r"[A-Za-z0-9_+.:~-]+\.deb", PurePosixPath(decoded).name)
    ):
        raise ValueError("ARM64_DEB_REPOSITORY_PATH")
    if (
        not isinstance(row.get("Size"), str)
        or not row["Size"].isascii()
        or not row["Size"].isdigit()
    ):
        raise ValueError("ARM64_DEB_SIZE_INVALID")
    artifact = Arm64DebianArtifact(
        package=row["Package"],
        version=row["Version"],
        architecture=row["Architecture"],
        filename=path.name,
        size_bytes=int(row["Size"]),
        sha256=row["SHA256"],
    )
    return {
        **artifact.model_dump(mode="json"),
        "official_url": "https://deb.debian.org/debian/" + str(path),
        "Depends": row.get("Depends", ""),
        "Pre-Depends": row.get("Pre-Depends", ""),
        "Conflicts": row.get("Conflicts", ""),
        "Breaks": row.get("Breaks", ""),
        "ELF_symbols_and_soname_files": "UNKNOWN_UNTIL_ACTUAL_DEB_STATIC_INSPECTION",
    }


def inspect_arm64_system_index(
    inrelease: Path,
    index: Path,
    keyring: Path,
    *,
    keyring_sha256: str,
    fingerprint: str,
    now: datetime | None = None,
) -> dict:
    """Signed trixie/main index only, with bounded XZ and explicit freshness state."""
    from adaptive_agent_harness.harness._utils import read_regular

    proof = inspect_upstream_release_signature(
        inrelease,
        keyring,
        keyring_sha256=keyring_sha256,
        fingerprint=fingerprint,
        platform_scope="DEBIAN_TRIXIE_ARM64",
    )
    raw, _ = read_regular(index.parent, index.name, 32 * 1024**2, reject_hardlinks=True)
    descriptor = signed_index_descriptor(proof, now=now)
    entries = descriptor["entries"]
    if entries.get("main/binary-arm64/Packages.xz") != (hashlib.sha256(raw).hexdigest(), len(raw)):
        raise ValueError("ARM64_SIGNED_INDEX_SHA_SIZE")
    decoder = lzma.LZMADecompressor(memlimit=128 * 1024**2)
    decoded = decoder.decompress(raw, max_length=256 * 1024**2 + 1)
    if len(decoded) > 256 * 1024**2 or not decoder.eof or decoder.unused_data.strip(b"\0"):
        raise ValueError("ARM64_INDEX_EXPANDED_LIMIT")
    if entries.get("main/binary-arm64/Packages") != (
        hashlib.sha256(decoded).hexdigest(),
        len(decoded),
    ):
        raise ValueError("ARM64_SIGNED_DECODED_INDEX_SHA_SIZE")
    # Debian stable may omit Valid-Until; a signature is not proof of freshness.
    return {
        "release_proof": proof,
        "index_sha256": hashlib.sha256(raw).hexdigest(),
        "decoded_sha256": hashlib.sha256(decoded).hexdigest(),
        "rows": parse_deb822(decoded),
        "freshness": descriptor["freshness"],
        "freshness_accepted": descriptor["freshness_accepted"],
        "runtime_verified": False,
        "execution_authority": False,
    }


def signed_index_descriptor(proof: dict, *, now: datetime | None = None) -> dict:
    """Derive only the fixed ARM64 by-hash URL from an authenticated Release.

    A digest supplied by an unsigned caller is not acquisition authority.
    Callers must obtain proof from inspect_upstream_release_signature.
    """
    if not proof.get("signature_verified") or proof.get("platform_scope") != "DEBIAN_TRIXIE_ARM64":
        raise ValueError("ARM64_AUTHENTICATED_RELEASE_REQUIRED")
    entries = {}
    for line in proof["release"].get("SHA256", "").splitlines():
        if not line.strip():
            continue
        digest, size, name = line.split()
        if (
            name in entries
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not size.isascii()
            or not size.isdigit()
        ):
            raise ValueError("ARM64_RELEASE_INDEX_AMBIGUOUS")
        entries[name] = (digest, int(size))
    for member, maximum in (("Packages.xz", 32 * 1024**2), ("Packages", 256 * 1024**2)):
        value = entries.get("main/binary-arm64/" + member)
        if value is None or not 0 < value[1] <= maximum:
            raise ValueError("ARM64_SIGNED_INDEX_SIZE_LIMIT")
    release = proof["release"]
    current = now or datetime.now(UTC)
    date = parsedate_to_datetime(release["Date"])
    expiry = parsedate_to_datetime(release["Valid-Until"]) if release.get("Valid-Until") else None
    if date.tzinfo is None or current.tzinfo is None or date > current + timedelta(minutes=5):
        raise ValueError("ARM64_RELEASE_DATE_INVALID")
    if expiry and (expiry.tzinfo is None or expiry <= date or current >= expiry):
        raise ValueError("ARM64_RELEASE_EXPIRED")
    digest, size = entries["main/binary-arm64/Packages.xz"]
    return {
        "url": "https://deb.debian.org/debian/dists/trixie/main/binary-arm64/by-hash/SHA256/"
        + digest,
        "sha256": digest,
        "size_bytes": size,
        "entries": entries,
        "freshness": "VALID_UNTIL_CHECKED" if expiry else "UNKNOWN_NO_SIGNED_EXPIRY",
        "freshness_accepted": expiry is not None,
    }


def system_dependency_plan(
    installed: list[dict],
    candidates: list[dict],
    roots: tuple[str, ...],
    pins: dict[str, str],
    *,
    relations=None,
) -> dict:
    """Evaluate exact pins using APT semantics; never select arbitrary versions.

    Alternatives/virtual packages/Multi-Arch that cannot be uniquely satisfied
    remain blockers. This is not a replacement for the existing APT solver.
    """
    apt = relations or AptRelations(architecture="arm64")
    if not roots:
        raise ValueError("ARM64_SYSTEM_ROOTS_REQUIRED")
    current = {r["Package"]: r for r in installed if r.get("Status") == "install ok installed"}
    if len(current) != sum(r.get("Status") == "install ok installed" for r in installed):
        raise ValueError("ARM64_INSTALLED_PACKAGE_AMBIGUOUS")
    if any(r.get("Architecture") not in {"arm64", "all"} for r in current.values()):
        raise ValueError("ARM64_INSTALLED_ARCHITECTURE")
    available = {}
    for row in candidates:
        package_candidate(row)
        available.setdefault((row["Package"], row["Version"]), []).append(row)
    blockers, edges, selected = [], [], {}
    todo = list(roots)

    def matches(row, name, operator, version):
        base, _, qualifier = name.partition(":")
        if qualifier not in {"", "arm64", "native"}:
            return False
        if row["Package"] == base:
            return apt.satisfies(row["Version"], operator, version)
        for group in apt.parse(row.get("Provides", "")):
            for provided, provided_version, provided_operator in group:
                if provided == base and (
                    not operator
                    or (
                        provided_operator == "="
                        and apt.satisfies(provided_version, operator, version)
                    )
                ):
                    return True
        return False

    while todo:
        name = todo.pop(0)
        if name in selected:
            continue
        version = pins.get(name)
        if version is None:
            blockers.append("EXACT_PIN_REQUIRED:" + name)
            continue
        if name in current:
            if current[name]["Version"] != version:
                blockers.append("BASE_UPGRADE_NOT_APPROVED:" + name)
            continue
        rows = available.get((name, version), [])
        if len(rows) != 1:
            blockers.append("UNIQUE_ARM64_ARTIFACT_REQUIRED:" + name)
            continue
        selected[name] = row = rows[0]
        if len(selected) > 2048:
            raise ValueError("ARM64_DEPENDENCY_GRAPH_LIMIT")
        for field in ("Depends", "Pre-Depends"):
            for group in apt.parse(row.get(field, "")):
                satisfied, choices = [], set()
                for package, required, operator in group:
                    satisfied += [
                        r["Package"]
                        for r in current.values()
                        if matches(r, package, operator, required)
                    ]
                    base = package.split(":")[0]
                    for candidate in available.get((base, pins.get(base)), []):
                        if matches(candidate, package, operator, required):
                            choices.add(base)
                if satisfied:
                    status = "BASE_SATISFIED"
                elif len(choices) == 1:
                    status = "PINNED_ARTIFACT_REQUIRED"
                    todo.extend(choices)
                else:
                    status = "UNKNOWN_ALTERNATIVE_VIRTUAL_OR_UNPINNED"
                    blockers.append(status + ":" + name + ":" + field + ":" + str(group))
                edges.append({"package": name, "field": field, "group": group, "status": status})
    combined = [*current.values(), *selected.values()]
    for row in combined:
        for field in ("Conflicts", "Breaks"):
            for group in apt.parse(row.get(field, "")):
                for name, version, operator in group:
                    if name.partition(":")[2] not in {"", "arm64", "native"}:
                        blockers.append("UNSUPPORTED_CONFLICT_ARCH_QUALIFIER:" + name)
                    for other in combined:
                        if other is not row and matches(other, name, operator, version):
                            blockers.append(field + ":" + row["Package"] + ":" + other["Package"])
    artifacts = [package_candidate(r) for _, r in sorted(selected.items())]
    return {
        "scope": "EXACT_PIN_STATIC_CONSTRAINTS_NOT_INSTALL_OR_ABI_AUTHORITY",
        "artifacts": artifacts,
        "edges": edges,
        "blockers": sorted(set(blockers)),
        "new_deb_count": len(artifacts) if not blockers else None,
        "new_deb_bytes": sum(a["size_bytes"] for a in artifacts) if not blockers else None,
        "static_constraints_resolved": not blockers,
        "dependency_lock_verified": False,
        "runtime_verified": False,
    }
