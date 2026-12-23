"""Handcrafted archives only; no build backend, product build or Docker execution."""

import base64
import csv
import hashlib
import io
import zipfile
from pathlib import Path

import pytest
from tests.unit.test_hatchling_secure_build import hatch as hatch_fixture
from tests.unit.test_hatchling_secure_build import product
from tests.unit.test_secure_build import approval

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.secure_build import SecureSourceBuildExecutor
from adaptive_agent_harness.porting.wheel_build import SourceWheelBuilder, python_constraint_equal


@pytest.fixture
def hatch(tmp_path):
    return hatch_fixture.__wrapped__(tmp_path)


def rewrite(path, change):
    with zipfile.ZipFile(path) as z:
        entries = {n: z.read(n) for n in z.namelist()}
    prefix = "demo-1.0.dist-info/"
    change(entries, prefix)
    records = [n for n in entries if n.endswith("/RECORD")]
    for n in records:
        stream = io.StringIO()
        writer = csv.writer(stream)
        for name, raw in entries.items():
            if name != n:
                writer.writerow(
                    [
                        name,
                        "sha256="
                        + base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
                        .decode()
                        .rstrip("="),
                        len(raw),
                    ]
                )
        writer.writerow([n, "", ""])
        entries[n] = stream.getvalue().encode()
    with zipfile.ZipFile(path, "w") as z:
        for n, v in entries.items():
            z.writestr(n, v)


def test_order_only_normalization_end_to_end(hatch):
    req = hatch.build.request
    root = Path(req.source.root)
    p = root / "pyproject.toml"
    p.write_text(p.read_text().replace(">=3.12", ">=3.12,<3.13"))
    files = {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in req.source.files}
    req = req.model_copy(
        update={
            "source": req.source.model_copy(
                update={"files": files, "inventory_sha256": content_hash(files)}
            )
        }
    )
    build = SourceWheelBuilder().plan(req)
    w = product(hatch, Path(req.output_root))
    path = Path(req.output_root) / w.filename
    rewrite(
        path,
        lambda e, p: e.update(
            {p + "METADATA": e[p + "METADATA"].replace(b">=3.12", b"<3.13,>=3.12")}
        ),
    )
    assert (
        SourceWheelBuilder().verify_artifact(build, path.parent, path.name).state
        == "VERIFIED_ARTIFACT"
    )


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (">=3.12,<3.13", "<3.13,>=3.12", True),
        (">=3.12", ">=3.13", False),
        (None, "", False),
        (None, None, True),
        (">=3.12,<4", ">=3.12,<3.13", False),
    ],
)
def test_constraint_comparison(a, b, expected):
    assert python_constraint_equal(a, b) == expected


@pytest.mark.parametrize(
    "case", ["name", "version", "dist_info", "tag", "entry", "record", "python"]
)
def test_real_mismatches_remain_rejected(hatch, case):
    root = Path(hatch.build.request.output_root)
    w = product(hatch, root)
    path = root / w.filename

    def change(e, p):
        if case == "name":
            e[p + "METADATA"] = e[p + "METADATA"].replace(b"Name: demo", b"Name: evil")
        elif case == "version":
            e[p + "METADATA"] = e[p + "METADATA"].replace(b"Version: 1.0\n", b"Version: 9.0\n")
        elif case == "dist_info":
            e["evil-1.0.dist-info/METADATA"] = e.pop(p + "METADATA")
        elif case == "tag":
            e[p + "WHEEL"] = e[p + "WHEEL"].replace(b"py3-none-any", b"cp311-none-any")
        elif case == "entry":
            del e[p + "entry_points.txt"]
        elif case == "python":
            e[p + "METADATA"] = e[p + "METADATA"].replace(b">=3.12", b">=3.13")

    rewrite(path, change)
    if case == "record":
        with zipfile.ZipFile(path) as z:
            entries = {n: z.read(n) for n in z.namelist()}
        with zipfile.ZipFile(path, "w") as z:
            for n, v in entries.items():
                z.writestr(n, b"" if n.endswith("/RECORD") else v)
    with pytest.raises(ValueError):
        SourceWheelBuilder().verify_artifact(hatch.build, root, w.filename)


def test_failure_summary_and_wheel_cleanup(hatch):
    root = Path(hatch.build.request.output_root)
    w = product(hatch, root)
    path = root / w.filename
    rewrite(
        path,
        lambda e, p: e.update({p + "METADATA": e[p + "METADATA"].replace(b">=3.12", b">=3.13")}),
    )
    raw = path.read_bytes()
    path.unlink()

    class Sandbox:
        def run(self, *args, **kwargs):
            return {
                "cleanup_verified": True,
                "probe_passed": True,
                "probe": {"separate_user_namespace": True},
                "container_exit_code": 0,
                "backend_exit_code": 0,
                "filename": w.filename,
                "wheel_base64": base64.b64encode(raw).decode(),
            }

    result = SecureSourceBuildExecutor(runtime=Sandbox()).execute(hatch, approval(hatch))
    assert result.result.state == "FAILED"
    assert result.failure_evidence.wheel_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.failure_evidence.field_matches["Requires-Python"] is False
    assert result.failure_evidence.size_bytes == len(raw)
    assert not list(root.glob("secure-*/verified"))
    assert not list(root.glob("secure-*/source"))
    assert result.result.original_integrity_verified
    assert ">=3.13" not in result.model_dump_json()


def test_distribution_name_case_normalization(hatch):
    root = Path(hatch.build.request.output_root)
    wheel = product(hatch, root)
    path = root / wheel.filename
    rewrite(
        path,
        lambda e, p: e.update(
            {p + "METADATA": e[p + "METADATA"].replace(b"Name: demo", b"Name: DEMO")}
        ),
    )
    assert (
        SourceWheelBuilder().verify_artifact(hatch.build, root, wheel.filename).state
        == "VERIFIED_ARTIFACT"
    )
