"""Artifact binding is static evidence, never an installation or reuse authority."""

import base64
import csv
import hashlib
import io

import pytest

from adaptive_agent_harness.contracts.environment import DistributionMetadata
from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver
from adaptive_agent_harness.porting.vision_bindings import (
    bind_image_record,
    bind_local_record,
    bound_metadata,
)


def case():
    site = "usr/local/lib/python3.12/dist-packages"
    info = "tiny-1.0.dist-info"
    meta = b"Name: tiny\nVersion: 1.0\nRequires-Python: >=3.9\n"
    wheel = b"Wheel-Version: 1.0\nTag: py3-none-any\n"
    files = {
        "tiny/__init__.py": b'raise RuntimeError("never import")\n',
        info + "/METADATA": meta,
        info + "/WHEEL": wheel,
    }
    rows = [
        [
            n,
            "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b).digest()).decode().rstrip("="),
            len(b),
        ]
        for n, b in files.items()
    ]
    rows.append([info + "/RECORD", "", ""])
    stream = io.StringIO()
    csv.writer(stream).writerows(rows)
    files[info + "/RECORD"] = stream.getvalue().encode()
    entries = {
        site + "/" + n: {"kind": "regular", "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
        for n, b in files.items()
    }
    return site, info, files, entries


def test_image_record_is_bound_to_exact_file_hashes_without_installer_authority():
    site, info, files, entries = case()
    binding = bind_image_record(
        entries,
        site,
        info,
        files[info + "/RECORD"],
        files[info + "/METADATA"],
        files[info + "/WHEEL"],
        "a" * 64,
    )
    result = bound_metadata(binding, "image fixture")
    assert result.origin == "BOUND_RUNTIME" and result.artifact_binding_sha256
    assert not binding["execution_verified"]


@pytest.mark.parametrize("mutation", ["file-hash", "size", "missing", "metadata"])
def test_image_record_mismatch_blocks_binding(mutation):
    site, info, files, entries = case()
    if mutation == "file-hash":
        entries[site + "/tiny/__init__.py"]["sha256"] = "0" * 64
    if mutation == "size":
        entries[site + "/tiny/__init__.py"]["size"] = 999
    if mutation == "missing":
        del entries[site + "/tiny/__init__.py"]
    if mutation == "metadata":
        files[info + "/METADATA"] += b"changed"
    with pytest.raises(ValueError):
        bind_image_record(
            entries,
            site,
            info,
            files[info + "/RECORD"],
            files[info + "/METADATA"],
            files[info + "/WHEEL"],
            "a" * 64,
        )


def test_local_record_rehash_detects_changed_source(tmp_path):
    _, info, files, _ = case()
    for n, b in files.items():
        p = tmp_path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    binding = bind_local_record(tmp_path, info)
    assert len(binding["files"]) == 3 and not binding["new_environment_reuse_approved"]
    (tmp_path / "tiny/__init__.py").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="LOCAL_RECORD_HASH"):
        bind_local_record(tmp_path, info)


def test_bound_metadata_requires_digest_and_cannot_reach_managed_resolver():
    with pytest.raises(ValueError, match="BINDING_REQUIRED"):
        DistributionMetadata(
            name="tiny", version="1.0", sha256="a" * 64, reference="fixture", origin="BOUND_RUNTIME"
        )
    m = DistributionMetadata(
        name="tiny",
        version="1.0",
        sha256="a" * 64,
        reference="fixture",
        origin="BOUND_RUNTIME",
        artifact_binding_sha256="b" * 64,
    )
    with pytest.raises(ValueError, match="STATIC_RESOLUTION_ONLY"):
        EnvironmentDependencyResolver().reconcile(
            None,
            locks=(),
            python_version="3.12.3",
            compatible_tags=("py3-none-any",),
            metadata=(m,),
        )


