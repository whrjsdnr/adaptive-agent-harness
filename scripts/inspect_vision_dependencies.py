"""Offline local candidate analysis; never downloads, installs, imports Agent or invokes Docker."""

import base64
import csv
import hashlib
import io
import json
import os
import subprocess
from email.parser import BytesParser
from pathlib import Path

from packaging.utils import parse_wheel_filename

from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.porting.wheel_review import review_wheels


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect_installed_cv2(site):
    info = site / "opencv_contrib_python-4.10.0.84.dist-info"
    meta = BytesParser().parsebytes((info / "METADATA").read_bytes())
    if meta["Name"] != "opencv-contrib-python" or meta["Version"] != "4.10.0.84":
        raise ValueError("INSTALLED_CV2_VERSION_MISMATCH")
    checked = []
    skipped = []
    for relative, checksum, size in csv.reader(io.StringIO((info / "RECORD").read_text())):
        if not checksum:
            if not relative.endswith((".pyc", ".dist-info/RECORD")):
                raise ValueError("INSTALLED_CV2_UNHASHED_FILE")
            skipped.append({"path": relative, "reason": "UNHASHED_SELF_OR_BYTECODE_NOT_REUSABLE"})
            continue
        if relative.startswith("../"):
            skipped.append({"path": relative, "reason": "EXTERNAL_SCRIPT_NOT_REUSABLE"})
            continue
        algorithm, expected = checksum.split("=", 1)
        if algorithm not in {"sha256", "sha384", "sha512"}:
            raise ValueError("INSTALLED_RECORD_ALGORITHM")
        with regular_file(site, relative) as stream:
            before = os.fstat(stream.fileno())
            h = hashlib.new(algorithm)
            count = 0
            while chunk := stream.read(1024**2):
                h.update(chunk)
                count += len(chunk)
            after = os.fstat(stream.fileno())
            path_stat = (site / relative).lstat()
            for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns"):
                if getattr(before, field) != getattr(after, field) or getattr(
                    after, field
                ) != getattr(path_stat, field):
                    raise ValueError("INSTALLED_CV2_FILE_REPLACED")
            if base64.urlsafe_b64encode(h.digest()).decode().rstrip(
                "="
            ) != expected or count != int(size):
                raise ValueError("INSTALLED_CV2_RECORD_CHANGED:" + relative)
        checked.append({"path": relative, "record_hash": checksum, "bytes": count})
    native = site / "cv2/cv2.abi3.so"
    elf = subprocess.run(
        ["/usr/bin/readelf", "-h", "-d", "-V", str(native)],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    if "ELF64" not in elf.stdout or "X86-64" not in elf.stdout:
        raise ValueError("INSTALLED_CV2_ELF_ARCHITECTURE")
    return {
        "version": meta["Version"],
        "record_SHA256": hash_file(info / "RECORD"),
        "metadata_SHA256": hash_file(info / "METADATA"),
        "WHEEL": (info / "WHEEL").read_text(),
        "license": meta["License"],
        "license_files": [p["path"] for p in checked if "LICENSE" in p["path"]],
        "record_checked": checked,
        "skipped": skipped,
        "native_SHA256": hash_file(native),
        "readelf": elf.stdout,
        "requires_dist": meta.get_all("Requires-Dist", []),
        "candidate": "CP37_ABI3_LOCAL_INSTALLED_FILES_ONLY; no whole venv mount",
        "publisher_authenticity": "UNKNOWN; local RECORD is consistency evidence only",
        "cpython312_load": "NOT_TESTED",
        "payload_copied": False,
    }


def inspect(project, output):
    artifacts = project / "artifacts"
    names = {
        "pydantic",
        "pydantic-core",
        "annotated-types",
        "typing-extensions",
        "typing-inspection",
        "packaging",
    }
    selected = {}
    for p in artifacts.rglob("*.whl"):
        name, version, _, _ = parse_wheel_filename(p.name)
        if name not in names:
            continue
        # Exact recorded candidates, not a latest-version resolver.
        fixed = {
            "pydantic": "2.13.5",
            "pydantic-core": "2.46.5",
            "annotated-types": "0.8.0",
            "typing-extensions": "4.16.0",
            "typing-inspection": "0.4.4",
            "packaging": "26.3",
        }
        if str(version) == fixed[name] and name not in selected:
            selected[name] = {
                "path": str(p),
                "sha256": hash_file(p),
                "size_bytes": p.stat().st_size,
            }
    if set(selected) != names:
        raise ValueError("LOCAL_AAH_WHEEL_CANDIDATES_MISSING")
    wheels = review_wheels(list(selected.values()), python_version="3.12.3")
    site = Path(
        "/home/geonug/kdt-linux/team_project/team_project/.venv/lib/python3.10/site-packages"
    )
    cv2 = inspect_installed_cv2(site)
    probe = (
        artifacts
        / "phase16-i-bridge-dependency-closure-20261027/review-inventory-final/execution/probe.json"
    )
    old = json.loads(probe.read_bytes())
    # Host Import only. -B prevents writing bytecode into the existing environment.
    code = """import json,sys,importlib
r={'python':sys.version,'scope':'EXISTING_HOST_PY310_NOT_OCI','modules':{}}
for name in ['cv2','numpy','pandas','matplotlib','pydantic']:
 try:
  m=importlib.import_module(name);r['modules'][name]={'import':'PASS','version':getattr(m,'__version__',None),'origin':getattr(m,'__file__',None)}
 except Exception as e:r['modules'][name]={'import':'FAILED','type':type(e).__name__,'reason':str(e)}
print(json.dumps(r))"""
    host = subprocess.run(
        [str(site.parents[2] / "bin/python"), "-I", "-B", "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env={**os.environ, "MPLCONFIGDIR": str(output.parent / "host-import-cache")},
    )
    index = json.loads(
        (artifacts / "phase16-i-load-bypass-20261028/virtual-rootfs/rootfs-index.json").read_bytes()
    )
    entries = index["entries"]
    observed = {
        name: [
            p for p in entries if name in p and (p.endswith("/METADATA") or p.endswith("/PKG-INFO"))
        ]
        for name in ["numpy", "pandas", "matplotlib", "pydantic", "opencv"]
    }
    native_candidates = {
        name: [p for p in entries if ".so" in Path(p).name and name in Path(p).name][:8]
        for name in ["libGL", "libglib", "libstdc++", "libc."]
    }
    result = {
        "scope": "OFFLINE_LOCAL_CANDIDATES_ONLY",
        "OCI_prior_python": old["python"],
        "OCI_prior_sys_path_evidence": "Phase16-I ABI import-preflight and RootFS index",
        "OCI_actual_cv2_or_pydantic_import_this_task": False,
        "static_distribution_paths": observed,
        "native_path_candidates": native_candidates,
        "AAH_wheel_candidates": wheels,
        "installed_cv2_candidate": cv2,
        "host_imports": json.loads(host.stdout),
        "policy": "No wheels installed; no native files copied; no OCI or Agent execution",
        "blocked": [
            "Local cv2 source authenticity not proven by RECORD; exact payload approval/provenance needed",
            "cv2 ABI3 and its bundled/native DT_NEEDED must load against OCI CPython3.12/numpy1.26.4",
            "AAH Wheel installer policy and startup/content checks remain mandatory",
            "Actual OCI numpy/pandas/matplotlib versions and decoder must be probed",
        ],
        "runtime_ready": False,
        "installation_authority": False,
    }
    with output.open("x") as f:
        json.dump(result, f, indent=2)
    return result


if __name__ == "__main__":
    result = inspect(
        Path(__file__).absolute().parents[1],
        Path("artifacts/phase16-j-vision-packaging-20261028/dependency-analysis.json"),
    )
    print(
        json.dumps(
            {
                "runtime_ready": False,
                "cv2_RECORD_files": len(result["installed_cv2_candidate"]["record_checked"]),
                "host_imports": result["host_imports"],
            }
        )
    )


def opencv_target_abi_analysis(site: Path, entries: dict, record: dict) -> dict:
    """Read source ELF headers only; system provider paths are candidates, not dlopen proof."""
    import re

    from packaging.tags import cpython_tags, parse_tag

    bundle = {}
    inspected = []
    for item in record["record_checked"]:
        if ".so" not in Path(item["path"]).name:
            continue
        path = site / item["path"]
        with regular_file(site, item["path"]) as stream:
            before = os.fstat(stream.fileno())
            algorithm, expected = item["record_hash"].split("=", 1)
            digest = hashlib.file_digest(stream, algorithm).digest()
            if (
                base64.urlsafe_b64encode(digest).decode().rstrip("=") != expected
                or before.st_size != item["bytes"]
            ):
                raise ValueError("CV2_NATIVE_RECORD_CHANGED")
            stream.seek(0)
            sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
            r = subprocess.run(
                ["/usr/bin/readelf", "-h", "-d", "-V", f"/proc/self/fd/{stream.fileno()}"],
                pass_fds=(stream.fileno(),),
                capture_output=True,
                text=True,
                check=True,
                timeout=15,
            )
            after = os.fstat(stream.fileno())
            current = path.lstat()
            for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns"):
                if getattr(before, field) != getattr(after, field) or getattr(
                    after, field
                ) != getattr(current, field):
                    raise ValueError("CV2_NATIVE_REPLACED")
        if "ELF64" not in r.stdout or "X86-64" not in r.stdout:
            raise ValueError("CV2_NATIVE_ARCHITECTURE_MISMATCH")
        sonames = re.findall(r"\(SONAME\).*?\[(.*?)\]", r.stdout)
        names = [path.name, *sonames]
        for name in names:
            bundle.setdefault(name, []).append(item["path"])
        inspected.append(
            {
                "path": item["path"],
                "SHA256": sha256,
                "ELF": "ELF64_X86_64",
                "SONAME": sonames,
                "DT_NEEDED": re.findall(r"\(NEEDED\).*?\[(.*?)\]", r.stdout),
                "RPATH_RUNPATH": re.findall(r"\((?:RPATH|RUNPATH)\).*?\[(.*?)\]", r.stdout),
                "symbol_version_names": sorted(
                    set(re.findall(r"Name: (GLIBC(?:XX)?_[0-9.]+)", r.stdout))
                ),
            }
        )
    system = {}
    for path in entries:
        if path.startswith(("usr/lib/x86_64-linux-gnu/", "lib/x86_64-linux-gnu/", "lib64/")):
            system.setdefault(Path(path).name, []).append(path)
    unknown = []
    for item in inspected:
        item["providers"] = {}
        for name in item["DT_NEEDED"]:
            if name in bundle:
                item["providers"][name] = {"kind": "RECORD_VERIFIED_BUNDLE", "paths": bundle[name]}
            elif name in system:
                item["providers"][name] = {
                    "kind": "VERIFIED_ROOTFS_PATH_CANDIDATE",
                    "paths": system[name],
                }
            else:
                unknown.append({"consumer": item["path"], "needed": name})
    target = set(cpython_tags((3, 12), platforms=["manylinux_2_17_x86_64", "manylinux2014_x86_64"]))
    declared = set()
    for line in record["WHEEL"].splitlines():
        if line.startswith("Tag: "):
            declared |= parse_tag(line.removeprefix("Tag: "))
    return {
        "scope": "STATIC_ELF_PATH_CANDIDATES_NOT_OCI_ABI",
        "wheel_tags_intersect_cp312": bool(target & declared),
        "native_files": inspected,
        "unresolved_NEEDED_paths": unknown,
        "system_symbols_relocations_and_dlopen": "NOT_TESTED",
        "NumPy_ABI": "Host np1.26.4+cv2 PASS; OCI python3-numpy1.26.4 declared in prior dpkg but actual cv2 interaction NOT_TESTED",
        "must_preserve": "cv2 plus original opencv_contrib_python.libs layout and all license files; never mount whole host site-packages",
        "OPENCV_OCI_ABI_VERIFIED": False,
        "installation_authority": False,
    }
