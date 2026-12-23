"""Recover only a pinned historical artifact chain; no approval inheritance."""

import json

import pytest
from scripts.prepare_arm64_runtime_closure import packaging_cached_provenance
from scripts.vision_dependency_metadata import sha


def prepared(root):
    filename = "packaging-26.3-py3-none-any.whl"
    row = {
        "name": "packaging",
        "version": "26.3",
        "filename": filename,
        "sha256": "a" * 64,
        "size_bytes": 4,
    }
    url = "https://files.pythonhosted.org/packages/fixture/" + filename
    metadata = root / "packaging-26.3.pypi.json"
    metadata.write_text(
        json.dumps(
            {
                "info": {"name": "packaging", "version": "26.3"},
                "urls": [
                    {
                        "filename": filename,
                        "digests": {"sha256": row["sha256"]},
                        "size": 4,
                        "url": url,
                    }
                ],
            }
        )
    )
    result = {"filename": filename, "sha256": row["sha256"], "bytes": 4}
    review = root / "A-backend-download-review.final.json"
    review.write_text(
        json.dumps(
            {
                "files": [
                    {
                        **result,
                        "metadata_file": metadata.name,
                        "metadata_sha256": sha(metadata),
                        "url": url,
                    }
                ]
            }
        )
    )
    for name in ("backend-acquisition-audit-once", "backend-acquisition-once"):
        (root / name).mkdir()
    (root / "backend-acquisition-audit-once/completion-report.json").write_text(
        json.dumps(
            {
                "verdict": "VERIFIED",
                "exit_code": 0,
                "approval_sha256": sha(review),
                "wheel_results": [result],
            }
        )
    )
    receipt = root / "backend-acquisition-once/receipt.json"
    receipt.write_text(json.dumps({"results": [result]}))
    return row, sha(review), receipt


def test_historical_chain_binds_exact_artifact_without_permission(tmp_path):
    row, digest, _ = prepared(tmp_path)
    result = packaging_cached_provenance(row, tmp_path, expected_review_sha=digest)
    assert result["verified"]
    assert result["scope"] == "HISTORICAL_ARTIFACT_SUPPLIER_ONLY_NO_RUNTIME_OR_NETWORK_AUTHORITY"
    assert len(result["files"]) == 4


@pytest.mark.parametrize("mutation", ["receipt", "metadata", "review"])
def test_changed_historical_evidence_cannot_close_supplier_gap(tmp_path, mutation):
    row, digest, receipt = prepared(tmp_path)
    if mutation == "receipt":
        receipt.write_text(
            json.dumps({"results": [{"filename": row["filename"], "sha256": "b" * 64, "bytes": 4}]})
        )
    if mutation == "metadata":
        (tmp_path / "packaging-26.3.pypi.json").write_text("{}")
    if mutation == "review":
        digest = "c" * 64
    with pytest.raises(ValueError):
        packaging_cached_provenance(row, tmp_path, expected_review_sha=digest)
