"""Offline selected-image binding scan. No network, Docker or payload execution."""

import json
import time
from pathlib import Path

from scripts.vision_wheel_acquisition import save, sha

from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.porting.vision_bindings import capture_image_members
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.oci_io import OCIIOControl

ROOT = Path("artifacts/phase16-k-final-dependency-binding-20261028")
INDEX = Path("artifacts/phase16-i-load-bypass-20261028/virtual-rootfs/rootfs-index.json")
SUMMARY = INDEX.parent / "summary.json"
PROOF = Path(
    "artifacts/phase16-i-docker-load-recovery-20261028/archive-verification/archive-graph-proof.json"
)
NAMES = (
    "contourpy",
    "cycler",
    "fonttools",
    "kiwisolver",
    "pillow",
    "numpy",
    "pyparsing",
    "python_dateutil",
    "six",
)


def scan():
    assert not ROOT.exists()
    ROOT.mkdir(mode=0o700)
    summary = json.loads(SUMMARY.read_bytes())
    assert sha(INDEX) == summary["index_sha256"] and sha(PROOF) == summary["source_proof_sha256"]
    index = json.loads(INDEX.read_bytes())
    proof = json.loads(PROOF.read_bytes())
    assert proof["sha256"] == summary["archive_sha256"]
    entries = index["entries"]
    infos = sorted(
        {
            p.rsplit("/", 1)[0]
            for p in entries
            if p.endswith(("/METADATA", "/PKG-INFO"))
            and any(p.rsplit("/", 2)[-2].lower().startswith(n + "-") for n in NAMES)
        }
    )
    wanted = {
        p
        for prefix in infos
        for p in entries
        if p.startswith(prefix + "/")
        and p.endswith(("/METADATA", "/PKG-INFO", "/WHEEL", "/RECORD"))
    }
    dpkg = {
        p
        for p in entries
        if p.startswith("var/lib/dpkg/info/")
        and any(
            p.split("/")[-1].startswith(n)
            for n in ("python3-numpy.", "python3-pyparsing.", "python3-dateutil.", "python3-six.")
        )
        and p.endswith((".md5sums", ".list"))
    }
    wanted |= dpkg
    prefixes = (
        [p + "/" for p in infos]
        + [
            "usr/local/lib/python3.12/dist-packages/" + p
            for p in ("contourpy/", "cycler/", "fontTools/", "kiwisolver/", "PIL/", "pillow.libs/")
        ]
        + [
            "usr/lib/python3/dist-packages/" + p
            for p in ("numpy/", "numpy.libs/", "pyparsing/", "dateutil/", "six.py")
        ]
    )
    sampler = LinuxBuildHostSampler((ROOT.absolute(),), observe_oom=True)
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    baseline = sampler.sample()
    last = 0
    printed = 0

    def observe():
        nonlocal last, printed
        now = time.monotonic()
        if now - last < 0.5:
            return
        current = sampler.sample()
        last = now
        reason = guard.evaluate(current, baseline, now)
        if reason:
            raise RuntimeError(reason)
        if now - printed > 20:
            print(
                json.dumps(
                    {"stage": "READ_ONLY_RUNTIME_BINDING", "PSI_full": current.memory_full_avg10}
                ),
                flush=True,
            )
            printed = now

    io = OCIIOControl(
        deadline=time.monotonic() + 900, observe=observe, bytes_per_second=8 * 1024**2
    )
    try:
        captured, checked, findings = capture_image_members(proof, entries, wanted, prefixes, io)
        out = ROOT / "image-evidence"
        out.mkdir(mode=0o700)
        manifest = {}
        for name, body in captured.items():
            target = out / (name.replace("/", "__") + ".evidence")
            with target.open("xb") as stream:
                stream.write(body)
            target.chmod(0o444)
            manifest[name] = {"path": str(target), "sha256": sha(target), "bytes": len(body)}
        save(
            ROOT,
            "selected-image-bindings.json",
            {
                "captured": manifest,
                "checked": checked,
                "content_findings": findings,
                "index_sha256": sha(INDEX),
                "proof_sha256": sha(PROOF),
                "archive_sha256": proof["sha256"],
                "scope": "SELECTED_BYTES_VERIFIED_AGAINST_PRIOR_ROOTFS_NOT_FULL_ARCHIVE_REVERIFICATION",
                "no_native_extraction": True,
                "image_prefixes": infos,
            },
        )
        print(
            json.dumps(
                {
                    "captured": len(captured),
                    "checked": len(checked),
                    "content_findings": len(findings),
                }
            ),
            flush=True,
        )
    finally:
        save(ROOT, "image-read-IO.json", io.report())


