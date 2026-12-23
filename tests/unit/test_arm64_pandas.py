"""Record partitions preserve the blocked publisher Wheel and runtime scope."""

import base64
import copy
import csv
import hashlib
import io

import pytest

from adaptive_agent_harness.porting.arm64_pandas import (
    SOURCE_SHA,
    inspect_projection,
    validate_partition,
)


@pytest.fixture
def projection():
    prefix = "pandas-2.2.2.dist-info/"
    bodies = {prefix + n: n.encode() for n in ("METADATA", "WHEEL", "LICENSE")}
    bodies.update({"pandas/__init__.py": b"# inert", "pandas/tests/test_fixture.py": b"# excluded"})
    out = io.StringIO()
    writer = csv.writer(out)
    for name, body in bodies.items():
        writer.writerow(
            [
                name,
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("="),
                str(len(body)),
            ]
        )
    writer.writerow([prefix + "RECORD", "", ""])
    record = out.getvalue().encode()
    bodies[prefix + "RECORD"] = record
    manifest = {"files": {}, "excluded": {}}
    for name, body in bodies.items():
        which = (
            "excluded" if name.startswith("pandas/tests/") or name.endswith("/RECORD") else "files"
        )
        manifest[which][name] = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    return manifest, record


def test_original_record_and_complete_disjoint_partition(projection):
    manifest, record = projection
    before = copy.deepcopy(manifest)
    validate_partition(manifest, record)
    assert manifest == before


@pytest.mark.parametrize(
    "mutation",
    [
        "hash",
        "size",
        "missing",
        "overlap",
        "test_retained",
        "runtime_excluded",
        "record_hash",
        "record_changed",
        "duplicate",
        "escape",
    ],
)
def test_unapproved_projection_cannot_hide_files_or_rewrite_record(projection, mutation):
    manifest, record = copy.deepcopy(projection)
    name = "pandas/__init__.py"
    if mutation == "hash":
        manifest["files"][name]["sha256"] = "0" * 64
    if mutation == "size":
        manifest["files"][name]["bytes"] += 1
    if mutation == "missing":
        del manifest["files"][name]
    if mutation == "overlap":
        manifest["excluded"][name] = manifest["files"][name]
    if mutation == "test_retained":
        manifest["files"]["pandas/tests/test_fixture.py"] = manifest["excluded"].pop(
            "pandas/tests/test_fixture.py"
        )
    if mutation == "runtime_excluded":
        manifest["excluded"][name] = manifest["files"].pop(name)
    if mutation == "record_hash":
        manifest["excluded"]["pandas-2.2.2.dist-info/RECORD"]["sha256"] = "0" * 64
    if mutation == "record_changed":
        record = record.replace(b"METADATA", b"CHANGED_")
    if mutation == "duplicate":
        record += record.splitlines(keepends=True)[0]
    if mutation == "escape":
        manifest["files"]["../outside.py"] = manifest["files"].pop(name)
        record = record.replace(name.encode(), b"../outside.py")
    with pytest.raises(ValueError):
        validate_partition(manifest, record)


@pytest.mark.parametrize(
    "mutation",
    [
        "architecture",
        "native_unknown",
        "hash",
        "extra_content",
        "content_cleared",
        "original_accepted",
        "missing_native",
        "version",
    ],
)
def test_target_projection_never_approves_wrong_or_additionally_blocked_source(tmp_path, mutation):
    report = {
        "artifact": {"name": "pandas", "version": "2.2.2", "sha256": SOURCE_SHA},
        "static_artifact_verified": False,
        "policy_findings": ["CONTENT_POLICY_REJECTED:pandas/tests/io/formats/style/test_html.py"],
        "record": {"record_valid": True},
        "native_files": [{"elf": {"status": "STATIC_PARSED", "machine": 183}} for _ in range(44)],
    }
    if mutation == "architecture":
        report["native_files"][0]["elf"]["machine"] = 62
    if mutation == "native_unknown":
        report["native_files"][0]["elf"]["status"] = "UNKNOWN"
    if mutation == "hash":
        report["artifact"]["sha256"] = "0" * 64
    if mutation == "extra_content":
        report["policy_findings"].append("ANOTHER_FINDING")
    if mutation == "content_cleared":
        report["policy_findings"] = []
    if mutation == "original_accepted":
        report["static_artifact_verified"] = True
    if mutation == "missing_native":
        report["native_files"].pop()
    if mutation == "version":
        report["artifact"]["version"] = "2.2.3"
    with pytest.raises(ValueError, match="SOURCE_POLICY_OR_NATIVE"):
        inspect_projection(tmp_path, report)
