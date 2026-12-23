"""Metadata-only exact ARM64 solver binding; APT execution/restore are fixtures."""

import hashlib
import json
import lzma
import subprocess
from pathlib import Path

import pytest
from scripts import analyze_arm64_system_metadata as analysis


def package(name, **extra):
    return {
        "Package": name,
        "Version": "1",
        "Architecture": "arm64",
        "Filename": f"pool/main/f/{name}/{name}_1_arm64.deb",
        "Size": "10",
        "SHA256": "a" * 64,
        **extra,
    }


def test_solver_pins_cannot_bind_duplicate_or_foreign_package_metadata():
    p = package("libgl1")
    assert analysis.candidate_rows([p], {"libgl1": "1"}) == [p]
    for rows in (
        [p, p],
        [package("libgl1", Architecture="amd64")],
        [package("libgl1", Version="2")],
        [package("libgl1", SHA256="bad")],
    ):
        with pytest.raises(ValueError):
            analysis.candidate_rows(rows, {"libgl1": "1"})


@pytest.fixture
def metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
    root = tmp_path / "artifacts/review"
    execution = root / "execution"
    execution.mkdir(parents=True)
    (execution / "final-report.json").write_text(
        json.dumps(
            {"status": "COMPLETED_METADATA_ONLY", "first_failure": None, "secondary_errors": []}
        )
    )
    prior = tmp_path / "artifacts/prior/prepared-final-r2"
    prior.mkdir(parents=True)
    status = prior / "base-status"
    status.write_bytes(
        b"Package: libc6\nVersion: 2.41\nArchitecture: arm64\nStatus: install ok installed\n\n"
    )
    index = prior / "final-evidence-index.json"
    index.write_text(
        json.dumps(
            {str(status.relative_to(tmp_path)): hashlib.sha256(status.read_bytes()).hexdigest()}
        )
    )
    review = root / "execution-approval-request.json"
    review.write_text(
        json.dumps(
            {"scope": {"bound_files": {str(index): hashlib.sha256(index.read_bytes()).hexdigest()}}}
        )
    )
    (execution / "claim.json").write_text(
        json.dumps(
            {
                "operation": "DEBIAN_TRIXIE_ARM64_SIGNED_METADATA_ONLY_V1",
                "review_sha256": hashlib.sha256(review.read_bytes()).hexdigest(),
            }
        )
    )
    rows = [package(n) for n in analysis.ROOTS]
    decoded = (
        "\n\n".join("\n".join(f"{k}: {v}" for k, v in r.items()) for r in rows).encode() + b"\n\n"
    )
    compressed = lzma.compress(decoded)
    (execution / "metadata-1.partial").write_bytes(compressed)
    (execution / "candidate-1.json").write_text(
        json.dumps(
            {
                "index_sha256": hashlib.sha256(compressed).hexdigest(),
                "decoded_sha256": hashlib.sha256(decoded).hexdigest(),
                "freshness": "UNKNOWN_NO_SIGNED_EXPIRY",
                "freshness_accepted": False,
            }
        )
    )
    monkeypatch.setattr(
        analysis, "restore", lambda p: {"verified": True, "scope": "OFFLINE_TEST_FIXTURE"}
    )
    return execution, status, tmp_path / "artifacts/analysis"


def test_offline_solver_uses_simulation_private_configuration_and_never_runtime_pass(
    metadata, monkeypatch
):
    execution, status, output = metadata

    def apt(argv, **kwargs):
        assert argv[:2] == ["/usr/bin/apt-get", "--simulate"]
        assert "--yes" not in argv and "--no-install-recommends" in argv
        assert Path(kwargs["env"]["APT_CONFIG"]).is_relative_to(output)
        assert 'APT::Architecture "arm64"' in Path(kwargs["env"]["APT_CONFIG"]).read_text()
        assert all(f"{n}=1" in argv for n in analysis.ROOTS)
        return subprocess.CompletedProcess(
            argv,
            0,
            "\n".join(f"Inst {n} (1 fixture [arm64])" for n in analysis.ROOTS).encode(),
            b"",
        )

    monkeypatch.setattr(analysis.subprocess, "run", apt)
    result = analysis.analyze(execution, output, status)
    assert result["new_deb_count"] == 7 and result["new_deb_bytes"] == 70
    assert result["static_constraint_blockers"] == []
    assert not result["freshness_accepted"] and not result["dependency_lock_verified"]
    assert not result["runtime_verified"] and not result["execution_authority"]
    assert result["DEB_files_downloaded"] == result["base_upgrades_or_removals"] == 0


@pytest.mark.parametrize("change", ["review", "status", "index", "decoded", "halted"])
def test_tampered_metadata_is_rejected_before_apt_invocation(metadata, change):
    execution, status, output = metadata
    if change == "review":
        p = execution.parent / "execution-approval-request.json"
        p.write_text(p.read_text() + " ")
    elif change == "status":
        status.write_bytes(status.read_bytes() + b"tampered")
    elif change == "index":
        (execution / "metadata-1.partial").write_bytes(b"tampered")
    elif change == "halted":
        (execution / "final-report.json").write_text(json.dumps({"status": "HALTED"}))
    else:
        p = execution / "candidate-1.json"
        raw = json.loads(p.read_bytes())
        raw["decoded_sha256"] = "0" * 64
        p.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        analysis.analyze(execution, output, status)
    assert not output.exists()