def finalize() -> dict:
    """Resume from captured bytes and existing bindings; never scan the archive again."""
    from packaging.tags import compatible_tags, cpython_tags
    from packaging.utils import canonicalize_name
    from scripts.vision_wheel_acquisition import EVIDENCE

    from adaptive_agent_harness.contracts.environment import (
        CompatibilityTarget,
        DistributionMetadata,
    )
    from adaptive_agent_harness.contracts.user_incubation import AgentRegistration
    from adaptive_agent_harness.orchestration.user_incubation import verify_agent
    from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver
    from adaptive_agent_harness.porting.vision_bindings import (
        binding_abi,
        bound_metadata,
        installed_status,
    )
    from adaptive_agent_harness.porting.vision_packaging import verify_pandas_runtime_payload

    summary = json.loads(SUMMARY.read_bytes())
    if sha(INDEX) != summary["index_sha256"] or sha(PROOF) != summary["source_proof_sha256"]:
        raise ValueError("FINAL_BINDING_ROOTFS_PROVENANCE_CHANGED")
    scan_report = json.loads((ROOT / "selected-image-bindings.json").read_bytes())
    for item in scan_report["captured"].values():
        if sha(Path(item["path"])) != item["sha256"]:
            raise ValueError("FINAL_BINDING_CAPTURE_CHANGED")
    index = json.loads(INDEX.read_bytes())
    installed = installed_status(index["captured"]["var/lib/dpkg/status"])
    if not installed["libc6"]["Version"].startswith("2.39-"):
        raise ValueError("FINAL_BINDING_GLIBC_TARGET_CHANGED")
    paths = sorted(ROOT.glob("*.image.binding.json")) + [
        ROOT / p
        for p in (
            "python3-numpy.dpkg.binding.json",
            "python3-pyparsing.dpkg.binding.json",
            "python3-dateutil.dpkg.binding.json",
            "opencv_contrib_python-4.10.0.84.dist-info.identity-native.binding.json",
            "packaging-26.3.wheel.binding.json",
            "pytz-2026.3.post1.dist-info.identity-native.binding.json",
            "tzdata-2026.4.dist-info.identity-native.binding.json",
        )
    ]
    wanted = {
        "contourpy",
        "cycler",
        "fonttools",
        "kiwisolver",
        "pillow",
        "numpy",
        "pyparsing",
        "python-dateutil",
        "opencv-contrib-python",
        "packaging",
        "pytz",
        "tzdata",
    }
    bindings = {}
    metadata = []
    packages = []
    for path in paths:
        binding = json.loads(path.read_bytes())
        name = canonicalize_name(binding["name"])
        if name in bindings:
            raise ValueError("FINAL_BINDING_DUPLICATE")
        # Detect source changes through the full identities captured after RECORD hashing.
        if binding.get("source_root"):
            for relative, item in binding["files"].items():
                visible = (Path(binding["source_root"]) / relative).lstat()
                if (
                    visible.st_dev,
                    visible.st_ino,
                    visible.st_mtime_ns,
                    visible.st_ctime_ns,
                    visible.st_size,
                ) != (
                    item["source_device"],
                    item["source_inode"],
                    item["source_mtime_ns"],
                    item["source_ctime_ns"],
                    item["bytes"],
                ):
                    raise ValueError("FINAL_LOCAL_SOURCE_IDENTITY_CHANGED")
        if binding.get("path") and sha(Path(binding["path"])) != binding["artifact"]["sha256"]:
            raise ValueError("FINAL_WHEEL_CHANGED")
        abi = binding_abi(binding)
        if binding.get("content_findings"):
            raise ValueError("FINAL_BINDING_CONTENT_BLOCKED")
        bindings[name] = binding
        metadata.append(bound_metadata(binding, str(path)))
        image = binding["kind"].startswith("OCI_")
        packages.append(
            {
                "name": name,
                "version": binding["version"],
                "architecture": "x86_64" if abi["native"] else "pure_python",
                "requires_python": binding.get("requires_python"),
                "binding_path": str(path),
                "artifact_sha256": sha(path),
                "artifact_digest_kind": "FILE_INVENTORY_MANIFEST_SHA256_NOT_A_WHEEL_DIGEST",
                "metadata_sha256": binding["metadata_sha256"],
                "RECORD_sha256": binding.get("RECORD_sha256"),
                "source_kind": binding["kind"],
                "supplier": "PINNED_EXISTING_OCI_SNAPSHOT" if image else "EXISTING_LOCAL_ARTIFACT",
                "source_authentication": binding.get(
                    "publisher_authentication", "PRIOR_PINNED_EVIDENCE"
                ),
                "file_count": len(binding["files"]),
                "content_policy": "PASS_EXISTING_SCANNER",
                "binding_status": "STATIC_BOUND",
                "ABI": abi,
                "runtime_status": "PREVIOUS_SAME_IMAGE_IMPORT_EVIDENCE_ONLY"
                if name in {"numpy", "opencv-contrib-python"}
                else "UNKNOWN",
                "combined_new_environment_runtime": "UNKNOWN",
                "reuse_status": "EXISTING_IMAGE_READ_ONLY_PLAN"
                if image
                else "REUSE_APPROVAL_REQUIRED",
                "new_installation_required": False if image else None,
            }
        )
    if set(bindings) != wanted:
        raise ValueError("FINAL_BINDING_EXACT_12_REQUIRED")
    prior_pandas = Path(
        "artifacts/phase16-k-wheel-acquisition-20261028/review-final/execution/wheel-0.json"
    )
    prior_mat = Path(
        "artifacts/phase16-k-pandas-content-recovery-20261028/review-matplotlib-final/execution/wheel-0.json"
    )
    projection = Path("artifacts/phase16-k-pandas-content-recovery-20261028/pandas-runtime-payload")
    projection_proof = verify_pandas_runtime_payload(projection, sha(projection / "manifest.json"))
    for path in (prior_pandas, prior_mat):
        report = json.loads(path.read_bytes())
        artifact = report["artifact"]
        source = path.parent / "quarantine" / artifact["filename"]
        if sha(source) != artifact["sha256"]:
            raise ValueError("FINAL_ROOT_WHEEL_CHANGED")
        metadata.append(
            DistributionMetadata(
                name=artifact["name"],
                version=artifact["version"],
                requires_python=report["requires_python"],
                requirements=tuple(report["requirements"]),
                sha256=artifact["metadata_sha256"],
                reference=str(path),
                origin="WHEEL",
            )
        )
        packages.append(
            {
                "name": artifact["name"],
                "version": artifact["version"],
                "architecture": "x86_64",
                "requires_python": report["requires_python"],
                "artifact_path": str(source),
                "artifact_sha256": artifact["sha256"],
                "metadata_sha256": artifact["metadata_sha256"],
                "RECORD": report["record"],
                "binding_status": "STATIC_BOUND",
                "content_policy": "PASS_DERIVED_PROJECTION_ONLY_ORIGINAL_BLOCKED"
                if artifact["name"] == "pandas"
                else "PASS",
                "runtime_status": "UNKNOWN",
                "reuse_status": "REUSE_APPROVAL_REQUIRED",
                "ABI": {
                    "declared_tags": [
                        "cp312-cp312-manylinux_2_17_x86_64",
                        "cp312-cp312-manylinux2014_x86_64",
                    ],
                    "native": report["native_files"],
                    "native_ABI_verified": False,
                },
                "projection": {
                    "path": str(projection),
                    "manifest_sha256": sha(projection / "manifest.json"),
                    "proof": projection_proof,
                }
                if artifact["name"] == "pandas"
                else None,
            }
        )
    agent_path = Path(
        "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
    )
    agent = AgentRegistration.model_validate_json(agent_path.read_bytes())
    verify_agent(agent)
    platforms = [f"manylinux_2_{v}_x86_64" for v in range(5, 40)] + [
        "manylinux2014_x86_64",
        "linux_x86_64",
    ]
    tags = tuple(
        sorted(
            map(
                str,
                set(cpython_tags((3, 12), platforms=platforms))
                | set(compatible_tags((3, 12), interpreter="cp312", platforms=platforms)),
            )
        )
    )
    context = CompatibilityTarget(python_version="3.12.3", compatible_tags=tags)
    result = EnvironmentDependencyResolver().reconcile(
        agent.analysis,
        locks=((EVIDENCE / "candidate-versions-r2.NOT-INSTALLABLE.toml").read_bytes(),),
        python_version=context.python_version,
        compatible_tags=tags,
        metadata=tuple(metadata),
        static_target=context,
    )
    if result.status != "SATISFIABLE" or result.reasons:
        raise ValueError("FINAL_STATIC_CLOSURE_UNRESOLVED:" + str(result.reasons))
    if {p["name"]: p["version"] for p in packages} != result.selected_versions:
        raise ValueError("FINAL_STATIC_VERSION_SET_MISMATCH")
    lock = {
        "protocol": "VISION_STATIC_ARTIFACT_LOCK_V1",
        "status": "STATIC_DEPENDENCY_LOCK_VERIFIED",
        "scope": "EXACT_ARTIFACTS_AND_STATIC_CONSTRAINTS_ONLY_NOT_INSTALLATION_OR_ABI_AUTHORITY",
        "target": context.model_dump(mode="json"),
        "glibc_evidence": installed["libc6"],
        "source_image_id": "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc",
        "archive_sha256": scan_report["archive_sha256"],
        "rootfs_index_sha256": sha(INDEX),
        "packages": sorted(packages, key=lambda p: p["name"]),
        "resolver": result.model_dump(mode="json"),
        "supplemental_Debian_six_binding": {
            "path": str(ROOT / "python3-six.dpkg.binding.json"),
            "sha256": sha(ROOT / "python3-six.dpkg.binding.json"),
            "reason": "Existing python3-dateutil OS dependency, not invented upstream Wheel Requires-Dist",
        },
        "new_downloads_required_for_selected_static_set": 0,
        "exact_new_installation_count": None,
        "runtime_verified": False,
        "execution_authorized": False,
    }
    save(ROOT, "vision-static-dependency-lock.json", lock)
    lock_sha = sha(ROOT / "vision-static-dependency-lock.json")
    contract = {
        "protocol": "VISION_STANDALONE_EXECUTION_PREPARATION_V1",
        "status": "BLOCKED_PENDING_EXACT_REUSE_MOUNT_REVIEW_AND_OCI_PROBE",
        "static_lock_path": str(ROOT / "vision-static-dependency-lock.json"),
        "static_lock_sha256": lock_sha,
        "agent_manifest_sha256": sha(agent_path),
        "agent_source_sha256": agent.analysis.source.content_sha256,
        "image_id": lock["source_image_id"],
        "python": "/usr/bin/python3 CPython3.12.3",
        "PYTHONSAFEPATH": "1",
        "entrypoint": "/opt/agent/src/main.py",
        "argv": [
            "--source",
            "/work/input/input.avi",
            "--zones",
            "/opt/agent/data/zones.json",
            "--no-display",
            "--duration",
            "0",
            "--mode",
            "baseline",
            "--output-dir",
            "/work/results",
        ],
        "harness_id": "6a690008-9e9a-58fc-8587-a39730280845",
        "input_AVI_sha256": "e9fa7ef1a4c79fc54e2ebdcbf060961898e40fefd0b9d63eadebb7689a4d6234",
        "AVI_contract": {
            "width": 384,
            "height": 288,
            "FPS": 30,
            "frames": 120,
            "maximum_bytes": 67108864,
        },
        "resources": {
            "CPU_cores": 2,
            "RAM_bytes": 3 * 1024**3,
            "PIDs": 128,
            "Network": "none",
            "concurrency": 1,
            "timeout_seconds": None,
        },
        "approval_required_local_packages": [
            p["name"] for p in packages if p["reuse_status"] == "REUSE_APPROVAL_REQUIRED"
        ],
        "pandas_projection": {
            "manifest_sha256": sha(projection / "manifest.json"),
            "retained_files": 396,
            "original_Wheel_content": "BLOCKED_UNCHANGED",
        },
        "native_inventory": [
            {"package": p["name"], "files": [v["path"] for v in p["ABI"].get("native", [])]}
            for p in packages
        ],
        "native_mount_contract": "UNRESOLVED: dedicated exact RO native paths needed; /work noexec stays; no whole host venv mount",
        "AAH_runtime_content": "Existing Pydantic11 exact-content decision requires rebinding to new environment; no blanket carryover",
        "remaining_gates": [
            "Same-image combined pandas/matplotlib/NumPy native Import and schema/AVI probe",
            "Resolve unknown ELF dynamic search-path parser results without relaxing Managed policy",
            "Recalculate tmpfs/materialization/storage budget;64MiB AVI cap unchanged",
            "Fix exact native staging paths/UID65532/readability/inodes/Mounts/Timeout before executable review",
            "New Session/grants/Ledger, CriticalAudit5seconds/Operational15/Finalizer30, receipts/restore/cleanup",
        ],
        "approval_subject_sha256": None,
        "execution_authorized": False,
    }
    save(ROOT, "standalone-execution-preparation.json", contract)
    return {
        "lock": str(ROOT / "vision-static-dependency-lock.json"),
        "sha256": lock_sha,
        "packages": len(packages),
        "bound_previous_gaps": len(bindings),
        "static_resolver": result.status,
        "active_edges": sum(e.active for e in result.edges),
        "all_edges": len(result.edges),
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("scan", "finalize"))
    if parser.parse_args().mode == "scan":
        scan()
    else:
        print(json.dumps(finalize(), indent=2))