def test_abi_tag_mismatch_and_new_environment_reuse_boundary():
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.porting.vision_bindings import binding_abi

    binding = {"files": {}, "WHEEL": "Tag: cp310-cp310-manylinux_2_17_x86_64\n"}
    with pytest.raises(ValueError, match="ABI_TAG_MISMATCH"):
        binding_abi(binding)
    binding["WHEEL"] = "Tag: cp312-cp312-manylinux_2_28_x86_64\n"
    assert binding_abi(binding)["target_tag_compatible"]
    context = {"payload": "a" * 64, "environment": "old"}
    approval = IntegrationApproval(
        action="INVOKE_TOOL",
        subject_sha256=content_hash(context),
        approved_by="offline fixture",
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
        status="APPROVED",
    )
    with pytest.raises(ValueError):
        approval.require("INVOKE_TOOL", content_hash(context | {"environment": "new"}))


def test_dpkg_runtime_hash_mismatch_is_not_treated_as_wheel_record():
    from adaptive_agent_harness.porting.vision_bindings import bind_dpkg_subset

    name = "usr/lib/python3/dist-packages/tiny.egg-info/PKG-INFO"
    raw = b"Name: tiny\nVersion: 1.0\n"
    entry = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    checked = {name: {"sha256": entry["sha256"], "md5": hashlib.md5(raw).hexdigest()}}
    md5 = (checked[name]["md5"] + "  " + name + "\n").encode()
    args = (
        {name: entry},
        checked,
        md5,
        name,
        raw,
        {"Status": "install ok installed"},
        "a" * 64,
        ("usr/lib/python3/dist-packages/",),
    )
    d = bind_dpkg_subset(*args)
    assert d["RECORD"] == "NOT_PRESENT_DEBIAN_PACKAGE"
    checked[name]["md5"] = "0" * 32
    with pytest.raises(ValueError, match="MD5_MISMATCH"):
        bind_dpkg_subset(*args)


def test_captured_dpkg_text_and_raw_bytes_share_parser_contract():
    from adaptive_agent_harness.porting.vision_bindings import installed_status

    raw = "Package: python3\nStatus: install ok installed\nVersion: 3.12.3\nArchitecture: amd64\n\n"
    assert installed_status(raw) == installed_status(raw.encode())
    assert installed_status(raw)["python3"]["Version"] == "3.12.3"


def test_unknown_dynamic_contract_is_not_misreported_as_wrong_architecture():
    from adaptive_agent_harness.porting.vision_bindings import binding_abi

    binding = {
        "files": {
            "lib.so": {
                "elf": {
                    "status": "UNKNOWN_MALFORMED_OR_DYNAMIC_CONTRACT",
                    "reason": "PX4_DYNAMIC_UNSAFE_SEARCH_PATH",
                }
            }
        },
        "WHEEL": "Tag: cp312-cp312-manylinux_2_28_x86_64\n",
    }
    result = binding_abi(binding)
    assert result["architecture_unknown"] == ["lib.so"]
    assert result["static_dynamic_contract_unknown"] == ["lib.so"]
    assert not result["native_ABI_verified"]
    binding["files"]["lib.so"]["elf"] = {"status": "STATIC_PARSED", "machine": 183}
    with pytest.raises(ValueError, match="ARCHITECTURE_MISMATCH"):
        binding_abi(binding)


def test_static_lock_restore_detects_artifact_and_version_tamper(tmp_path):
    import json

    from adaptive_agent_harness.porting.vision_bindings import verify_static_lock

    artifact = tmp_path / "binding.json"
    artifact.write_bytes(b"fixture")
    lock = {
        "protocol": "VISION_STATIC_ARTIFACT_LOCK_V1",
        "resolver": {"status": "SATISFIABLE", "reasons": [], "selected_versions": {"tiny": "1.0"}},
        "packages": [
            {
                "name": "tiny",
                "version": "1.0",
                "binding_path": str(artifact),
                "artifact_sha256": hashlib.sha256(b"fixture").hexdigest(),
            }
        ],
        "runtime_verified": False,
        "execution_authorized": False,
    }
    path = tmp_path / "static-lock.json"
    path.write_text(json.dumps(lock))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert verify_static_lock(path, digest)["read_only"]
    artifact.write_bytes(b"changed")
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        verify_static_lock(path, digest)
    artifact.write_bytes(b"fixture")
    lock["packages"][0]["version"] = "2.0"
    path.write_text(json.dumps(lock))
    with pytest.raises(ValueError, match="VERSION_MISMATCH"):
        verify_static_lock(path, hashlib.sha256(path.read_bytes()).hexdigest())
