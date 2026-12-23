"""Historical evidence is preserved without granting current runtime acceptance."""

import hashlib
import json
from pathlib import Path

import pytest
from scripts import prepare_final_acceptance as acceptance


def test_integrity_is_not_runtime_or_acceptance_and_empty_is_rejected(tmp_path):
    (tmp_path / "report").write_bytes(b"historical")
    manifest = {"report": hashlib.sha256(b"historical").hexdigest()}
    result = acceptance.verify_files(tmp_path, manifest)
    assert result["verified"] and result["scope"] == "FILE_INTEGRITY_ONLY_NOT_RUNTIME_REVALIDATION"
    (tmp_path / "report").write_bytes(b"changed")
    with pytest.raises(ValueError, match="CHANGED"):
        acceptance.verify_files(tmp_path, manifest)
    with pytest.raises(ValueError, match="EMPTY"):
        acceptance.verify_files(tmp_path, {})


@pytest.mark.parametrize("kind", ["escape", "absolute", "symlink", "hardlink"])
def test_unsafe_evidence_paths_never_pass(tmp_path, kind):
    path = tmp_path / "file"
    path.write_bytes(b"fixture")
    name = "file"
    if kind == "escape":
        name = "../file"
    elif kind == "absolute":
        name = str(path)
    elif kind == "symlink":
        (tmp_path / "link").symlink_to(path)
        name = "link"
    else:
        import os

        os.link(path, tmp_path / "hardlink")
    with pytest.raises(ValueError):
        acceptance.verify_files(tmp_path, {name: hashlib.sha256(b"fixture").hexdigest()})


def test_acceptance_package_keeps_unknown_hardware_and_does_not_reset_old_state(
    tmp_path, monkeypatch
):
    report = tmp_path / "old.json"
    report.write_text('{"status":"HALTED"}')
    index = tmp_path / "index.json"
    index.write_text(json.dumps({"old.json": hashlib.sha256(report.read_bytes()).hexdigest()}))
    monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
    monkeypatch.setattr(
        acceptance,
        "EVIDENCE",
        {"scheduler": "old.json", "arm64_prior_evidence_index": "index.json"},
    )
    root = tmp_path / "artifacts/acceptance"
    result = acceptance.prepare(root)
    assert (
        result["procedure_prepared"]
        and not result["runtime_verified"]
        and not result["execution_authority"]
    )
    procedure = json.loads((root / "oct30-acceptance-procedure.json").read_bytes())
    assert procedure["ARM64_NATIVE_ABI_VERIFIED"] == "NOT_RUN"
    assert procedure["FINAL_INTEGRATION_ACCEPTANCE_READY"].startswith("BLOCKED")
    assert json.loads(report.read_bytes())["status"] == "HALTED"
    with pytest.raises(FileExistsError):
        acceptance.prepare(root)
