"""R8: materialize missing inert pure payloads from pinned local bytes only."""

import argparse
import hashlib
import json
import re
import subprocess
import time
from email.parser import BytesParser
from pathlib import Path

from scripts.prepare_arm64_runtime import (
    BINDINGS,
    SOURCE,
    SOURCE_INDEX_SHA,
    load_json,
    pure_wheel,
    verify_snapshot,
)
from scripts.vision_dependency_metadata import save, sha

from adaptive_agent_harness.contracts.arm64 import Arm64LockPreparation
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestBuildKitWatchdogPolicy
from adaptive_agent_harness.contracts.wheel_policy import CredentialContentReview
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.arm64_closure import dependency_lock_preparation
from adaptive_agent_harness.porting.arm64_readiness import emulation_preparation_observation
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.vision_bindings import capture_image_members
from adaptive_agent_harness.porting.vision_packaging import (
    prepare_pure_runtime_payload,
    verify_pure_runtime_payload,
)
from adaptive_agent_harness.porting.wheel_policy import credential_matches, credential_scanner_hash
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.oci_io import OCIIOControl

R7 = Path("artifacts/phase17-r7-arm64-runtime-20261029/prepared-r2")
LOCK_SHA = "82d83dcbb7251c66dbdc4d49319930ef9d1c1bfb1d57c4a3601de56863b9d613"
INDEX = Path("artifacts/phase16-i-load-bypass-20261028/virtual-rootfs/rootfs-index.json")
PROOF = Path(
    "artifacts/phase16-i-docker-load-recovery-20261028/archive-verification/archive-graph-proof.json"
)


def packaging_cached_provenance(
    row: dict,
    root: Path = Path("artifacts/phase8f-r1-release-20261019"),
    *,
    expected_review_sha: str = "339d22c1365c871cf6dff70028ace4d8ed3805aa811ce6e75980c3769e3fdd8f",
) -> dict:
    """Recover the historical exact-byte acquisition chain, never its old authority."""
    completion_path = root / "backend-acquisition-audit-once/completion-report.json"
    completion = load_json(completion_path)
    review_path = root / "A-backend-download-review.final.json"
    if completion["approval_sha256"] != expected_review_sha:
        raise ValueError("PACKAGING_HISTORICAL_REVIEW_CHANGED")
    review = load_json(review_path, expected_review_sha)
    receipt_path = root / "backend-acquisition-once/receipt.json"
    receipt = load_json(receipt_path)
    if completion["verdict"] != "VERIFIED" or completion["exit_code"] != 0:
        raise ValueError("PACKAGING_HISTORICAL_ACQUISITION_INCOMPLETE")
    selected = [v for v in review["files"] if v["filename"] == row["filename"]]
    if len(selected) != 1:
        raise ValueError("PACKAGING_HISTORICAL_IDENTITY")
    entry = selected[0]
    metadata_path = Path(entry["metadata_file"])
    # Tests/portable inventories may retain the original basename under root.
    if metadata_path.name != "packaging-26.3.pypi.json":
        raise ValueError("PACKAGING_HISTORICAL_METADATA_PATH")
    metadata_path = root / metadata_path.name
    document = load_json(metadata_path, entry["metadata_sha256"])
    candidates = [v for v in document["urls"] if v["filename"] == row["filename"]]
    if (
        len(candidates) != 1
        or document["info"]["name"] != row["name"]
        or document["info"]["version"] != row["version"]
    ):
        raise ValueError("PACKAGING_HISTORICAL_METADATA_IDENTITY")
    candidate = candidates[0]
    results = [v for v in receipt["results"] if v["filename"] == row["filename"]]
    audited = [v for v in completion["wheel_results"] if v["filename"] == row["filename"]]
    if (
        len(results) != 1
        or len(audited) != 1
        or any(
            v["sha256"] != row["sha256"] or v["bytes"] != row["size_bytes"]
            for v in (entry, results[0], audited[0])
        )
        or candidate["digests"]["sha256"] != row["sha256"]
        or candidate["size"] != row["size_bytes"]
        or candidate["url"] != entry["url"]
        or not entry["url"].startswith("https://files.pythonhosted.org/packages/")
    ):
        raise ValueError("PACKAGING_HISTORICAL_ARTIFACT_MISMATCH")
    return {
        "verified": True,
        "scope": "HISTORICAL_ARTIFACT_SUPPLIER_ONLY_NO_RUNTIME_OR_NETWORK_AUTHORITY",
        "url": entry["url"],
        "files": {
            str(p): sha(p) for p in (completion_path, review_path, receipt_path, metadata_path)
        },
    }


