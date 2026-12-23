"""Read-only personal Wheel closure review; never installs or grants authority."""

import ast
import hashlib
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import parse_wheel_filename

from adaptive_agent_harness.contracts.environment import DependencyResolution, WheelArtifact
from adaptive_agent_harness.porting.build_backends import verified_members
from adaptive_agent_harness.porting.dependencies import audit_wheel, validate_wheel_closure


def review_wheels(inputs: list[dict], *, python_version: str = "3.12.14") -> dict:
    """Inspect exact local inputs for Linux x86_64, with no requested extras.

    Paths/digests originate from a reviewed inventory, never a package index.
    Reuses core archive, credential, RECORD and dependency validators. A SATISFIABLE
    graph is explicitly separate from installation policy and execution approval.
    """
    if not inputs:
        raise ValueError("INSTALL_INPUTS_REQUIRED")
    platforms = [f"manylinux_2_{v}_x86_64" for v in range(5, 18)] + [
        "manylinux2014_x86_64",
        "linux_x86_64",
    ]
    tags = set(cpython_tags((3, 12), platforms=platforms)) | set(
        compatible_tags((3, 12), interpreter="cp312", platforms=platforms)
    )
    distributions, wheels, blockers = [], [], []
    for item in inputs:
        path = Path(item["path"])
        name, version, _, wheel_tags = parse_wheel_filename(path.name)
        expected = WheelArtifact(
            name=name,
            version=str(version),
            filename=path.name,
            sha256=item["sha256"],
            size_bytes=item["size_bytes"],
        )
        members = verified_members(path.parent, expected, limit=64 * 1024**2)
        metadata = [raw for name, raw in members.items() if name.endswith(".dist-info/METADATA")]
        if len(metadata) != 1:
            raise ValueError("WHEEL_METADATA_COUNT")
        expected = expected.model_copy(
            update={"metadata_sha256": hashlib.sha256(metadata[0]).hexdigest()}
        )
        audit = audit_wheel(path.parent, path.name, expected=expected)
        dist = audit.distribution
        if not wheel_tags.intersection(tags):
            blockers.append("TARGET_TAG_MISMATCH:" + name)
        if dist.requires_python is None or python_version not in SpecifierSet(dist.requires_python):
            blockers.append("PYTHON_REQUIREMENT_UNSATISFIED:" + name)
        blockers.extend(name + ":" + finding for finding in audit.policy_findings)
        if audit.startup_hooks:
            blockers.append("STARTUP_HOOK_REVIEW_REQUIRED:" + name)
        distributions.append(dist)
        wheels.append(
            {
                **item,
                "name": name,
                "version": str(version),
                "requires_python": dist.requires_python,
                "requires_dist": dist.requirements,
                "tags": sorted(map(str, wheel_tags)),
                "record_verified": True,
                "unpacked_bytes": sum(map(len, members.values())),
                "member_count": len(members),
                "policy_findings": audit.policy_findings,
                "metadata_sha256": dist.artifact.metadata_sha256,
            }
        )
    resolution = DependencyResolution(wheels=tuple(d.artifact for d in distributions))
    status, reasons, graph = validate_wheel_closure(
        resolution, tuple(distributions), python_version=python_version
    )
    blockers.extend(reasons)
    lock = "".join(
        f"{w['name']}=={w['version']} --hash=sha256:{w['sha256']}\n"
        for w in sorted(wheels, key=lambda w: w["name"])
    )
    return {
        "python_version": python_version,
        "target": "Linux x86_64 CPython 3.12; glibc >=2.17 requires runtime verification",
        "selected_extras": [],
        "dependency_status": status,
        "graph": graph,
        "wheels": wheels,
        "requirements_lock": lock,
        "requirements_sha256": hashlib.sha256(lock.encode()).hexdigest(),
        "blockers": sorted(set(blockers)),
        "execution_authorized": False,
        "installed_cli_verified": False,
    }


def credential_match_context(body: bytes) -> dict:
    """Describe static match placement, never clear a finding or authorize content.

    A real credential can also appear in a docstring. Context alone is therefore
    not a FALSE_POSITIVE decision. No matched plaintext is returned.
    """
    from adaptive_agent_harness.porting.wheel_policy import (
        credential_matches,
        credential_scanner_hash,
    )

    text = body.decode("utf-8", errors="strict")
    matches = credential_matches(body)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {
            "classification": "UNKNOWN",
            "matches": [
                {
                    "rule_id": m.rule_id,
                    "line": m.line,
                    "context": "UNKNOWN_SYNTAX",
                    "matched_sha256": m.matched_sha256,
                }
                for m in matches
            ],
            "installation_authorized": False,
        }
    lines = text.splitlines(keepends=True)
    offsets, offset = [], 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)

    def position(line, byte_column):
        # AST columns count UTF8 bytes; scanner spans count Unicode characters.
        return offsets[line - 1] + len(lines[line - 1].encode()[:byte_column].decode())

    docstrings = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        first = node.body[0] if node.body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            value = first.value
            docstrings.append(
                (
                    position(value.lineno, value.col_offset),
                    position(value.end_lineno, value.end_col_offset),
                    getattr(node, "name", "module"),
                )
            )
    evidence = []
    for match in matches:
        containers = [
            name for start, end, name in docstrings if start <= match.start and match.end <= end
        ]
        evidence.append(
            {
                "rule_id": match.rule_id,
                "line": match.line,
                "start": match.start,
                "end": match.end,
                "matched_sha256": match.matched_sha256,
                "context": "DOCSTRING_LITERAL" if containers else "OTHER_SOURCE",
                "owners": containers,
            }
        )
    return {
        "classification": "UNKNOWN",
        "matches": evidence,
        "member_sha256": hashlib.sha256(body).hexdigest(),
        "scanner_sha256": credential_scanner_hash(),
        "installation_authorized": False,
    }
