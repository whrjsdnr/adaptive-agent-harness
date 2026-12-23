"""Static dependency candidates never imply native execution success."""

import base64
import hashlib
from types import SimpleNamespace

import pytest
from scripts import inspect_vision_dependencies as inspect


def candidate(tmp_path):
    native = tmp_path / "cv2.abi3.so"
    native.write_bytes(b"fixture-native-content")
    return {
        "record_checked": [
            {
                "path": native.name,
                "bytes": native.stat().st_size,
                "record_hash": "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(native.read_bytes()).digest())
                .decode()
                .rstrip("="),
            }
        ],
        "WHEEL": "Tag: cp37-abi3-manylinux_2_17_x86_64\n",
    }


def test_needed_path_candidates_are_not_runtime_proof(tmp_path, monkeypatch):
    record = candidate(tmp_path)
    monkeypatch.setattr(
        inspect.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            stdout="ELF64 X86-64\n(NEEDED) [libGL.so.1]\n(NEEDED) [missing.so]"
        ),
    )
    result = inspect.opencv_target_abi_analysis(
        tmp_path, {"usr/lib/x86_64-linux-gnu/libGL.so.1": {}}, record
    )
    assert result["wheel_tags_intersect_cp312"]
    assert result["unresolved_NEEDED_paths"] == [
        {"consumer": "cv2.abi3.so", "needed": "missing.so"}
    ]
    assert not result["OPENCV_OCI_ABI_VERIFIED"] and not result["installation_authority"]
    record["WHEEL"] = "Tag: cp310-cp310-manylinux_2_17_x86_64\n"
    assert not inspect.opencv_target_abi_analysis(tmp_path, {}, record)[
        "wheel_tags_intersect_cp312"
    ]


def test_changed_record_rejected_before_readelf(tmp_path):
    record = candidate(tmp_path)
    (tmp_path / "cv2.abi3.so").write_bytes(b"changed")
    with pytest.raises(ValueError, match="RECORD_CHANGED"):
        inspect.opencv_target_abi_analysis(tmp_path, {}, record)


@pytest.mark.parametrize("failure", ["architecture", "replacement"])
def test_wrong_architecture_or_replaced_native_rejected(tmp_path, monkeypatch, failure):
    record = candidate(tmp_path)

    def readelf(*a, **k):
        if failure == "replacement":
            path = tmp_path / "cv2.abi3.so"
            path.unlink()
            path.write_bytes(b"fixture-native-content")
        return SimpleNamespace(
            stdout="ELF64 " + ("AArch64" if failure == "architecture" else "X86-64")
        )

    monkeypatch.setattr(inspect.subprocess, "run", readelf)
    with pytest.raises(ValueError, match="ARCHITECTURE_MISMATCH|REPLACED"):
        inspect.opencv_target_abi_analysis(tmp_path, {}, record)