def cached_qemu_metadata(root: Path = Path("/var/lib/apt/lists")) -> list[dict]:
    """Read the cached Ubuntu amd64 host-emulator indexes; no apt or network call."""
    result = []
    for host, suite in (
        ("archive.ubuntu.com", "noble"),
        ("archive.ubuntu.com", "noble-updates"),
        ("security.ubuntu.com", "noble-security"),
    ):
        stem = f"{host}_ubuntu_dists_{suite}_"
        index, release = (
            root / (stem + "universe_binary-amd64_Packages"),
            root / (stem + "InRelease"),
        )
        if not index.is_file() or not release.is_file():
            continue
        signature = subprocess.run(
            [
                "/usr/bin/gpgv",
                "--output",
                "-",
                "--keyring",
                "/usr/share/keyrings/ubuntu-archive-keyring.gpg",
                str(release),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        with index.open("rb") as stream:
            index_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        # Only the verified cleartext may supply the Packages hash. Do not
        # match an unsigned preamble/trailer in the original armored file.
        release_raw = signature.stdout.encode()
        match = re.search(
            rb"^ ([a-f0-9]{64}) +([0-9]+) universe/binary-amd64/Packages$", release_raw, re.M
        )
        index_bound = bool(
            match and match[1].decode() == index_sha and int(match[2]) == index.stat().st_size
        )
        with index.open("rb") as stream:
            paragraph = bytearray()
            for line in stream:
                paragraph.extend(line)
                if len(paragraph) > 1024**2:
                    raise ValueError("ARM64_APT_PARAGRAPH_LIMIT")
                if line.strip():
                    continue
                if paragraph.startswith(b"Package: qemu-user-static\n"):
                    row = BytesParser().parsebytes(bytes(paragraph))
                    filename = row["Filename"]
                    if (
                        not filename.startswith("pool/")
                        or ".." in Path(filename).parts
                        or not re.fullmatch(r"[a-zA-Z0-9_+./~:-]+", filename)
                        or not re.fullmatch(r"[a-f0-9]{64}", row["SHA256"])
                        or row["Architecture"] != "amd64"
                        or not 0 < int(row["Size"]) <= 256 * 1024**2
                    ):
                        raise ValueError("ARM64_APT_CANDIDATE_PATH_OR_SHA")
                    result.append(
                        {
                            "package": row["Package"],
                            "version": row["Version"],
                            "host_architecture": row["Architecture"],
                            "purpose": "X86_HOST_EMULATOR_FOR_ARM64_NOT_AN_ARM_TARGET_LIBRARY",
                            "url": f"https://{host}/ubuntu/{filename}",
                            "sha256": row["SHA256"],
                            "size_bytes": int(row["Size"]),
                            "depends": row.get("Depends"),
                            "index_path": str(index),
                            "index_sha256": index_sha,
                            "release_path": str(release),
                            "release_sha256": sha(release),
                            "verified_release_payload_sha256": hashlib.sha256(
                                release_raw
                            ).hexdigest()
                            if signature.returncode == 0
                            else None,
                            "signature_exit_code": signature.returncode,
                            "signature_stderr": signature.stderr[:4096],
                            "signed_index_matches": index_bound,
                            "official_cached_metadata_verified": signature.returncode == 0
                            and index_bound,
                            "freshness": "CACHED_ONLY_NO_LATEST_CLAIM",
                            "artifact_downloaded": False,
                            "binary_sha256": None,
                            "installation_or_execution_approved": False,
                        }
                    )
                paragraph.clear()
    return result


def prepare_closure(root: Path) -> dict:
    root = root.absolute()
    no_symlink_ancestors(root)
    if root.exists() or not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_NEW_CLOSURE_OUTPUT_REQUIRED")
    prior = load_json(R7 / "final-report.json")
    for name, digest in prior["evidence_sha256"].items():
        if sha(R7 / name) != digest:
            raise ValueError("ARM64_R7_EVIDENCE_CHANGED")
    lock = load_json(R7 / "arm64-dependency-lock.pending.json", LOCK_SHA)
    snapshot = verify_snapshot(SOURCE, SOURCE_INDEX_SHA)
    image = load_json(BINDINGS / "selected-image-bindings.json")
    entries = load_json(INDEX, image["index_sha256"])["entries"]
    proof = load_json(PROOF, image["proof_sha256"])
    source_bindings, wanted = {}, set()
    for row in lock["packages"]:
        if row["digest_kind"] == "FILE_INVENTORY_MANIFEST_SHA256":
            binding = load_json(R7 / (row["name"] + "-source-binding.json"))
            source_bindings[row["name"]] = (row, binding)
            if binding["kind"] != "LOCAL_RECORD_SUBSET":
                wanted.update(binding["files"])
                pkg = binding.get("dpkg_package", {}).get("Package")
                if pkg:
                    wanted.add("usr/share/doc/" + pkg + "/copyright")
    if len(source_bindings) != 6 or any(
        entries.get(n, {}).get("kind") != "regular" for n in wanted
    ):
        raise ValueError("ARM64_PURE_SOURCE_OR_LICENSE_MISSING")
    root.mkdir(parents=True, mode=0o700)
    sampler = LinuxBuildHostSampler((root,), observe_oom=True)
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    baseline = sampler.sample()
    last = 0.0

    def observe():
        nonlocal last
        now = time.monotonic()
        if now - last < 0.5:
            return
        last = now
        reason = guard.evaluate(sampler.sample(), baseline, now)
        if reason:
            raise RuntimeError(reason)

    io = OCIIOControl(
        deadline=time.monotonic() + 900, observe=observe, bytes_per_second=8 * 1024**2
    )
    try:
        captured, checked, findings = capture_image_members(proof, entries, wanted, [], io)
    finally:
        save(root, "pure-source-read-IO.json", io.report())
    if findings:
        raise ValueError("ARM64_CAPTURE_CONTENT_BLOCKED")
    payload_root = root / "pure-payloads"
    payload_root.mkdir(mode=0o700)
    new_pure, actual_bindings, payloads = [], [], {}
    for row in lock["packages"]:
        if row["name"] not in source_bindings:
            if row["architecture"] == "pure_python":
                new_pure.append(row)
            continue
        row, binding = source_bindings[row["name"]]
        members, extra = {}, {}
        local = binding["kind"] == "LOCAL_RECORD_SUBSET"
        for name, expected in binding["files"].items():
            if local:
                body, _ = read_regular(
                    Path(row["source"]), name, 16 * 1024**2, reject_hardlinks=True
                )
            else:
                body = captured[name]
            if hashlib.sha256(body).hexdigest() != expected["sha256"]:
                raise ValueError("ARM64_CURRENT_PURE_BYTES_CHANGED")
            members[name] = body
        if local:
            prefix = ""
        else:
            prefix = (
                "usr/local/lib/python3.12/dist-packages/"
                if row["name"] == "cycler"
                else "usr/lib/python3/dist-packages/"
            )
        pkg = binding.get("dpkg_package", {}).get("Package")
        if pkg:
            extra["__aah_provenance__/copyright"] = captured["usr/share/doc/" + pkg + "/copyright"]
        if binding.get("RECORD_sha256"):
            metadata_path = next(n for n in members if n.endswith(".dist-info/METADATA"))
            record_path = metadata_path.removesuffix("METADATA") + "RECORD"
            if local:
                body, _ = read_regular(
                    Path(row["source"]), record_path, 4 * 1024**2, reject_hardlinks=True
                )
            else:
                record_source = image["captured"][record_path]
                record_file = Path(record_source["path"])
                body, _ = read_regular(
                    record_file.absolute().parent,
                    record_file.name,
                    4 * 1024**2,
                    reject_hardlinks=True,
                )
            if hashlib.sha256(body).hexdigest() != binding["RECORD_sha256"]:
                raise ValueError("ARM64_PURE_ORIGINAL_RECORD_CHANGED")
            extra["__aah_provenance__/original-RECORD.csv"] = body
        target = prepare_pure_runtime_payload(
            payload_root, binding, members, strip_prefix=prefix, extra_members=extra
        )
        verified = verify_pure_runtime_payload(target)
        payloads[row["name"]] = {
            **verified,
            "path": str(target),
            "content_policy": "PASS_STATIC_NO_EXCEPTION",
            "original_binding_sha256": sha(target / "source-binding.json"),
        }
        new_pure.append(
            {
                **row,
                "source": str(target / "runtime.zip"),
                "digest_kind": "PURE_RUNTIME_ZIP_SHA256",
                "artifact_sha256": verified["payload_sha256"],
                "static_scope": "PURE_PAYLOAD_CURRENT_BYTES_VERIFIED_RUNTIME_REUSE_REQUIRED",
                "source_provenance": {
                    **row["source_provenance"],
                    "payload_manifest_sha256": verified["manifest_sha256"],
                    "payload": payloads[row["name"]],
                },
            }
        )
        actual_bindings.append(binding)
    pandas = next(r for r in snapshot["reports"] if r["artifact"]["name"] == "pandas")
    projection_manifest = load_json(
        Path(pandas["projection_scope"]["source_files"][0]["path"]),
        pandas["projection_scope"]["manifest_sha256"],
    )
    actual_bindings.append(
        {
            "name": "pandas",
            "version": "2.2.2",
            "requires_python": pandas["requires_python"],
            "requirements": pandas["requirements"],
            "metadata_sha256": pandas["artifact"]["metadata_sha256"],
            "files": projection_manifest["files"],
            "content_findings": [],
        }
    )
    pure_reports = tuple(
        load_json(R7 / (n + "-wheel-static.json"))
        for n in (
            "pydantic",
            "annotated-types",
            "typing-extensions",
            "typing-inspection",
            "packaging",
        )
    )
    resolved = PortingManager().review_arm64_artifact_closure(
        tuple(snapshot["reports"]) + pure_reports, bindings=tuple(actual_bindings)
    )
    observation = emulation_preparation_observation()
    observation["cached_OCI_proof"] = lock["runtime_observation"]["cached_OCI_proof"]
    pending = dependency_lock_preparation(
        tuple(snapshot["reports"]), tuple(new_pure), resolved["target_reconciliation"], observation
    ).model_dump(mode="json")
    save(root, "payload-verification.json", payloads)
    save(root, "resolver-result.json", resolved["target_reconciliation"])
    save(root, "arm64-dependency-lock.pending.json", pending)
    save(root, "runtime-observation.json", observation)
    save(
        root,
        "qemu-cached-package-candidates.json",
        {"candidates": cached_qemu_metadata(), "actual_requests": 0},
    )
    save(
        root,
        "source-preservation.json",
        {
            "R7_lock_sha256": LOCK_SHA,
            "R6C_index_sha256": SOURCE_INDEX_SHA,
            "OCI_archive_sha256": proof["sha256"],
            "read_scope": "SELECTED_PURE_BYTES_ONLY_PRIOR_GRAPH_AND_FINAL_LAYER_IDENTITY",
            "checked": checked,
            "native_extraction": False,
            "actual_network_Docker_QEMU_Agent_runs": 0,
        },
    )
    return {
        "packages": len(pending["packages"]),
        "new_pure_payloads": len(payloads),
        "resolver_status": pending["resolver"]["status"],
        "blockers": pending["blockers"],
    }


def finalize_closure(source: Path, output: Path) -> dict:
    """Resume from the six existing ZIPs; never re-extract or rebuild their bytes."""
    import os
    import zipfile

    source, output = source.absolute(), output.absolute()
    no_symlink_ancestors(source)
    no_symlink_ancestors(output)
    if output.exists() or not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("ARM64_NEW_RESUME_OUTPUT_REQUIRED")
    old = Arm64LockPreparation.model_validate(
        load_json(source / "arm64-dependency-lock.pending.json")
    )
    payloads = load_json(source / "payload-verification.json")
    if set(payloads) != {"cycler", "pyparsing", "python-dateutil", "pytz", "tzdata", "six"}:
        raise ValueError("ARM64_SIX_EXISTING_PAYLOADS_REQUIRED")
    snapshot = verify_snapshot(SOURCE, SOURCE_INDEX_SHA)
    pure, bindings, reports, proofs, policy_reviews = [], [], [], {}, []
    inputs = {
        str(source / "payload-verification.json"): sha(source / "payload-verification.json"),
        str(R7 / "arm64-dependency-lock.pending.json"): LOCK_SHA,
    }
    load_json(R7 / "arm64-dependency-lock.pending.json", LOCK_SHA)
    for package in old.packages:
        if package.architecture != "pure_python":
            continue
        if package.name in payloads:
            prior = payloads[package.name]
            path = Path(prior["path"])
            proof = verify_pure_runtime_payload(path, prior["manifest_sha256"])
            if (
                proof["payload_sha256"] != prior["payload_sha256"]
                or proof["files"] != prior["files"]
            ):
                raise ValueError("ARM64_EXISTING_PAYLOAD_CHANGED")
            binding = load_json(path / "source-binding.json", prior["original_binding_sha256"])
            # Recheck identity against the pinned R7 inventory, not only ZIP self-consistency.
            original = load_json(R7 / (package.name + "-source-binding.json"))
            if binding != original:
                raise ValueError("ARM64_SOURCE_BINDING_CHANGED_SINCE_R7")
            proofs[package.name] = {**proof, "path": str(path), "recreated": False}
            for f in path.iterdir():
                if f.is_file():
                    inputs[str(f)] = sha(f)
            pure.append(package.model_dump(mode="json"))
            bindings.append(binding)
        else:
            row = {
                "name": package.name,
                "version": package.version,
                "sha256": package.artifact_sha256,
                "filename": Path(package.source).name,
                "size_bytes": Path(package.source).stat().st_size,
            }
            provenance = package.source_provenance
            if row["size_bytes"] != provenance["size_bytes"]:
                raise ValueError("ARM64_PURE_WHEEL_SIZE_CHANGED")
            checked, report = pure_wheel(Path(package.source), row, provenance)
            if package.name == "packaging":
                recovered = packaging_cached_provenance(row)
                checked["supplier"] = "HISTORICAL_PYPI_RECEIPT"
                checked["source_provenance"] = {**provenance, "recovered_acquisition": recovered}
                inputs.update(recovered["files"])
            pure.append(checked)
            reports.append(report)
            inputs[package.source] = package.artifact_sha256
            if package.name == "pydantic":
                with zipfile.ZipFile(package.source) as archive:
                    raw = archive.read("pydantic/networks.py")
                    matches = credential_matches(raw)
                    if len(matches) != 11 or report["policy_findings"] != [
                        "CONTENT_POLICY_REJECTED:pydantic/networks.py"
                    ]:
                        raise ValueError("ARM64_PYDANTIC_POLICY_SCOPE_CHANGED")
                    review = CredentialContentReview(
                        distribution=package.name,
                        version=package.version,
                        wheel_sha256=package.artifact_sha256,
                        member="pydantic/networks.py",
                        member_sha256=hashlib.sha256(raw).hexdigest(),
                        scanner_sha256=credential_scanner_hash(),
                        matches=matches,
                        classification="UNKNOWN",
                        rationale="Runtime module, not a removable test/document file; exact ARM64 environment and limited content approval still required",
                        evidence_reference=str(source),
                    )
                    references = [
                        n
                        for n in archive.namelist()
                        if n.endswith(".py") and b"networks" in archive.read(n)
                    ]
                    policy_reviews.append(
                        {
                            "review": review.model_dump(mode="json"),
                            "review_sha256": content_hash(review.model_dump(mode="json")),
                            "runtime_source_references": references,
                            "exclude_file": False,
                            "environment": {
                                "architecture": "aarch64",
                                "python": "3.12",
                                "purpose": "Unchanged MOG2 Agent dependency runtime",
                                "base_digest": None,
                                "loader_sha256": None,
                                "mount": None,
                            },
                            "approval": None,
                            "status": "BLOCKED_ENVIRONMENT_AND_CONTENT_APPROVAL_REQUIRED",
                        }
                    )
    pandas = next(r for r in snapshot["reports"] if r["artifact"]["name"] == "pandas")
    manifest = load_json(
        Path(pandas["projection_scope"]["source_files"][0]["path"]),
        pandas["projection_scope"]["manifest_sha256"],
    )
    bindings.append(
        {
            "name": "pandas",
            "version": "2.2.2",
            "requires_python": pandas["requires_python"],
            "requirements": pandas["requirements"],
            "metadata_sha256": pandas["artifact"]["metadata_sha256"],
            "files": manifest["files"],
            "content_findings": [],
        }
    )
    resolver = PortingManager().review_arm64_artifact_closure(
        tuple(snapshot["reports"]) + tuple(reports), bindings=tuple(bindings)
    )["target_reconciliation"]
    observation = emulation_preparation_observation()
    observation["cached_OCI_proof"] = old.runtime_observation["cached_OCI_proof"]
    observation["local_caches"] = []
    for directory in (
        Path("/var/cache/apt/archives"),
        Path("/var/lib/docker"),
        Path("/var/lib/containerd"),
        Path("/opt/containerd"),
    ):
        try:
            names = sorted(p.name for p in directory.iterdir())
            observation["local_caches"].append(
                {
                    "path": str(directory),
                    "entries": names[:128],
                    "ARM64_image_verification": "NONE_FROM_DIRECTORY_NAMES",
                }
            )
        except OSError as exc:
            observation["local_caches"].append(
                {
                    "path": str(directory),
                    "error": type(exc).__name__,
                    "status": "UNKNOWN_NOT_INSPECTABLE",
                }
            )
    pending = dependency_lock_preparation(
        tuple(snapshot["reports"]), tuple(pure), resolver, observation
    ).model_dump(mode="json")
    candidates = cached_qemu_metadata()
    output.mkdir(parents=True, mode=0o700)
    save(output, "payload-final-verification.json", proofs)
    save(
        output,
        "pydantic-content-review.pending.json",
        {"reviews": policy_reviews, "no_approval_inherited": True},
    )
    save(output, "arm64-dependency-lock.pending.json", pending)
    save(
        output,
        "qemu-candidates-reverified.json",
        {
            "candidates": candidates,
            "gpgv_sha256": sha(Path("/usr/bin/gpgv")),
            "keyring_sha256": sha(Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")),
            "downloaded": False,
            "QEMU_executed": False,
        },
    )
    for c in candidates:
        inputs[c["index_path"]] = c["index_sha256"]
        inputs[c["release_path"]] = c["release_sha256"]
    harness = load_json(R7 / "arm64-harness-manifest.pending.json")
    harness["acquired_target_lock"] = pending
    harness["runtime_payloads"] = proofs
    harness["package_data_layout"] = (
        "Extract approved pure ZIPs to read-only package directories; do not assume pytz/tzdata file data work via zipimport"
    )
    save(output, "arm64-harness-manifest.pending.json", harness)
    save(output, "runtime-observation.json", observation)
    for n, h in inputs.items():
        if sha(Path(n)) != h:
            raise ValueError("ARM64_RESUME_INPUT_CHANGED")
    save(
        output,
        "preservation.json",
        {
            "inputs": inputs,
            "preserved": True,
            "new_payloads_created": 0,
            "native_extraction": False,
            "actual_network_Docker_QEMU_Agent_runs": 0,
            "uid": os.getuid(),
            "gid": os.getgid(),
        },
    )
    return {
        "packages": len(pending["packages"]),
        "payloads_reused": len(proofs),
        "selected_versions": len(resolver["selected_versions"]),
        "resolver": resolver["status"],
        "remaining_reasons": resolver["reasons"],
        "runtime_verified": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume-from", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            finalize_closure(args.resume_from, args.output)
            if args.resume_from
            else prepare_closure(args.output)
        )
    )
