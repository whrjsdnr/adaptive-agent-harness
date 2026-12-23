"""Runtime-only pandas projection retains source evidence and never imports payloads."""

import base64
import csv
import hashlib
import io
import zipfile

import pytest

from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.porting.vision_packaging import (
    prepare_pandas_runtime_payload,
    verify_pandas_runtime_payload,
)


def source(root, *, bad_runtime=False, test_import=False):
    prefix = "pandas-2.2.2.dist-info/"
    files = {
        "pandas/__init__.py": b'raise RuntimeError("fixture must never execute")\n',
        "pandas/tests/io/test_example.py": b'link = "http://user:password@example.invalid"\n',
        prefix + "METADATA": b"Name: pandas\nVersion: 2.2.2\nRequires-Python: >=3.9\n",
        prefix + "WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
        prefix + "LICENSE": b"Inert test fixture license\n",
    }
    if bad_runtime:
        files["pandas/runtime.py"] = files["pandas/tests/io/test_example.py"]
    if test_import:
        files["pandas/runtime.py"] = b"import pandas.tests\n"
    rows = [
        [
            n,
            "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(b).digest()).decode().rstrip("="),
            len(b),
        ]
        for n, b in files.items()
    ]
    rows.append([prefix + "RECORD", "", ""])
    stream = io.StringIO()
    csv.writer(stream).writerows(rows)
    files[prefix + "RECORD"] = stream.getvalue().encode()
    p = root / "pandas-2.2.2-py3-none-any.whl"
    with zipfile.ZipFile(p, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    return p, WheelArtifact(
        name="pandas",
        version="2.2.2",
        filename=p.name,
        sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
        size_bytes=p.stat().st_size,
    )


def test_projection_preserves_record_license_and_original(tmp_path):
    p, w = source(tmp_path)
    before = p.read_bytes()
    dest = tmp_path / "projection"
    manifest = prepare_pandas_runtime_payload(tmp_path, w, dest)
    digest = hashlib.sha256((dest / "manifest.json").read_bytes()).hexdigest()
    result = verify_pandas_runtime_payload(dest, digest)
    assert result["verified"] and not result["runtime_import_verified"]
    assert p.read_bytes() == before
    with zipfile.ZipFile(dest / "runtime.zip") as z, zipfile.ZipFile(p) as original:
        assert all(
            not n.startswith("pandas/tests/") and not n.endswith(".dist-info/RECORD")
            for n in z.namelist()
        )
        assert set(z.namelist()) == set(manifest["files"])
        for n in z.namelist():
            assert z.read(n) == original.read(n)
        assert (dest / "original-RECORD.csv").read_bytes() == original.read(
            "pandas-2.2.2.dist-info/RECORD"
        )
    with pytest.raises(Exception, match="OUTPUT_EXISTS|Existing package"):
        prepare_pandas_runtime_payload(tmp_path, w, dest)


@pytest.mark.parametrize("change", ["retained-policy", "runtime-test-import", "source-hash"])
def test_filter_cannot_allow_bad_retained_content_or_runtime_dependency(tmp_path, change):
    p, w = source(
        tmp_path,
        bad_runtime=change == "retained-policy",
        test_import=change == "runtime-test-import",
    )
    if change == "source-hash":
        p.write_bytes(p.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        prepare_pandas_runtime_payload(tmp_path, w, tmp_path / "projection")
    assert not (tmp_path / "projection").exists()


@pytest.mark.parametrize("member", ["manifest.json", "runtime.zip", "original-RECORD.csv"])
def test_projection_tamper_is_rejected(tmp_path, member):
    _, w = source(tmp_path)
    dest = tmp_path / "projection"
    prepare_pandas_runtime_payload(tmp_path, w, dest)
    digest = hashlib.sha256((dest / "manifest.json").read_bytes()).hexdigest()
    p = dest / member
    p.chmod(0o600)  # disposable fixture only
    p.write_bytes(p.read_bytes() + b"tamper")
    with pytest.raises(ValueError):
        verify_pandas_runtime_payload(dest, digest)
