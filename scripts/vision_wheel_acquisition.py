"""Prepare/consume an exact two-Wheel DEV_TEST review; never install or execute payloads."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import parse_wheel_filename
from scripts.vision_dependency_metadata import ACTIONS, curl_arguments, save, sha
from scripts.vision_dependency_metadata import restore as restore_audit

from adaptive_agent_harness.advisor.acquisition import (
    audit_acquired_wheel,
    select_vision_pypi_wheel,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.environment import (
    CompatibilityTarget,
    DistributionMetadata,
    WheelArtifact,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.profiles import AgentProfile
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.build_backends import verify_record_stream
from adaptive_agent_harness.porting.dependencies import (
    EnvironmentDependencyResolver,
    read_distribution_metadata,
)
from adaptive_agent_harness.porting.oci_rootfs import (
    FileInspection,
    elf_dynamic,
    shared_object_filename,
)
from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit
from adaptive_agent_harness.runtime.managed import implementation_hash

EVIDENCE = Path("artifacts/phase16-k-dependency-closure-20261028")
OPERATION = "VISION_TWO_PINNED_WHEELS_ACQUISITION_AND_STATIC_AUDIT"
MATPLOTLIB_OPERATION = "VISION_MATPLOTLIB_ONLY_ACQUISITION_AND_STATIC_AUDIT"
PINS = (
    (
        "pandas",
        "2.2.2",
        12733396,
        "eee3a87076c0756de40b05c5e9a6069c035ba43e8dd71c379e68cab2c20f16ad",
    ),
    (
        "matplotlib",
        "3.8.4",
        11600837,
        "f51c4c869d4b60d769f7b4406eec39596648d9d70246428745a681c327a8ad30",
    ),
)
EXPANDED_LIMIT = 512 * 1024**2
ARM64_OPERATION = "ARM64_NINE_PINNED_WHEELS_ACQUISITION_AND_STATIC_AUDIT"
ARM64_RECOVERY_OPERATION = "ARM64_FOUR_REMAINING_WHEELS_WITH_PINNED_FIVE_REUSE_V1"
ARM64_ORIGIN_OPERATION = "ARM64_THREE_REMAINING_WITH_EXACT_OPENCV_STATIC_ORIGIN_V1"
ARM64_PANDAS_OPERATION = "ARM64_TWO_REMAINING_WITH_PINNED_PANDAS_PROJECTION_V1"
ARM64_PILLOW_OPERATION = "ARM64_FINAL_CORE_WITH_EXACT_PILLOW_STATIC_ORIGIN_V1"


def is_arm64(operation):
    return operation in {
        ARM64_OPERATION,
        ARM64_RECOVERY_OPERATION,
        ARM64_ORIGIN_OPERATION,
        ARM64_PANDAS_OPERATION,
        ARM64_PILLOW_OPERATION,
    }


def requests_from_evidence():
    """Re-select from saved publisher documents; no fresh network or latest lookup."""
    for entry in json.loads((EVIDENCE / "metadata-live-evidence-index.json").read_bytes())["files"]:
        path = Path(entry["path"])
        no_symlink_ancestors(path)
        raw, _ = read_regular(path.parent, path.name, 8 * 1024**2, reject_hardlinks=True)
        if len(raw) != entry["bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("WHEEL_PRIOR_EVIDENCE_CHANGED")
    restore_audit(EVIDENCE / "review-final/execution")
    plan = json.loads((EVIDENCE / "next-wheel-acquisition-plan.json").read_bytes())
    rows = []
    for i, (name, version, size, digest) in enumerate(PINS):
        p = EVIDENCE / f"review-final/execution/metadata-{i}.json"
        if sha(p) != plan["publisher_metadata"][i]["sha256"]:
            raise ValueError("WHEEL_PUBLISHER_EVIDENCE_CHANGED")
        candidate = select_vision_pypi_wheel(p.read_bytes(), name, version)
        if (candidate["size_bytes"], candidate["sha256"]) != (size, digest):
            raise ValueError("WHEEL_FIXED_PIN_MISMATCH")
        row = {k: candidate[k] for k in ("name", "version", "filename", "sha256", "size_bytes")}
        row["source_url"] = candidate["url"]
        expected = plan["packages"][i]
        if any(row[k] != expected[k] for k in row):
            raise ValueError("WHEEL_PLAN_MISMATCH")
        rows.append(row)
    return rows


def command(row):
    args = curl_arguments(row["source_url"])
    args[args.index("--max-filesize") + 1] = str(row["size_bytes"])
    args[args.index("--max-time") + 1] = "90"
    return args


def inspect(
    root,
    row,
    *,
    architecture="x86_64",
    origin_approval=None,
    pillow_origin_approval=None,
    expanded_limit=None,
    certificate_approval=None,
    static_environment_sha256=None,
    python_version="3.12.3",
    collect_policy_blocks=False,
):
    """Stream RECORD + native ELF and reuse content policy, without dlopen/extraction."""
    wheel = WheelArtifact(**row)
    if architecture not in {"x86_64", "aarch64"}:
        raise ValueError("WHEEL_TARGET_ARCHITECTURE")
    if origin_approval is not None:
        from adaptive_agent_harness.porting.arm64_rpath import analyze

        if architecture != "aarch64" or analyze(root, row) != origin_approval:
            raise ValueError("OPENCV_ORIGIN_APPROVAL_CHANGED")
    if pillow_origin_approval is not None:
        from adaptive_agent_harness.porting.arm64_rpath import analyze

        if (
            origin_approval is not None
            or architecture != "aarch64"
            or analyze(root, row, package="pillow") != pillow_origin_approval
        ):
            raise ValueError("PILLOW_ORIGIN_APPROVAL_CHANGED")
    static_origin_approval = (
        origin_approval if origin_approval is not None else pillow_origin_approval
    )
    if architecture == "aarch64":
        tags = parse_wheel_filename(wheel.filename)[3]
        platforms = sorted(
            {
                t.platform
                for t in tags
                if t.platform.startswith("manylinux") and t.platform.endswith("_aarch64")
            }
        )
        if not platforms:
            raise ValueError("WHEEL_ARM64_TAG_REQUIRED")
        allowed = set(cpython_tags((3, 12), platforms=platforms)) | set(
            compatible_tags((3, 12), interpreter="cp312", platforms=platforms)
        )
        if not tags & allowed:
            raise ValueError("WHEEL_ARM64_PYTHON_ABI")
    record = verify_record_stream(
        root, wheel, expanded_limit=EXPANDED_LIMIT if expanded_limit is None else expanded_limit
    )
    if certificate_approval is not None and architecture != "x86_64":
        raise ValueError("PUBLIC_CERTIFICATE_ENVIRONMENT_ARCHITECTURE")
    _, audit = audit_acquired_wheel(
        root,
        wheel,
        certificate_approval=certificate_approval,
        static_environment_sha256=static_environment_sha256,
        collect_policy_blocks=collect_policy_blocks,
    )
    native = []
    with regular_file(root.absolute(), wheel.filename) as source:
        with zipfile.ZipFile(source) as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                with archive.open(member) as body:
                    first = body.read(4)
                    if first != b"\x7fELF":
                        if shared_object_filename(member.filename):
                            if not collect_policy_blocks:
                                raise ValueError("WHEEL_NATIVE_NOT_ELF")
                            digest = hashlib.sha256(first)
                            while chunk := body.read(1024**2):
                                digest.update(chunk)
                            native.append(
                                {
                                    "path": member.filename,
                                    "sha256": digest.hexdigest(),
                                    "elf": {
                                        "status": "NON_ELF_NATIVE_NAME_BLOCKED",
                                        "machine": None,
                                        "actual_loading": "NOT_RUN",
                                    },
                                }
                            )
                        continue
                    inspection = FileInspection()
                    inspection.consume(first)
                    while chunk := body.read(1024**2):
                        inspection.consume(chunk)
                    # Architecture comes from the ELF header, independently of
                    # dynamic-path validation. A rejected RPATH is not a CPU mismatch.
                    header = inspection.prefix
                    machine = (
                        int.from_bytes(header[18:20], "little")
                        if len(header) >= 64 and header[:6] == b"\x7fELF\x02\x01"
                        else None
                    )
                    wrong_architecture = machine != (183 if architecture == "aarch64" else 62)
                    if wrong_architecture and not collect_policy_blocks:
                        raise ValueError("WHEEL_NATIVE_ARCHITECTURE")
                    try:
                        result = inspection.result()
                    except ValueError:
                        if not collect_policy_blocks:
                            raise
                        result = {
                            "elf": {
                                "status": "UNKNOWN_NATIVE_CONTRACT",
                                "actual_loading": "NOT_RUN",
                            }
                        }
                    if wrong_architecture:
                        result["elf"] = {
                            "status": "ARCHITECTURE_MISMATCH_BLOCKED",
                            "machine": machine,
                            "actual_loading": "NOT_RUN",
                        }
                    if (
                        architecture == "aarch64"
                        and result.get("elf", {}).get("status") == "UNKNOWN_STRING_PREFIX_LIMIT"
                    ):
                        unknown = result["elf"]
                        offset, size = (
                            unknown.get("string_table_offset"),
                            unknown.get("string_table_bytes"),
                        )
                        if (
                            type(offset) is not int
                            or type(size) is not int
                            or offset < 0
                            or not 0 < size <= 1024**2
                            or offset + size > member.file_size
                        ):
                            raise ValueError("WHEEL_ELF_STRING_WINDOW_RANGE")
                        with archive.open(member) as window:
                            # ZipExtFile.seek may allocate a16MiB replay buffer.
                            # Discard preceding data in the same1MiB stream cap.
                            remaining = offset
                            while remaining:
                                skipped = window.read(min(1024**2, remaining))
                                if not skipped:
                                    raise ValueError("WHEEL_ELF_STRING_WINDOW_TRUNCATED")
                                remaining -= len(skipped)
                            strings = window.read(size)
                        try:
                            result["elf"] = elf_dynamic(
                                bytes(inspection.prefix),
                                bytes(inspection.dynamic),
                                external_strings=(offset, strings),
                            )
                        except (ValueError, UnicodeError) as exc:
                            result["elf"] = {
                                "status": "UNKNOWN_MALFORMED_OR_DYNAMIC_CONTRACT",
                                "reason": str(exc),
                                "machine": machine,
                            }
                        result["elf"]["string_table_read"] = {
                            "offset": offset,
                            "bytes": size,
                            "scope": "BOUNDED_ZIP_MEMBER_WINDOW_NO_EXTRACTION",
                        }
                    result["elf"].setdefault("machine", machine)
                    if (
                        static_origin_approval is not None
                        and result["elf"].get("reason") == "PX4_DYNAMIC_UNSAFE_SEARCH_PATH"
                    ):
                        from adaptive_agent_harness.porting.arm64_rpath import (
                            accept,
                            raw_member_fields,
                        )

                        raw_fields = raw_member_fields(archive, member)
                        result["elf"] = accept(
                            raw_fields["fields"],
                            member.filename,
                            result["sha256"],
                            artifact_sha=wheel.sha256,
                            approval=static_origin_approval,
                            package="pillow" if pillow_origin_approval is not None else "opencv",
                        )
                    native.append({"path": member.filename, **result})
    dist = audit.distribution
    blockers = list(audit.policy_findings)
    if audit.startup_hooks:
        blockers.append("STARTUP_HOOK_REVIEW_REQUIRED")
    if not dist.requires_python:
        blockers.append("PYTHON_REQUIREMENT_UNKNOWN")
    elif python_version not in SpecifierSet(dist.requires_python):
        blockers.append("PYTHON_REQUIREMENT_UNSATISFIED")
    if any(n["elf"]["status"] != "STATIC_PARSED" for n in native):
        blockers.append("NATIVE_STATIC_CONTRACT_UNKNOWN")
    return {
        "artifact": dist.artifact.model_dump(mode="json"),
        "record": record,
        "requirements": list(dist.requirements),
        "provides_extras": list(dist.provides_extras),
        "requires_python": dist.requires_python,
        "native_files": native,
        "policy_findings": sorted(set(blockers)),
        "static_artifact_verified": not blockers,
        "runtime_ABI_verified": False,
        "installation_authorized": False,
        "target_architecture": architecture,
        **(
            {
                "diagnostic_only": True,
                "disposition": "QUARANTINED_NOT_INSTALLABLE_NOT_RUNTIME_APPROVED",
            }
            if collect_policy_blocks
            else {}
        ),
        **(
            {"certificate_static_approval": certificate_approval.model_dump(mode="json")}
            if certificate_approval is not None
            else {}
        ),
    }


def dependency_review(reports=()):
    """Existing resolver; unbound/installed metadata remains UNKNOWN, never a Lock."""
    manifest = json.loads(
        Path(
            "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
        ).read_bytes()
    )
    original = json.loads((EVIDENCE / "static-closure-candidates-r2.json").read_bytes())
    metadata = []
    acquired = {r["artifact"]["name"]: r for r in reports if r["static_artifact_verified"]}
    for row in original["metadata"]:
        if row["name"] in acquired:
            r = acquired[row["name"]]
            metadata.append(
                DistributionMetadata(
                    name=r["artifact"]["name"],
                    version=r["artifact"]["version"],
                    requires_python=r["requires_python"],
                    requirements=r["requirements"],
                    sha256=r["artifact"]["metadata_sha256"],
                    reference=r["artifact"]["filename"],
                    origin="WHEEL",
                )
            )
        else:
            path = Path(row["path"])
            if sha(path) != row["sha256"]:
                raise ValueError("WHEEL_CLOSURE_METADATA_CHANGED")
            metadata.append(read_distribution_metadata(path.parent, path.name))
    context = CompatibilityTarget(
        python_version="3.12.3",
        compatible_tags=("cp312-cp312-manylinux_2_17_x86_64", "py3-none-any"),
    )
    result = EnvironmentDependencyResolver().reconcile(
        AgentProfile.model_validate(manifest["analysis"]),
        locks=((EVIDENCE / "candidate-versions-r2.NOT-INSTALLABLE.toml").read_bytes(),),
        python_version=context.python_version,
        compatible_tags=context.compatible_tags,
        metadata=tuple(metadata),
        static_target=context,
    )
    return {
        "result": result.model_dump(mode="json"),
        "installable_lock_verified": False,
        "exact_new_required_packages": None,
        "OCI_ABI_verified": False,
        "scope": "CANDIDATE_CONSTRAINTS_AND_ACQUIRED_ROOT_METADATA_ONLY",
        "pytz_tzdata_new_environment_reuse_approved": False,
    }


def prepare(
    root,
    *,
    matplotlib_only=False,
    reuse_inputs=(),
    arm64=False,
    arm64_recovery=False,
    arm64_origin=False,
    arm64_pandas=False,
    arm64_pillow=False,
    drone=False,
    drone_recovery=False,
    drone_diagnostics=False,
    drone_diagnostics_recovery=False,
):
    drone = drone or drone_recovery or drone_diagnostics or drone_diagnostics_recovery
    if sum([drone_recovery, drone_diagnostics, drone_diagnostics_recovery]) > 1:
        raise ValueError("WHEEL_MULTIPLE_OPERATIONS")
    root = root.absolute()
    no_symlink_ancestors(root)
    if root.resolve() != root or not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("WHEEL_REVIEW_ROOT")
    if drone and any(
        [arm64, arm64_recovery, arm64_origin, arm64_pandas, arm64_pillow, matplotlib_only]
    ):
        raise ValueError("WHEEL_MULTIPLE_OPERATIONS")
    if sum([arm64_recovery, arm64_origin, arm64_pandas, arm64_pillow]) > 1:
        raise ValueError("WHEEL_MULTIPLE_RECOVERY_OPERATIONS")
    arm64 = arm64 or arm64_recovery or arm64_origin or arm64_pandas or arm64_pillow
    if arm64 and matplotlib_only:
        raise ValueError("WHEEL_MULTIPLE_OPERATIONS")
    cached, recovery_bound = [], []
    if drone:
        from scripts import drone_wheel_review as dr

        rows, cached, drone_bound = (
            dr.diagnostic_recovery_inputs()
            if drone_diagnostics_recovery
            else dr.diagnostic_inputs()
            if drone_diagnostics
            else dr.recovery_inputs()
            if drone_recovery
            else dr.inputs()
        )
    elif arm64:
        from adaptive_agent_harness.porting.arm64_artifacts import evidence_files, reuse_inventory
        from adaptive_agent_harness.porting.arm64_artifacts import (
            requests_from_evidence as arm_requests,
        )

        rows = arm_requests()
        reuse_inventory()
        if arm64_recovery:
            from adaptive_agent_harness.porting.arm64_artifacts import recovery_inputs

            rows, cached, recovery_bound = recovery_inputs()
        if arm64_origin:
            from adaptive_agent_harness.porting.arm64_artifacts import origin_recovery_inputs

            rows, cached, recovery_bound, origin_scope = origin_recovery_inputs()
        if arm64_pandas:
            from adaptive_agent_harness.porting.arm64_artifacts import pandas_recovery_inputs

            rows, cached, recovery_bound, origin_scope, pandas_scope = pandas_recovery_inputs()
        if arm64_pillow:
            from adaptive_agent_harness.porting.arm64_artifacts import pillow_recovery_inputs

            rows, cached, recovery_bound, origin_scope, pandas_scope, pillow_scope = (
                pillow_recovery_inputs()
            )
    else:
        rows = requests_from_evidence()
    if matplotlib_only:
        rows = [row for row in rows if row["name"] == "matplotlib"]
        if len(rows) != 1:
            raise ValueError("MATPLOTLIB_SINGLE_PIN_REQUIRED")
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700, parents=True)
    if drone:
        bound = [
            Path(__file__),
            Path("scripts/drone_wheel_review.py"),
            Path("scripts/vision_dependency_metadata.py"),
            *map(Path, reuse_inputs),
        ]
    elif arm64:
        bound = [
            Path(__file__),
            Path("scripts/vision_dependency_metadata.py"),
            *evidence_files(),
            *map(Path, reuse_inputs),
            *recovery_bound,
        ]
    else:
        bound = [
            Path(__file__),
            Path("scripts/vision_dependency_metadata.py"),
            EVIDENCE / "next-wheel-acquisition-plan.json",
            EVIDENCE / "metadata-live-evidence-index.json",
            *(EVIDENCE / f"review-final/execution/metadata-{i}.json" for i in range(2)),
        ]
        closure = json.loads((EVIDENCE / "static-closure-candidates-r2.json").read_bytes())
        bound.extend(Path(r["path"]) for r in closure["metadata"])
        bound.extend(
            [
                EVIDENCE / "static-closure-candidates-r2.json",
                EVIDENCE / "candidate-versions-r2.NOT-INSTALLABLE.toml",
                Path(
                    "artifacts/phase16-h-camera-closure-20261027/edge-project/agent-manifest.json"
                ),
            ]
        )
        bound.extend(Path(p) for p in reuse_inputs)
    scope = {
        "operation": dr.DIAGNOSTIC_RECOVERY_OPERATION
        if drone_diagnostics_recovery
        else dr.DIAGNOSTIC_OPERATION
        if drone_diagnostics
        else dr.RECOVERY_OPERATION
        if drone_recovery
        else dr.OPERATION
        if drone
        else ARM64_PILLOW_OPERATION
        if arm64_pillow
        else ARM64_PANDAS_OPERATION
        if arm64_pandas
        else ARM64_ORIGIN_OPERATION
        if arm64_origin
        else ARM64_RECOVERY_OPERATION
        if arm64_recovery
        else ARM64_OPERATION
        if arm64
        else MATPLOTLIB_OPERATION
        if matplotlib_only
        else OPERATION,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "execution_root": str(root / "execution"),
        "maximum_seconds": 28800 if arm64 or drone else 300,
        "maximum_requests": len(rows),
        "total_download_bytes": sum(row["size_bytes"] for row in rows),
        "expanded_limit_per_wheel": dr.EXPANDED_LIMIT if drone else EXPANDED_LIMIT,
        "requests": rows,
        "commands": [command(row) for row in rows],
        "implementation_sha256": implementation_hash(),
        "curl_sha256": sha("/usr/bin/curl"),
        "bound_files": {str(p.absolute()): sha(p) for p in bound},
        "exclusions": [
            "additional requests",
            "pip/APT",
            "Docker",
            "payload execution",
            "native extraction/dlopen",
            "Agent/Camera Live",
            "content exceptions",
            "pytz/tzdata runtime reuse",
            "DNS/CA/proxy changes",
        ],
        "resources": "Host sequential streaming; at most1MiB chunks + bounded ELF prefix; no OCI resource enforcement claimed",
    }
    if drone:
        scope["bound_files"].update(drone_bound)
        scope["python_version"] = ".".join(map(str, sys.version_info[:3]))
        scope["reused_artifacts"] = cached
        scope["local_reuse_scope"] = (
            "STATIC_AUDIT_ONLY_KNOWN_STARTUP_AND_REQUIRES_PYTHON_BLOCKS_PRESERVED"
        )
        scope["source_acceptance_scope"] = (
            "EXACT_TWO_CPU_TORCH_URLS_FOR_ACQUISITION_AUDIT_ONLY_NOT_INSTALLATION"
        )
        scope["host_preflight"] = dr.preflight(root)
        scope["minimum_free_bytes"] = dr.DISK_RESERVE
        scope["resources"] = (
            "Sequential host static audit; 1MiB streams; 2GiB expanded archive cap; request-boundary PSI<=10%, MemAvailable>=3GiB; no CPU/RAM/PID cgroup enforcement or runtime Mount claimed"
        )
        scope["runtime"] = {
            "status": "BLOCKED_NOT_REQUESTED",
            "image": None,
            "mount": None,
            "installations": 0,
            "Agent_runs": 0,
        }
        scope["execute_command_template"] = [
            str(Path(sys.executable).absolute()),
            "-m",
            "scripts.vision_wheel_acquisition",
            "execute",
            str(root / "execution-approval-request.json"),
            "--review-sha256",
            "<EXACT_REVIEW_SHA256>",
            "--approvals",
            "<USER_GRANTS_JSON>",
        ]
        scope["commands_sha256"] = content_hash(scope["commands"])
        if drone_diagnostics or drone_diagnostics_recovery:
            scope["policy_collection"] = dr.collection_contract(
                metadata_diagnostics=drone_diagnostics_recovery
            )
            scope["diagnostic_environment"] = dr.certificate_environment(
                root / "execution", scope["commands"]
            )
        if drone_recovery:
            scope["exclusions"] = [
                "all content exceptions except the exact certifi PEM and assertion static review"
                if value == "content exceptions"
                else value
                for value in scope["exclusions"]
            ]
            scope["certificate_static_review"] = dr.certificate_contract(
                dr.certificate_environment(root / "execution", scope["commands"])
            )
        scope["exclusions"].extend(
            [
                "runtime source approval reuse",
                "startup .pth execution",
                "x86 RPATH exceptions",
                "full venv Mount",
            ]
        )
    if arm64_recovery or arm64_origin or arm64_pandas or arm64_pillow:
        scope["reused_artifacts"] = cached
        scope["resources"] = (
            "Host sequential streaming: 1MiB chunks, 4MiB ELF prefix plus1MiB dynamic/string windows; bound inputs at most16MiB per read; no OCI enforcement"
        )
    if arm64_origin or arm64_pandas or arm64_pillow:
        scope["opencv_static_origin_approval"] = origin_scope
        scope["exclusions"].append("runtime RPATH acceptance or executable search mounts")
    if arm64_pandas or arm64_pillow:
        scope["pandas_static_projection_approval"] = pandas_scope
        scope["resources"] = (
            "Host sequential inspection: Wheel1MiB chunks, ELF4MiB prefix+1MiB windows; projection source read cap128MiB with pinned8993446byte ZIP; no executable Mount or OCI resource-enforcement claim"
        )
        scope["artifact_acceptance_scope"] = (
            "Eight whole Wheels plus pandas runtime projection; original pandas content remains BLOCKED"
        )
    if arm64_pillow:
        scope["pillow_static_origin_approval"] = pillow_scope
    save(
        root,
        "prepared-ledger.json",
        {"status": "PREPARED", "requests_used": 0, "session_id": scope["session_id"]},
    )
    scope["bound_files"][str(root / "prepared-ledger.json")] = sha(root / "prepared-ledger.json")
    review = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": scope,
        "scope_sha256": content_hash(scope),
        "approvals": [
            IntegrationApproval(
                action=a,
                subject_sha256=content_hash(scope),
                expires_at=scope["expires_at"],
                status="REQUESTED",
                approved_by="USER_APPROVAL_REQUIRED",
            ).model_dump(mode="json")
            for a in sorted(ACTIONS)
        ],
    }
    save(root, "execution-approval-request.json", review)
    return {
        "review": str(root / "execution-approval-request.json"),
        "sha256": sha(root / "execution-approval-request.json"),
        "status": review["status"],
    }


def validate(path, digest, grants):
    from scripts import drone_wheel_review as dr

    raw, _ = read_regular(path.parent, path.name, 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("WHEEL_REVIEW_SHA")
    review = json.loads(raw)
    s = review["scope"]
    if (
        s["operation"]
        not in {
            OPERATION,
            MATPLOTLIB_OPERATION,
            ARM64_OPERATION,
            ARM64_RECOVERY_OPERATION,
            ARM64_ORIGIN_OPERATION,
            ARM64_PANDAS_OPERATION,
            ARM64_PILLOW_OPERATION,
            dr.OPERATION,
            dr.RECOVERY_OPERATION,
            dr.DIAGNOSTIC_OPERATION,
            dr.DIAGNOSTIC_RECOVERY_OPERATION,
        }
        or s["mode"] != "DEV_TEST"
        or content_hash(s) != review["scope_sha256"]
        or datetime.now(UTC) >= datetime.fromisoformat(s["expires_at"])
    ):
        raise ValueError("WHEEL_SCOPE_EXPIRY")
    arm64 = is_arm64(s["operation"])
    drone = dr.is_operation(s["operation"])
    if drone:
        recovery = s["operation"] == dr.RECOVERY_OPERATION
        diagnostic = dr.is_diagnostic_operation(s["operation"])
        metadata_diagnostics = s["operation"] == dr.DIAGNOSTIC_RECOVERY_OPERATION
        rows, cached, bound = (
            dr.diagnostic_recovery_inputs()
            if metadata_diagnostics
            else dr.diagnostic_inputs()
            if diagnostic
            else dr.recovery_inputs()
            if recovery
            else dr.inputs()
        )
        if diagnostic:
            if s.get("policy_collection") != dr.collection_contract(
                metadata_diagnostics=metadata_diagnostics
            ):
                raise ValueError("DIAGNOSTIC_POLICY_CONTRACT_CHANGED")
            if s.get("diagnostic_environment") != dr.certificate_environment(
                Path(s["execution_root"]), s["commands"]
            ):
                raise ValueError("DIAGNOSTIC_ENVIRONMENT_CHANGED")
        elif "policy_collection" in s:
            raise ValueError("DIAGNOSTIC_UNREVIEWED_POLICY_COLLECTION")
        if recovery:
            expected_certificate = dr.certificate_contract(
                dr.certificate_environment(Path(s["execution_root"]), s["commands"])
            )
            if s.get("certificate_static_review") != expected_certificate:
                raise ValueError("PUBLIC_CERTIFICATE_REVIEW_ENVIRONMENT_CHANGED")
        elif "certificate_static_review" in s:
            raise ValueError("PUBLIC_CERTIFICATE_UNREVIEWED_EXCEPTION")
        if (
            Path(s["execution_root"]) != path.absolute().parent / "execution"
            or s.get("reused_artifacts") != cached
            or any(s["bound_files"].get(k) != v for k, v in bound.items())
            or s.get("minimum_free_bytes") != dr.DISK_RESERVE
            or s.get("commands_sha256") != content_hash(s["commands"])
            or s.get("python_version") != ".".join(map(str, sys.version_info[:3]))
            or s.get("runtime")
            != {
                "status": "BLOCKED_NOT_REQUESTED",
                "image": None,
                "mount": None,
                "installations": 0,
                "Agent_runs": 0,
            }
            or s.get("source_acceptance_scope")
            != "EXACT_TWO_CPU_TORCH_URLS_FOR_ACQUISITION_AUDIT_ONLY_NOT_INSTALLATION"
        ):
            raise ValueError("DRONE_SCOPE_CHANGED")
    elif arm64:
        from adaptive_agent_harness.porting.arm64_artifacts import (
            requests_from_evidence as arm_requests,
        )
        from adaptive_agent_harness.porting.arm64_artifacts import reuse_inventory

        if Path(s["execution_root"]) != path.absolute().parent / "execution":
            raise ValueError("WHEEL_ARM64_OUTPUT_ROOT")
        rows = arm_requests()
        reuse_inventory()
        if s["operation"] == ARM64_RECOVERY_OPERATION:
            from adaptive_agent_harness.porting.arm64_artifacts import recovery_inputs

            rows, cached, _ = recovery_inputs()
            if s.get("reused_artifacts") != cached:
                raise ValueError("WHEEL_ARM64_REUSE_SCOPE_CHANGED")
        elif s["operation"] == ARM64_ORIGIN_OPERATION:
            from adaptive_agent_harness.porting.arm64_artifacts import origin_recovery_inputs

            rows, cached, _, origin_scope = origin_recovery_inputs()
            if (
                s.get("reused_artifacts") != cached
                or s.get("opencv_static_origin_approval") != origin_scope
            ):
                raise ValueError("WHEEL_ARM64_ORIGIN_SCOPE_CHANGED")
        elif s["operation"] == ARM64_PANDAS_OPERATION:
            from adaptive_agent_harness.porting.arm64_artifacts import pandas_recovery_inputs

            rows, cached, _, origin_scope, pandas_scope = pandas_recovery_inputs()
            if (
                s.get("reused_artifacts") != cached
                or s.get("opencv_static_origin_approval") != origin_scope
                or s.get("pandas_static_projection_approval") != pandas_scope
            ):
                raise ValueError("WHEEL_ARM64_PANDAS_SCOPE_CHANGED")
        elif s["operation"] == ARM64_PILLOW_OPERATION:
            from adaptive_agent_harness.porting.arm64_artifacts import pillow_recovery_inputs

            rows, cached, _, origin_scope, pandas_scope, pillow_scope = pillow_recovery_inputs()
            if (
                s.get("reused_artifacts") != cached
                or s.get("opencv_static_origin_approval") != origin_scope
                or s.get("pandas_static_projection_approval") != pandas_scope
                or s.get("pillow_static_origin_approval") != pillow_scope
            ):
                raise ValueError("WHEEL_ARM64_PILLOW_SCOPE_CHANGED")
        elif s.get("reused_artifacts"):
            raise ValueError("WHEEL_UNREVIEWED_REUSE")
    else:
        rows = requests_from_evidence()
    if (
        s["operation"]
        not in {ARM64_ORIGIN_OPERATION, ARM64_PANDAS_OPERATION, ARM64_PILLOW_OPERATION}
        and "opencv_static_origin_approval" in s
    ):
        raise ValueError("WHEEL_UNREVIEWED_ORIGIN_EXCEPTION")
    if (
        s["operation"] not in {ARM64_PANDAS_OPERATION, ARM64_PILLOW_OPERATION}
        and "pandas_static_projection_approval" in s
    ):
        raise ValueError("WHEEL_UNREVIEWED_PANDAS_PROJECTION")
    if s["operation"] != ARM64_PILLOW_OPERATION and "pillow_static_origin_approval" in s:
        raise ValueError("WHEEL_UNREVIEWED_PILLOW_EXCEPTION")
    if s["operation"] == MATPLOTLIB_OPERATION:
        rows = [row for row in rows if row["name"] == "matplotlib"]
        if len(rows) != 1:
            raise ValueError("MATPLOTLIB_SINGLE_PIN_REQUIRED")
    if (
        s["requests"] != rows
        or s["commands"] != [command(r) for r in rows]
        or s["maximum_requests"] != len(rows)
        or s["maximum_seconds"] != (28800 if arm64 or drone else 300)
        or s["total_download_bytes"] != sum(row["size_bytes"] for row in rows)
        or s["expanded_limit_per_wheel"] != (dr.EXPANDED_LIMIT if drone else EXPANDED_LIMIT)
        or s["implementation_sha256"] != implementation_hash()
        or s["curl_sha256"] != sha("/usr/bin/curl")
    ):
        raise ValueError("WHEEL_SCOPE_CHANGED")
    for name, expected in s["bound_files"].items():
        no_symlink_ancestors(Path(name))
        cached_row = next(
            (r["artifact"] for r in s.get("reused_artifacts", []) if r["path"] == name), None
        )
        if cached_row is not None:
            with regular_file(Path(name).parent, Path(name).name) as stream:
                st = os.fstat(stream.fileno())
                if (
                    st.st_nlink != 1
                    or st.st_size != cached_row["size_bytes"]
                    or hashlib.file_digest(stream, "sha256").hexdigest() != expected
                ):
                    raise ValueError("WHEEL_BOUND_CACHED_INPUT_CHANGED")
            continue
        data, _ = read_regular(
            Path(name).parent, Path(name).name, 16 * 1024**2, reject_hardlinks=True
        )
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("WHEEL_BOUND_INPUT_CHANGED")
    parsed = [IntegrationApproval.model_validate(g) for g in grants]
    if len(parsed) != 4 or {g.action.value for g in parsed} != ACTIONS:
        raise ValueError("WHEEL_APPROVAL_COVERAGE")
    for g in parsed:
        if g.review_sha256 != digest or g.expires_at > datetime.fromisoformat(s["expires_at"]):
            raise ValueError("WHEEL_APPROVAL_BINDING")
        g.require(g.action, review["scope_sha256"])
    return review


def fetch(row, target, timeout):
    with target.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        argv = command(row) + [
            "--output",
            f"/proc/self/fd/{stream.fileno()}",
            "--write-out",
            "%{http_code}\n%{url_effective}\n%{size_download}\n%{remote_ip}\n",
        ]
        proc = subprocess.run(
            argv,
            cwd=target.parent,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            pass_fds=(stream.fileno(),),
            timeout=timeout,
            check=False,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        )
        stream.flush()
        os.fsync(stream.fileno())
    fields = proc.stdout.decode(errors="replace").splitlines()
    return {
        "command": argv,
        "exit_code": proc.returncode,
        "stdout": proc.stdout.decode(errors="replace"),
        "stderr": proc.stderr.decode(errors="replace")[:16384],
        "http_status": fields[0] if len(fields) == 4 else None,
        "effective_url": fields[1] if len(fields) == 4 else None,
        "TLS_verification": "DEFAULT_ENABLED_NO_INSECURE_OR_REDIRECT",
    }


def restore(root):
    from scripts import drone_wheel_review as dr

    proof = restore_audit(root)
    receipt = json.loads((root / "receipt.json").read_bytes())
    ledger = json.loads((root / "ledger.json").read_bytes())
    maximum = (
        15
        if ledger.get("operation") == dr.DIAGNOSTIC_RECOVERY_OPERATION
        else 26
        if ledger.get("operation") == dr.DIAGNOSTIC_OPERATION
        else 34
        if ledger.get("operation") == dr.RECOVERY_OPERATION
        else 37
        if ledger.get("operation") == dr.OPERATION
        else 1
        if ledger.get("operation") == ARM64_PILLOW_OPERATION
        else 3
        if ledger.get("operation") == ARM64_ORIGIN_OPERATION
        else 4
        if ledger.get("operation") == ARM64_RECOVERY_OPERATION
        else 9
        if ledger.get("operation") == ARM64_OPERATION
        else 2
    )
    if not 0 <= ledger["requests_used"] <= ledger["maximum_requests"] <= maximum:
        raise ValueError("WHEEL_RESTORE_BUDGET_CHANGED")
    for name, row in receipt["artifacts"].items():
        with regular_file(root, name) as source:
            if (
                os.fstat(source.fileno()).st_size != row["size_bytes"]
                or hashlib.file_digest(source, "sha256").hexdigest() != row["sha256"]
            ):
                raise ValueError("WHEEL_RESTORE_ARTIFACT_CHANGED")
    for name, row in receipt.get("quarantined_files", {}).items():
        with regular_file(root, name) as source:
            if (
                os.fstat(source.fileno()).st_size != row["size_bytes"]
                or hashlib.file_digest(source, "sha256").hexdigest() != row["sha256"]
            ):
                raise ValueError("WHEEL_QUARANTINE_CHANGED")
    reused = receipt.get("reused_artifacts", [])
    if ledger.get("operation") == dr.DIAGNOSTIC_RECOVERY_OPERATION and len(reused) != 33:
        raise ValueError("METADATA_RECOVERY_REUSED_COUNT_CHANGED")
    if ledger.get("operation") == dr.DIAGNOSTIC_OPERATION and len(reused) != 22:
        raise ValueError("DIAGNOSTIC_REUSED_COUNT_CHANGED")
    if ledger.get("operation") == dr.RECOVERY_OPERATION and len(reused) != 14:
        raise ValueError("CERTIFI_REUSED_COUNT_CHANGED")
    if ledger.get("operation") == ARM64_RECOVERY_OPERATION and len(reused) != 5:
        raise ValueError("WHEEL_REUSED_COUNT_CHANGED")
    if ledger.get("operation") == ARM64_ORIGIN_OPERATION and len(reused) != 6:
        raise ValueError("WHEEL_REUSED_COUNT_CHANGED")
    if ledger.get("operation") in {ARM64_PANDAS_OPERATION, ARM64_PILLOW_OPERATION}:
        if len(reused) != (8 if ledger.get("operation") == ARM64_PILLOW_OPERATION else 7):
            raise ValueError("WHEEL_REUSED_COUNT_CHANGED")
        for row in receipt.get("projection_sources", []):
            path = Path(row["path"])
            no_symlink_ancestors(path)
            data, mode = read_regular(path.parent, path.name, 128 * 1024**2, reject_hardlinks=True)
            identity = path.stat()
            if (
                len(data) != row["size_bytes"]
                or hashlib.sha256(data).hexdigest() != row["sha256"]
                or mode != 0o444
                or (identity.st_ino, identity.st_dev, identity.st_uid, identity.st_gid)
                != (row["inode"], row["device"], row["uid"], row["gid"])
            ):
                raise ValueError("WHEEL_PANDAS_PROJECTION_RESTORE_CHANGED")
        if len(receipt.get("projection_sources", [])) != 3:
            raise ValueError("WHEEL_PANDAS_PROJECTION_RESTORE_COUNT")
    for reference in reused:
        source = Path(reference["path"])
        no_symlink_ancestors(source)
        with regular_file(source.parent, source.name) as stream:
            row = reference["artifact"]
            if (
                os.fstat(stream.fileno()).st_size != row["size_bytes"]
                or hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]
            ):
                raise ValueError("WHEEL_REUSED_BYTES_CHANGED")
    return {**proof, "artifact_hashes_verified": len(receipt["artifacts"])}


def execute(path, digest, grants, *, transport=fetch):
    from scripts import drone_wheel_review as dr

    review = validate(path, digest, grants)
    scope = review["scope"]
    drone = dr.is_operation(scope["operation"])
    diagnostic = dr.is_diagnostic_operation(scope["operation"])
    metadata_diagnostics = scope["operation"] == dr.DIAGNOSTIC_RECOVERY_OPERATION
    root = Path(scope["execution_root"])
    no_symlink_ancestors(root)
    initial_host = dr.preflight(root.parent) if drone else None
    root.mkdir(mode=0o700)  # exclusive claim; no restart/budget reset
    quarantine = root / "quarantine"
    quarantine.mkdir(mode=0o700)
    identity = {k: scope[k] for k in ("session_id", "run_id")}
    identity["review_sha256"] = digest
    identity["operation"] = scope["operation"]
    save(root, "claim.json", identity)
    save(root, "grants.json", grants)
    sink = PersistentAttemptAudit(
        root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy()
    )
    used = count = 0
    failure, secondary, artifacts, reports = None, [], {}, []
    deadline = time.monotonic() + scope["maximum_seconds"]

    def event(kind, payload):
        nonlocal count
        begin = time.monotonic()
        result = sink(
            [
                {
                    **identity,
                    "kind": kind,
                    "audit_class": "CRITICAL",
                    "audit_event_id": f"{scope['run_id']}:{count}:{kind}",
                    "payload": payload,
                }
            ]
        )
        count += result["committed"]
        if result["committed"] != 1 or time.monotonic() - begin >= 5:
            raise ValueError("WHEEL_CRITICAL_AUDIT")

    checkpoint = None
    try:
        event("SESSION_OPEN", {"scope_sha256": review["scope_sha256"]})
        if drone:
            save(root, "host-before.json", initial_host)
        for i, reference in enumerate(scope.get("reused_artifacts", [])):
            validate(path, digest, grants)
            source = Path(reference["path"])
            options = {}
            if drone:
                options["python_version"] = scope["python_version"]
                options["collect_policy_blocks"] = diagnostic
            if (
                scope["operation"] == dr.RECOVERY_OPERATION
                and reference["artifact"]["name"] == "certifi"
            ):
                options["certificate_approval"] = dr.authorized_certificate(scope, digest, grants)
                options["static_environment_sha256"] = scope["certificate_static_review"][
                    "environment_sha256"
                ]
            if (
                reference["artifact"]["name"] == "opencv-contrib-python"
                and scope.get("opencv_static_origin_approval") is not None
            ):
                options["origin_approval"] = scope["opencv_static_origin_approval"]
            if (
                reference["artifact"]["name"] == "pillow"
                and scope.get("pillow_static_origin_approval") is not None
            ):
                options["pillow_origin_approval"] = scope["pillow_static_origin_approval"]
            report = inspect(
                source.parent,
                reference["artifact"],
                architecture="x86_64" if drone else "aarch64",
                **options,
            )
            if (
                reference["artifact"]["name"] == "pandas"
                and scope.get("pandas_static_projection_approval") is not None
            ):
                from adaptive_agent_harness.porting.arm64_pandas import inspect_projection

                save(root, "pandas-original-wheel-blocked.json", report)
                pandas_scope, report = inspect_projection(source.parent, report)
                if pandas_scope != scope["pandas_static_projection_approval"]:
                    raise ValueError("WHEEL_PANDAS_PROJECTION_APPROVAL_CHANGED")
            if drone:
                if metadata_diagnostics:
                    dr.verify_publisher_binding(report, diagnostic_only=True)
                else:
                    dr.verify_publisher_binding(report)
            save(root, f"reused-wheel-{i}.json", report)
            reports.append(report)
            if drone:
                expected_findings = {
                    "setuptools": ["STARTUP_HOOK_REVIEW_REQUIRED"],
                    "mpmath": ["PYTHON_REQUIREMENT_UNKNOWN"],
                }.get(reference["artifact"]["name"], [])
                if report["policy_findings"] != expected_findings and not diagnostic:
                    raise ValueError("DRONE_LOCAL_POLICY_CHANGED")
            event(
                "INVOKE_TOOL",
                {
                    "reused_source": str(source),
                    "report_sha256": sha(root / f"reused-wheel-{i}.json"),
                },
            )
            if not report["static_artifact_verified"] and not drone:
                raise ValueError("WHEEL_REUSED_POLICY_OR_STATIC_CONTRACT_BLOCKED")
        for i, row in enumerate(scope["requests"]):
            validate(path, digest, grants)
            if drone:
                observed = dr.preflight(root)
                save(root, f"host-before-request-{i}.json", observed)
                if observed["host_oom_kill"] != initial_host["host_oom_kill"]:
                    raise ValueError("DRONE_HOST_OOM_CHANGED")
            if time.monotonic() >= deadline:
                raise TimeoutError("WHEEL_SESSION_DEADLINE")
            if is_arm64(scope["operation"]) and shutil.disk_usage(root).free < 1024**3 + sum(
                r["size_bytes"] for r in scope["requests"][i:]
            ):
                raise ValueError("RESOURCE_DISK_SPACE_INSUFFICIENT")
            target = quarantine / row["filename"]
            used += 1
            save(
                root,
                f"reservation-{i}.json",
                {"request": row, "requests_used": used, "retry": False},
            )
            event("CONNECT_NETWORK", row)
            begin = time.monotonic()
            result = transport(row, target, min(95, deadline - begin))
            result["elapsed_seconds"] = time.monotonic() - begin
            save(root, f"transport-{i}.json", result)
            if (
                result["exit_code"] != 0
                or result["http_status"] != "200"
                or result["effective_url"] != row["source_url"]
            ):
                raise ValueError("WHEEL_HTTPS_FAILURE")
            report = (
                inspect(
                    quarantine,
                    dr.authorized_artifact(row, grants, scope["expires_at"]),
                    expanded_limit=dr.EXPANDED_LIMIT,
                    python_version=scope["python_version"],
                    collect_policy_blocks=diagnostic,
                )
                if drone
                else (
                    inspect(quarantine, row, architecture="aarch64")
                    if is_arm64(scope["operation"])
                    else inspect(quarantine, row)
                )
            )
            if drone:
                if metadata_diagnostics:
                    dr.verify_publisher_binding(report, diagnostic_only=True)
                else:
                    dr.verify_publisher_binding(report)
            save(root, f"wheel-{i}.json", report)
            reports.append(report)
            artifacts[str(target.relative_to(root))] = row
            event("INVOKE_TOOL", {"report_sha256": sha(root / f"wheel-{i}.json")})
            if drone:
                observed = dr.preflight(root)
                save(root, f"host-after-request-{i}.json", observed)
                if observed["host_oom_kill"] != initial_host["host_oom_kill"]:
                    raise ValueError("DRONE_HOST_OOM_CHANGED")
            blocking = report["policy_findings"]
            if drone:
                # Missing upstream Requires-Python stays UNKNOWN and blocks the
                # final Lock/Runtime; it is not a content exception or a false
                # version incompatibility in the byte-acquisition stage.
                blocking = [r for r in blocking if r != "PYTHON_REQUIREMENT_UNKNOWN"]
            if blocking and not diagnostic:
                raise ValueError("WHEEL_CONTENT_OR_STATIC_ABI_BLOCKED_QUARANTINED")
            if time.monotonic() >= deadline or datetime.now(UTC) >= datetime.fromisoformat(
                scope["expires_at"]
            ):
                raise TimeoutError("WHEEL_SESSION_DEADLINE")
        if diagnostic:
            closure = dr.diagnostic_closure(reports)
        elif drone:
            closure = {
                "status": "BLOCKED_NOT_INSTALLABLE",
                "artifacts_audited": len(reports),
                "dependency_lock_verified": False,
                "runtime_verified": False,
            }
        elif is_arm64(scope["operation"]):
            from adaptive_agent_harness.porting.arm64_artifacts import (
                dependency_review as arm_dependency_review,
            )

            closure = arm_dependency_review(reports)
        else:
            closure = dependency_review(reports)
        save(root, "dependency-candidates.json", closure)
    except Exception as exc:
        failure = {"type": type(exc).__name__, "reason": str(exc)}
    finally:
        try:
            event("TERMINATE_AGENT", {"subprocesses_reaped": True, "first_failure": failure})
        except Exception as exc:
            secondary.append({"stage": "AUDIT_FINALIZER", "reason": str(exc)})
        try:
            checkpoint = sink.finish_storage()
        except Exception as exc:
            secondary.append({"stage": "AUDIT_STORAGE_CLEANUP", "reason": str(exc)})
        try:
            if any(sha(Path(n)) != d for n, d in scope["bound_files"].items()):
                raise ValueError("BOUND_INPUT_CHANGED")
        except Exception as exc:
            secondary.append({"stage": "PRESERVATION", "reason": str(exc)})
        quarantined = {}
        if is_arm64(scope["operation"]) or drone:
            try:
                for file in quarantine.iterdir():
                    with regular_file(quarantine, file.name) as body:
                        quarantined[str(file.relative_to(root))] = {
                            "size_bytes": os.fstat(body.fileno()).st_size,
                            "sha256": hashlib.file_digest(body, "sha256").hexdigest(),
                            "disposition": "PRESERVED_NOT_AN_IMPLICIT_VERIFICATION",
                        }
            except Exception as exc:
                secondary.append({"stage": "QUARANTINE_PRESERVATION", "reason": str(exc)})
        evidence = {p.name: sha(p) for p in root.glob("*.json")}
        save(
            root,
            "ledger.json",
            {
                **identity,
                "requests_used": used,
                "maximum_requests": scope["maximum_requests"],
                "status": "HALTED" if failure or secondary else "PENDING_INDEPENDENT_RESTORE",
                "first_failure": failure,
                "secondary_errors": secondary,
            },
        )
        save(
            root,
            "receipt.json",
            {
                **identity,
                "ledger_sha256": sha(root / "ledger.json"),
                "audit_sha256": sha(root / "audit.sqlite3"),
                "audit_events": count,
                "pending_queue": 0,
                "checkpoint": checkpoint,
                "evidence_sha256": evidence,
                "artifacts": artifacts,
                "quarantined_files": quarantined,
                "reused_artifacts": scope.get("reused_artifacts", []),
                "projection_sources": scope.get("pandas_static_projection_approval", {}).get(
                    "source_files", []
                ),
                **(
                    {"certificate_static_review": scope["certificate_static_review"]}
                    if "certificate_static_review" in scope
                    else {}
                ),
            },
        )
    restored = None
    try:
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                "import json,sys;from pathlib import Path;from scripts.vision_wheel_acquisition import restore;print(json.dumps(restore(Path(sys.argv[1]))))",
                str(root),
            ],
            capture_output=True,
            cwd=Path(__file__).resolve().parent.parent,
            check=True,
            timeout=30,
        )
        restored = {**json.loads(child.stdout), "independent_process": True}
        save(root, "separate-process-restore.json", restored)
    except Exception as exc:
        secondary.append({"stage": "RESTORE", "reason": str(exc)})
    result = {
        "status": "HALTED"
        if failure or secondary
        else "COMPLETED_QUARANTINE_DIAGNOSTICS_ONLY"
        if diagnostic
        else "COMPLETED_WHEEL_STATIC_AUDIT_ONLY",
        "requests_used": used,
        "first_failure": failure,
        "secondary_errors": secondary,
        "reports": reports,
        "restore": restored,
        "dependency_lock_verified": False,
        "Docker_runs": 0,
        "Agent_runs": 0,
        **(
            {
                "policy_collection": scope["policy_collection"],
                "blocked_archives": [
                    r["artifact"]["name"] for r in reports if r["policy_findings"]
                ],
                "policy_exceptions_granted": False,
            }
            if diagnostic
            else {}
        ),
    }
    if is_arm64(scope["operation"]):
        result.update(
            ARM64_WHEEL_ARTIFACTS_VERIFIED=not failure
            and not secondary
            and len(reports) == 9
            and all(r["static_artifact_verified"] for r in reports),
            ARM64_DEPENDENCY_LOCK_VERIFIED=False,
            ARM64_HARNESS_GENERATED=False,
            ARM64_EMULATED_RUNTIME_VERIFIED=False,
            ARM64_REAL_DEVICE_VERIFIED=False,
        )
        if scope["operation"] in {ARM64_PANDAS_OPERATION, ARM64_PILLOW_OPERATION}:
            result["artifact_acceptance_scope"] = scope["artifact_acceptance_scope"]
            result["pandas_original_wheel_content"] = "BLOCKED"
            result["all_original_wheels_content_verified"] = False
            result["ARM64_PANDAS_RUNTIME_PAYLOAD_VERIFIED"] = not secondary and any(
                r.get("artifact_form") == "PANDAS_RUNTIME_PROJECTION"
                and r["static_artifact_verified"]
                for r in reports
            )
            result["ARM64_NATIVE_ELF_STATIC_VERIFIED"] = result["ARM64_WHEEL_ARTIFACTS_VERIFIED"]
            result["ARM64_DEPENDENCY_ARTIFACTS_EVALUATED"] = (
                not failure and not secondary and (root / "dependency-candidates.json").is_file()
            )
            if scope["operation"] == ARM64_PILLOW_OPERATION:
                result["ARM64_PILLOW_RPATH_STATIC_VERIFIED"] = not secondary and any(
                    q.get("artifact", {}).get("name") == "pillow" and q["static_artifact_verified"]
                    for q in reports
                )
    save(root, "final-report.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "execute"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--matplotlib-only", action="store_true")
    parser.add_argument("--arm64", action="store_true")
    parser.add_argument("--arm64-recovery", action="store_true")
    parser.add_argument("--arm64-origin", action="store_true")
    parser.add_argument("--arm64-pandas", action="store_true")
    parser.add_argument("--arm64-pillow", action="store_true")
    parser.add_argument("--drone", action="store_true")
    parser.add_argument("--drone-recovery", action="store_true")
    parser.add_argument("--drone-diagnostics", action="store_true")
    parser.add_argument("--drone-diagnostics-recovery", action="store_true")
    parser.add_argument("--review-sha256")
    parser.add_argument("--approvals", type=Path)
    args = parser.parse_args()
    if args.mode == "prepare":
        print(
            json.dumps(
                prepare(
                    args.path,
                    matplotlib_only=args.matplotlib_only,
                    arm64=args.arm64,
                    arm64_recovery=args.arm64_recovery,
                    arm64_origin=args.arm64_origin,
                    arm64_pandas=args.arm64_pandas,
                    arm64_pillow=args.arm64_pillow,
                    drone=args.drone,
                    drone_recovery=args.drone_recovery,
                    drone_diagnostics=args.drone_diagnostics,
                    drone_diagnostics_recovery=args.drone_diagnostics_recovery,
                )
            )
        )
    else:
        if not args.review_sha256 or not args.approvals:
            parser.error("exact SHA and explicit approvals file required")
        provided = json.loads(args.approvals.read_bytes())
        if provided["review_sha256"] != args.review_sha256:
            raise ValueError("WHEEL_GRANT_FILE_BINDING")
        print(json.dumps(execute(args.path.absolute(), args.review_sha256, provided["grants"])))
