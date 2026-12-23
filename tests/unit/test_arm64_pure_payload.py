"""New inert ZIPs bind actual pure bytes; no imports, exceptions or runtime authority."""

import hashlib
import json
import os

import pytest

from adaptive_agent_harness.porting.vision_packaging import (
    prepare_pure_runtime_payload,
    verify_pure_runtime_payload,
)


def fixture():
    members = {
        "site/tiny/__init__.py": b'raise RuntimeError("must never run")\n',
        "site/tiny-1.dist-info/METADATA": b"Name: tiny\nVersion: 1\nRequires-Python: >=3.9\n",
        "site/tiny-1.dist-info/LICENSE": b"fixture license\n",
    }
    binding = {
        "name": "tiny",
        "version": "1",
        "metadata_sha256": hashlib.sha256(members["site/tiny-1.dist-info/METADATA"]).hexdigest(),
        "content_findings": [],
        "files": {
            n: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b), "elf": None}
            for n, b in members.items()
        },
    }
    return members, binding


def test_pure_payload_preserves_source_and_original_record_without_import(tmp_path):
    members, binding = fixture()
    root = prepare_pure_runtime_payload(
        tmp_path,
        binding,
        members,
        strip_prefix="site/",
        extra_members={"__aah_provenance__/original-RECORD.csv": b"original unchanged record\n"},
    )
    proof = verify_pure_runtime_payload(root)
    assert proof["files"] == 3 and proof["provenance_files"] == 1
    assert not proof["runtime_import_verified"] and not proof["execution_authority"]
    assert verify_pure_runtime_payload(root, proof["manifest_sha256"])["verified"]
    with pytest.raises(ValueError, match="MANIFEST_HASH"):
        verify_pure_runtime_payload(root, "f" * 64)
    assert (
        binding["files"]["site/tiny/__init__.py"]["sha256"]
        == hashlib.sha256(members["site/tiny/__init__.py"]).hexdigest()
    )
    with pytest.raises(ValueError):
        # Existing output cannot be silently overwritten.
        prepare_pure_runtime_payload(tmp_path, binding, members, strip_prefix="site/")


@pytest.mark.parametrize(
    "mutation", ["hash", "missing", "metadata", "prefix", "native", "path", "policy"]
)
def test_preparation_rejects_unbound_or_dangerous_source(tmp_path, mutation):
    members, binding = fixture()
    prefix = "site/"
    if mutation == "hash":
        members["site/tiny/__init__.py"] += b"changed"
    if mutation == "missing":
        members.pop("site/tiny/__init__.py")
    if mutation == "metadata":
        binding["metadata_sha256"] = "f" * 64
    if mutation == "prefix":
        prefix = "another/"
    if mutation in {"native", "path"}:
        name, body = (
            ("site/tiny/data.bin", b"\x7fELFnative")
            if mutation == "native"
            else ("site/../escape", b"data")
        )
        members[name] = body
        binding["files"][name] = {
            "sha256": hashlib.sha256(body).hexdigest(),
            "bytes": len(body),
            "elf": None,
        }
    if mutation == "policy":
        binding["content_findings"] = ["blocked"]
    with pytest.raises(ValueError):
        prepare_pure_runtime_payload(tmp_path, binding, members, strip_prefix=prefix)


@pytest.mark.parametrize("mutation", ["zip", "manifest-authority", "source-binding"])
def test_restore_detects_changed_payload_or_authority(tmp_path, mutation):
    members, binding = fixture()
    root = prepare_pure_runtime_payload(tmp_path, binding, members, strip_prefix="site/")
    if mutation == "zip":
        p = root / "runtime.zip"
        p.chmod(0o644)
        p.write_bytes(p.read_bytes() + b"changed")
        p.chmod(0o444)
    elif mutation == "manifest-authority":
        p = root / "manifest.json"
        r = json.loads(p.read_bytes())
        r["execution_authority"] = True
        p.chmod(0o644)
        p.write_text(json.dumps(r))
        p.chmod(0o444)
    else:
        p = root / "source-binding.json"
        p.chmod(0o644)
        p.write_text("{}")
        p.chmod(0o444)
    with pytest.raises(ValueError):
        verify_pure_runtime_payload(root)


def test_hardlink_or_symlink_cannot_replace_a_payload(tmp_path):
    members, binding = fixture()
    root = prepare_pure_runtime_payload(tmp_path, binding, members, strip_prefix="site/")
    link = tmp_path / "alias.zip"
    os.link(root / "runtime.zip", link)
    with pytest.raises(ValueError):
        verify_pure_runtime_payload(root)
    link.unlink()
    root.chmod(0o755)
    (root / "runtime.zip").unlink()
    (root / "runtime.zip").symlink_to(tmp_path / "missing.zip")
    with pytest.raises(ValueError):
        verify_pure_runtime_payload(root)
