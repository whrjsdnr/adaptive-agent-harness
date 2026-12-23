"""Hash/copy the official ten-file SOC fixture inventory, without loading models."""

import hashlib
import json
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import relative_source_path
from adaptive_agent_harness.harness._utils import (
    canonical_json,
    no_symlink_ancestors,
    read_regular,
    write_package,
)

CATALOG_SHA256 = "c0764aa7e32a92e0baf3b271fc48ce50c1ac0a1c68084744de06677213a14a23"
MAX_FILE_BYTES = 48 * 1024**2
MAX_TOTAL_BYTES = 64 * 1024**2


def review_artifacts(root: Path, catalog: bytes, output: Path) -> Path:
    """Only a previously reviewed catalog is accepted; do not deserialize model files.

    This verifies file integrity, not trust in pickle/model loading or runtime ABI.
    Output is private and exclusive. The original artifact tree is never written.
    """
    no_symlink_ancestors(root.absolute())
    no_symlink_ancestors(output.parent.absolute())
    root = root.resolve(strict=True)
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(root) or root.is_relative_to(output):
        raise ValueError("SOC_ARTIFACT_OUTPUT_OVERLAPS_ORIGINAL")
    if hashlib.sha256(catalog).hexdigest() != CATALOG_SHA256:
        raise ValueError("SOC_ARTIFACT_CATALOG_MISMATCH")
    value = json.loads(catalog)
    bundles = value["bundles"]
    if set(bundles) != {"network-quality", "network-edge", "dns"}:
        raise ValueError("SOC_ARTIFACT_INVENTORY_MISMATCH")
    inventory = {}
    for bundle in bundles.values():
        for name, record in bundle["files"].items():
            relative_source_path(name)
            if name in inventory and inventory[name] != record:
                raise ValueError("SOC_ARTIFACT_INVENTORY_CONFLICT")
            inventory[name] = record
    if len(inventory) != 10:
        raise ValueError("SOC_ARTIFACT_INVENTORY_MISMATCH")
    files = {}
    total = 0
    for name, record in sorted(inventory.items()):
        data, _ = read_regular(root.absolute(), name, MAX_FILE_BYTES)
        if (
            len(data) != record["size_bytes"]
            or hashlib.sha256(data).hexdigest() != record["sha256"]
        ):
            raise ValueError("SOC_ARTIFACT_CONTENT_MISMATCH")
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("SOC_ARTIFACT_LIMIT")
        files["models/" + name] = (data, 0o444)
    report = {
        "contract": "soc-artifact-integrity:v1",
        "catalog_sha256": CATALOG_SHA256,
        "inventory_sha256": content_hash(inventory),
        "files": inventory,
        "verified_files": len(inventory),
        "total_bytes": total,
        "status": "HASH_VERIFIED",
        "models_loaded": False,
        "inference_verified": False,
        "maximum_file_bytes": MAX_FILE_BYTES,
        "maximum_total_bytes": MAX_TOTAL_BYTES,
    }
    files["integrity.json"] = (canonical_json(report), 0o600)
    directory = write_package(output.parent.absolute(), output.name, files, private=True)
    return directory / "integrity.json"
