"""Final offline binding gates; catalog evidence never authorizes target execution."""

import ast
import hashlib
from email.parser import BytesParser
from pathlib import PurePosixPath

from adaptive_agent_harness.contracts.base import content_hash


def metadata_only_binding(package: dict, member: str, body: bytes) -> dict:
    """Bind verified publisher metadata only; blocked module bytes are not included."""
    message = BytesParser().parsebytes(body)
    if (
        hashlib.sha256(body).hexdigest() != package["metadata_sha256"]
        or message["Name"].lower() != package["name"]
        or message["Version"] != package["version"]
        or message.get("Requires-Python") != package["requires_python"]
        or message.get_all("Requires-Dist", []) != package["requirements"]
        or not member.endswith(".dist-info/METADATA")
    ):
        raise ValueError("ARM64_METADATA_ONLY_IDENTITY")
    return {
        "name": package["name"],
        "version": package["version"],
        "requires_python": package["requires_python"],
        "requirements": package["requirements"],
        "metadata_sha256": package["metadata_sha256"],
        "files": {member: {"sha256": package["metadata_sha256"], "bytes": len(body)}},
        "content_findings": [],
        "scope": "METADATA_ONLY_NOT_PACKAGE_CONTENT_APPROVAL",
        "source_wheel_sha256": package["artifact_sha256"],
        "runtime_reuse_approved": False,
    }


def docstring_match_evidence(body: bytes, matches: list[dict]) -> list[dict]:
    """Locate examples without exposing credential-like text or approving it."""
    spans = []
    for node in ast.walk(ast.parse(body)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr):
                value = node.body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    spans.append((value.lineno, value.end_lineno))
    return [
        {
            "line": match["line"],
            "inside_docstring": any(first <= match["line"] <= last for first, last in spans),
        }
        for match in matches
    ]


def payload_destination(path: str, package: str = "") -> str:
    """Keep package data; pin the sole data-scheme member in this artifact set."""
    if path.startswith("__aah_provenance__/"):
        if not package or PurePosixPath(package).name != package or package in {".", ".."}:
            raise ValueError("ARM64_PROVENANCE_PACKAGE_REQUIRED")
        return (
            "usr/local/share/aah/provenance/"
            + package
            + "/"
            + path.removeprefix("__aah_provenance__/")
        )
    if ".data/" in path:
        if path != "fonttools-4.65.0.data/data/share/man/man1/ttx.1":
            raise ValueError("ARM64_WHEEL_DATA_RELOCATION_REVIEW_REQUIRED")
        return "usr/local/share/man/man1/ttx.1"
    return "opt/vision-runtime/" + path


def merge_payload_member(inventory: dict, path: str, entry: dict) -> None:
    """Reject ambiguous installation destinations, including file/directory aliases."""
    name = PurePosixPath(path)
    if (
        not path
        or name.is_absolute()
        or str(name) != path
        or ".." in name.parts
        or "\\" in path
        or "\x00" in path
    ):
        raise ValueError("ARM64_PAYLOAD_PATH")
    if (
        path in inventory
        or any(str(p) in inventory for p in name.parents if str(p) != ".")
        or any(p.startswith(path + "/") for p in inventory)
    ):
        raise ValueError(f"ARM64_PAYLOAD_COLLISION:{path}")
    inventory[path] = entry


def final_lock_gates(
    *,
    content_approved: bool,
    freshness_accepted: bool,
    mounts_verified: bool,
    system_overlay_verified: bool,
    python_resolved: bool,
    runtime_rpath_approved: bool,
) -> dict:
    """Use explicit evidence gates, never truthy UNKNOWN strings or past approvals."""
    gates = {
        "ARM64_CONTENT_APPROVAL": content_approved,
        "SIGNED_METADATA_FRESHNESS_ACCEPTANCE": freshness_accepted,
        "MATERIALIZED_MOUNT_IDENTITY_AND_PERMISSIONS": mounts_verified,
        "SYSTEM_ROOTFS_OVERLAY": system_overlay_verified,
        "PYTHON_METADATA_RESOLUTION": python_resolved,
        "RUNTIME_RPATH_ENVIRONMENT_APPROVAL": runtime_rpath_approved,
    }
    if any(type(value) is not bool for value in gates.values()):
        raise ValueError("ARM64_EXPLICIT_BOOLEAN_EVIDENCE_REQUIRED")
    missing = [name for name, value in gates.items() if not value]
    return {
        "gates": gates,
        "blockers": missing,
        "dependency_lock_verified": not missing,
        "execution_authorized": False,
        "runtime_verified": False,
        "gate_fingerprint": content_hash(gates),
    }
