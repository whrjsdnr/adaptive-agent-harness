"""Cached acquisition targets remain distinct from acquired executable evidence."""

from copy import deepcopy

import pytest
from pydantic import ValidationError
from scripts import prepare_arm64_foundation as preparation

from adaptive_agent_harness.porting.arm64_readiness import cached_base_candidate
from adaptive_agent_harness.porting.manager import PortingManager


def candidate():
    return {
        "repository": "docker.io/library/python",
        "platform": {"architecture": "arm64", "os": "linux", "variant": "v8"},
        "manifest_digest": "sha256:" + "a" * 64,
        "manifest_bytes": 100,
        "config": {
            "digest": "sha256:" + "b" * 64,
            "size": 20,
            "mediaType": "application/vnd.oci.image.config.v1+json",
        },
        "layers": [
            {
                "digest": "sha256:" + "c" * 64,
                "size": 40,
                "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
            }
        ],
        "compressed_blob_bytes": 60,
        "execution_authorized": True,
        "raw_manifest_digest_verified": True,
    }


def lock():
    return {
        "packages": [],
        "resolver": {"status": "UNKNOWN"},
        "native_search": {},
        "runtime_observation": {},
        "blockers": ["CONTENT_POLICY_REVIEW_REQUIRED:pydantic"],
    }


def test_metadata_inventory_cannot_inherit_registry_or_runtime_authority():
    source = candidate()
    before = deepcopy(source)
    result = cached_base_candidate(source)
    assert source == before
    assert result["manifest_and_blobs_bytes"] == 160
    assert not result["raw_manifest_digest_verified"]
    assert not result["rootfs_verified"] and not result["execution_authorized"]
    assert result["blobs"][0]["url"].startswith(
        "https://registry-1.docker.io/v2/library/python/blobs/sha256:"
    )


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("repository", "evil.test/library/python", "OFFICIAL_REPOSITORY"),
        ("platform", {"architecture": "amd64", "os": "linux"}, "PLATFORM"),
        ("platform", {"architecture": "arm64", "os": "windows"}, "PLATFORM"),
        ("platform", {"architecture": "arm64", "os": "linux", "variant": "v7"}, "VARIANT"),
        ("manifest_digest", "sha256:../../injected", "DIGEST"),
        ("manifest_bytes", True, "SIZE"),
        ("manifest_bytes", 513 * 1024**2, "SIZE"),
        ("compressed_blob_bytes", 59, "TOTAL_SIZE"),
        ("layers", [], "LAYERS"),
    ],
)
def test_bad_or_cross_arch_descriptor_rejected(field, value, error):
    source = candidate()
    source[field] = value
    with pytest.raises(ValueError, match=error):
        cached_base_candidate(source)


def test_duplicate_layer_and_wrong_media_rejected():
    source = candidate()
    source["layers"].append(deepcopy(source["layers"][0]))
    source["compressed_blob_bytes"] += 40
    with pytest.raises(ValueError, match="DUPLICATE"):
        cached_base_candidate(source)
    source = candidate()
    source["layers"][0]["mediaType"] = "application/x-executable"
    with pytest.raises(ValueError, match="MEDIA_TYPE"):
        cached_base_candidate(source)


def test_explicit_emulator_does_not_hide_foreign_child_exec_or_mount_gates():
    result = PortingManager().prepare_arm64_execution_foundation(lock(), (candidate(),), {})
    assert result["qemu"]["guest_subprocess"].startswith("BLOCKED_")
    assert result["mount_design"]["work"]["noexec"]
    assert result["mount_design"]["native_overlays"]["files"] is None
    assert not result["qemu"]["global_binfmt_changes"]
    assert not result["ARM64_HARNESS_READY"]
    assert result["commands"] == [] and result["approvals"] == []
    assert result["source_lock_blockers"] == lock()["blockers"]


def test_runtime_true_in_static_lock_is_rejected():
    source = lock()
    source["runtime_verified"] = True
    with pytest.raises(ValidationError):
        PortingManager().prepare_arm64_execution_foundation(source, (candidate(),), {})


def test_old_base_receipt_chain_tamper_is_rejected(monkeypatch):
    receipt = {
        "arm64": {
            "acquisition_review_sha256": "a" * 64,
            "static_plan_sha256": "b" * 64,
            "base_manifest_digest": "changed",
            "compressed_base_blob_bytes": 60,
        }
    }
    plan = {"base_registry_manifest_digest": candidate()["manifest_digest"]}
    monkeypatch.setattr(preparation, "load_json", lambda *a: next(documents))
    documents = iter([receipt, candidate(), plan])
    with pytest.raises(ValueError, match="CHAIN_MISMATCH"):
        preparation.historical_base_candidates()
