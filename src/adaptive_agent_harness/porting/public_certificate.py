"""Exact public PEM static review. No trust-store update, import, extraction or TLS change."""

import ast
import base64
import binascii
import hashlib
import re
from datetime import UTC, datetime

from adaptive_agent_harness.contracts.harness import (
    reject_credentials,
    reject_packaging_content,
    relative_artifact_path,
)
from adaptive_agent_harness.contracts.wheel_policy import PublicCertificateStaticApproval


def inspect_pem_structure(body: bytes) -> dict:
    """Validate block/DER framing, explicitly not CA identity, signature or chain trust."""
    if len(body) > 1024**2:
        raise ValueError("PUBLIC_CERTIFICATE_SIZE")
    try:
        text = body.decode("ascii")
    except UnicodeError as exc:
        raise ValueError("PUBLIC_CERTIFICATE_ASCII") from exc
    blocks = []
    current = None
    comments = []
    for line in text.splitlines():
        if line == "-----BEGIN CERTIFICATE-----":
            if current is not None:
                raise ValueError("PUBLIC_CERTIFICATE_NESTED_BLOCK")
            current = []
        elif line == "-----END CERTIFICATE-----":
            if not current:
                raise ValueError("PUBLIC_CERTIFICATE_EMPTY_OR_UNPAIRED_END")
            try:
                der = base64.b64decode("".join(current), validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("PUBLIC_CERTIFICATE_BASE64") from exc
            if base64.b64encode(der).decode("ascii") != "".join(current):
                raise ValueError("PUBLIC_CERTIFICATE_NONCANONICAL_BASE64")
            if len(der) < 4 or der[0] != 0x30:
                raise ValueError("PUBLIC_CERTIFICATE_DER_SEQUENCE")
            length = der[1]
            offset = 2
            if length & 0x80:
                width = length & 0x7F
                if not 1 <= width <= 4 or len(der) < 2 + width or der[2] == 0:
                    raise ValueError("PUBLIC_CERTIFICATE_DER_LENGTH")
                length = int.from_bytes(der[2 : 2 + width], "big")
                offset += width
                if length < 128:
                    raise ValueError("PUBLIC_CERTIFICATE_DER_NONMINIMAL")
            if offset + length != len(der):
                raise ValueError("PUBLIC_CERTIFICATE_DER_LENGTH")
            blocks.append(hashlib.sha256(der).hexdigest())
            current = None
        elif current is not None:
            if not re.fullmatch(r"[A-Za-z0-9+/=]+", line):
                raise ValueError("PUBLIC_CERTIFICATE_BLOCK_CONTENT")
            current.append(line)
        elif not line.strip() or line.startswith("#"):
            comments.append(line)
        else:
            raise ValueError("PUBLIC_CERTIFICATE_NONPUBLIC_OR_TRAILING_CONTENT")
    if current is not None or not blocks:
        raise ValueError("PUBLIC_CERTIFICATE_UNCLOSED_OR_MISSING")
    reject_credentials("\n".join(comments))
    return {
        "certificate_blocks": len(blocks),
        "der_sha256": blocks,
        "structure": "PEM_AND_OUTER_DER_FRAMING_ONLY",
        "x509_signatures_or_chain_trust_verified": False,
        "trust_store_modified": False,
    }


def require_wheel(
    approval: PublicCertificateStaticApproval, wheel, environment_sha256: str | None
) -> None:
    approval = PublicCertificateStaticApproval.model_validate_json(approval.model_dump_json())
    if datetime.now(UTC) >= approval.expires_at:
        raise ValueError("PUBLIC_CERTIFICATE_APPROVAL_EXPIRED")
    if (
        environment_sha256 != approval.environment_sha256
        or wheel is None
        or (wheel.name, wheel.version, wheel.filename, wheel.sha256)
        != (approval.name, approval.version, approval.filename, approval.wheel_sha256)
    ):
        raise ValueError("PUBLIC_CERTIFICATE_EXACT_SCOPE_MISMATCH")


def require_member(
    approval: PublicCertificateStaticApproval, path: str, body: bytes, *, mode: int
) -> dict:
    relative_artifact_path(path)
    if (
        path != approval.member_path
        or len(body) != approval.member_bytes
        or hashlib.sha256(body).hexdigest() != approval.member_sha256
        or mode != 0o100644
    ):
        raise ValueError("PUBLIC_CERTIFICATE_MEMBER_CHANGED")
    result = inspect_pem_structure(body)
    if result["certificate_blocks"] != approval.certificate_blocks:
        raise ValueError("PUBLIC_CERTIFICATE_BLOCK_COUNT")
    return result


def require_test_marker(approval, path: str, body: bytes, *, mode: int) -> None:
    """Separate exact test assertion, not an exception for another PEM or full file scan."""
    if (
        path != approval.test_marker_path
        or len(body) != approval.test_marker_bytes
        or hashlib.sha256(body).hexdigest() != approval.test_marker_sha256
        or mode != approval.test_marker_mode
    ):
        raise ValueError("PUBLIC_CERTIFICATE_TEST_MARKER_CHANGED")
    tree = ast.parse(body)
    allowed = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Assert)
        and node.lineno == 13
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Constant)
        and node.test.left.value == "-----BEGIN CERTIFICATE-----"
        and len(node.test.ops) == 1
        and isinstance(node.test.ops[0], ast.In)
        and len(node.test.comparators) == 1
        and isinstance(node.test.comparators[0], ast.Name)
        and node.test.comparators[0].id == "content"
    ]
    if len(allowed) != 1 or body.count(b"-----BEGIN CERTIFICATE-----") != 1:
        raise ValueError("PUBLIC_CERTIFICATE_TEST_ASSERTION_SCOPE")
    # Mask just the exact reviewed marker for the ordinary scanner. The original
    # archive is never changed and the rest of the file still receives its scan.
    reject_packaging_content(
        path, body.replace(b"-----BEGIN CERTIFICATE-----", b"PUBLIC_CA_MARKER")
    )
