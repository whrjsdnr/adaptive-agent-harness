"""Prepare exact inert Wheel materialization and CPU Runtime contracts; never execute them."""

import argparse
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from scripts.prepare_vision_runtime_closure import inputs

from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.oci_rootfs import assess_native_dependency_graph
from adaptive_agent_harness.porting.vision_packaging import plan_wheel_runtime_payload
from adaptive_agent_harness.porting.wheel_policy import credential_scanner_hash

PRIOR = Path("artifacts/phase20e-runtime-closure-20261103")
PREVIOUS = Path("artifacts/phase20f-generalized-adaptation-20261103")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def save(root, name, value):
    with (root / name).open("x") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def prepare(output, *, base_supplement=None):
    output = output.absolute()
    no_symlink_ancestors(output)
    if not output.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("MATERIALIZATION_PRIVATE_ARTIFACT_ROOT_REQUIRED")
    output.mkdir(mode=0o700)
    for name in (
        "manifests",
        "reports",
        "logs",
        "metrics",
        "diagrams",
        "charts",
        "screenshots",
        "ppt-assets",
        "review-final",
    ):
        (output / name).mkdir(mode=0o700)
    proofs = {}
    for root in (PRIOR, PREVIOUS):
        manifest = load(root / "evidence-manifest.json")
        for name, row in manifest["files"].items():
            if sha(root / name) != row["sha256"]:
                raise ValueError("MATERIALIZATION_PRIOR_EVIDENCE_CHANGED:" + name)
        proofs[str(root)] = len(manifest["files"])
    sources, restoration = inputs()
    save(
        output,
        "manifests/prior-evidence-and-restore.json",
        {"manifests": proofs, "acquisition_restore": restoration},
    )
    current = {
        str(path): sha(path)
        for base in ("src/adaptive_agent_harness", "scripts", "tests")
        for path in sorted(Path(base).rglob("*.py"))
    }
    save(
        output,
        "manifests/implementation-revision.json",
        {
            "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
            "dirty_tree_preserved": True,
            "python_file_hashes": current,
        },
    )
    old_environment = load(PRIOR / "manifests/runtime-environment-proposal.json")
    prior_review = load(PRIOR / "review-final/execution-approval-request.json")
    base_entries = load(PRIOR / "manifests/base-virtual-rootfs.json")["entries"]
    interpreter = base_entries["usr/bin/python3.12"]
    if interpreter["kind"] != "regular" or interpreter["elf"].get("machine") != 62:
        raise ValueError("MATERIALIZATION_BASE_INTERPRETER_UNKNOWN")
    entrypoint = ["/usr/bin/python3.12", *old_environment["entrypoint"][1:]]
    mounts = []
    for original in prior_review["scope"]["mounts"]:
        item = dict(original)
        if item["mode"].startswith("rw"):
            item["source"] = str(output / "execution/runtime-workspace" / Path(item["source"]).name)
        mounts.append(item)
    mounts.extend(
        [
            {
                "source": str(output / "execution/payload"),
                "target": "/opt/aah/venv/lib/python3.12/site-packages",
                "mode": "ro",
            },
            {
                "source": str((PRIOR / "adapters/drone_cpu_entry.CANDIDATE.py").absolute()),
                "target": "/opt/aah/adapters/drone_cpu_entry.py",
                "mode": "ro",
            },
        ]
    )
    environment = {
        "protocol": "CPU_OFFSCREEN_PAYLOAD_ENVIRONMENT_PROPOSAL_V1",
        "base_manifest_digest": old_environment["base_digest"],
        "base_config_digest": old_environment["base_config_digest"],
        "source_sha256": load(PREVIOUS / "manifests/three-agent-final/three-agent-matrix.json")[
            "real_drone"
        ]["source_sha256"],
        "implementation_manifest_sha256": sha(output / "manifests/implementation-revision.json"),
        "base_and_native_evidence_sha256": sha(PRIOR / "manifests/native-provider-summary.json"),
        "wheel_member_inventory_sha256": sha(
            PRIOR / "manifests/wheel-closure/runtime-payload-file-plan.json"
        ),
        "content_scanner_sha256": credential_scanner_hash(),
        "host_output_uid": os.getuid(),
        "host_output_gid": os.getgid(),
        "guest_uid_gid_proposed": [1000, 1000],
        "runtime_executed": False,
        "interpreter_path": "/usr/bin/python3.12",
        "interpreter_sha256": interpreter["sha256"],
        "entrypoint_candidate": entrypoint,
        "mounts_proposed_only": mounts,
        "read_only_rootfs_proposed": True,
    }
    additional_base = {}
    if base_supplement is not None:
        from adaptive_agent_harness.harness._utils import read_regular

        raw, _ = read_regular(
            base_supplement.parent,
            base_supplement.name,
            16 * 1024**2,
            reject_hardlinks=True,
        )
        additional_base = json.loads(raw)
        for name, row in additional_base.items():
            expected = base_entries[name]
            if (
                row["path"] != name
                or row["sha256"] != expected["sha256"]
                or row["size"] != expected["size"]
                or ("needed" in expected["elf"] and row["needed"] != expected["elf"]["needed"])
                or row["machine"] != "Advanced Micro Devices X86-64"
                or expected["elf"]["machine"] != 62
            ):
                raise ValueError("MATERIALIZATION_SUPPLEMENT_BASE_BINDING_CHANGED")
        environment["additional_base_native_report_sha256"] = hashlib.sha256(raw).hexdigest()
        save(output, "manifests/additional-base-native-readelf.json", additional_base)
    save(output, "manifests/environment.PROPOSED.json", environment)
    env_hash = sha(output / "manifests/environment.PROPOSED.json")
    member_plan = load(PRIOR / "manifests/wheel-closure/runtime-payload-file-plan.json")
    excluded = load(PRIOR / "manifests/wheel-closure/runtime-payload-exclusion-plan.json")
    plan = plan_wheel_runtime_payload(
        [
            {"path": str(path.absolute()), "artifact": report["artifact"]}
            for report, path in sources
        ],
        member_plan["files"],
        excluded["excluded_files"],
        environment_sha256=env_hash,
        wheel_data_policy="RETAIN_INERT_ORIGINAL_PATHS",
        allow_identical_shared_files=True,
    )
    save(output, "manifests/wheel-payload-materialization-plan.json", plan)
    # Include Base providers as consumers as well, closing the previous provider-only gap.
    raw_native = load(PRIOR / "manifests/wheel-closure/native-readelf-corrected.json")
    raw_base = load(PRIOR / "manifests/base-native-readelf.json")
    if set(raw_base) & set(additional_base):
        raise ValueError("MATERIALIZATION_DUPLICATE_BASE_REPORT")
    raw_base.update(additional_base)
    prefix = "/opt/aah/venv/lib/python3.12/site-packages/"

    def row(value, base=False):
        return {
            "path": "/" + value["path"] if base else prefix + value["path"],
            "sha256": value["sha256"],
            "machine": 62 if value.get("machine") == "Advanced Micro Devices X86-64" else None,
            "needed": value["needed"],
            "soname": value["soname"],
            "version_requirements": value["version_requirements"],
            "version_definitions": value["version_definitions"],
        }

    consumers = [row(r) for r in raw_native] + [row(r, True) for r in raw_base.values()]
    roots = [
        prefix + n
        for n in load(PRIOR / "manifests/minimal-headless-native-plan.json")[
            "selected_native_files"
        ]
    ]
    native = assess_native_dependency_graph(consumers, [], roots=roots)
    save(output, "manifests/native-transitive-base-consumers.json", native)
    content = load(PRIOR / "manifests/environment-bound-content-review.json")
    content.update(
        status="PROPOSED_NOT_APPROVED", environment_fingerprint=env_hash, automatic_exceptions=False
    )
    for item in content["files"]:
        item.update(environment_fingerprint=env_hash, exception_status="PROPOSED_NOT_APPROVED")
    save(output, "manifests/content-review.PROPOSED.json", content)
    runtime = {
        "environment_sha256": env_hash,
        "payload_plan_sha256": plan["plan_sha256"],
        "base_manifest_digest": environment["base_manifest_digest"],
        "base_config_digest": environment["base_config_digest"],
        "entrypoint_candidate": entrypoint,
        "offscreen": True,
        "resources_proposed_only": prior_review["scope"]["resources"],
        "mounts_proposed_only": mounts,
        "pythonpath_proposed": "/opt/aah/venv/lib/python3.12/site-packages:/opt/drone/project:/opt/vision-support/aah-runtime.zip",
        "mount_evidence": "NOT_APPLIED",
        "payload_root_proposed": str(output / "execution/payload"),
        "output_contract": "INTEGRATION_JSON_V1",
        "guest_plan_candidate": {
            "agent_argv": entrypoint,
            "agent_cwd": "/opt/drone/project",
            "integration_results_root": "/opt/drone/project/diagnostics/integration_ui",
            "output_contract": "INTEGRATION_JSON_V1",
            "target_architecture": "x86_64",
        },
        "collector": "orchestration.user_incubation.collect_vision_output(output_contract=INTEGRATION_JSON_V1)",
        "controller_scheduler": "REUSE_EXISTING_HOST_RESERVATION_MEASURED_CHILD_STOP_TIMEOUT; NEW_AGENT_DISPATCH_NOT_LIVE_VALIDATED",
        "guest_runner": "scripts.vision_standalone_guest.agent integration branch; existing MeasuredChild and SIGTERM/reap path",
        "uid_binding": "guest UID1000 proposal differs from legacy fixed65532; no legacy create command authorized",
        "schema_validation_is_not_inference_proof": True,
        "source_and_models_read_only": "PROPOSED_NOT_MOUNTED",
        "inference_fps": None,
        "inference_latency": None,
        "runtime_ready": False,
    }
    save(output, "manifests/runtime-execution-contract.PROPOSED.json", runtime)
    blocking = [
        "EXACT_CONTENT_APPROVALS_ABSENT_NO_EXCEPTIONS_ACTIVATED",
        "FULL_48_WHEEL_NATIVE_FEATURE_SET_HAS_19_MISSING_SONAMES; HEADLESS_SUBSET_NOT_FEATURE_EQUIVALENT",
        "RPATH_RUNTIME_APPROVAL_AND_LOADER_RESOLUTION_UNPROVED",
        "CERTIFICATE_STATIC_APPROVAL_IS_NOT_RUNTIME_PAYLOAD_INSTALL_AUTHORITY",
        "FILTERED_PAYLOAD_NOT_MATERIALIZED_AND_NOT_INDEPENDENTLY_VERIFIED",
        "NO_APPROVED_MATERIALIZATION_SESSION_DISPATCHER; LOW_LEVEL_EXTRACTOR_IS_NOT_AUTHORITY",
        "DERIVED_IMAGE_MOUNTS_UID_LIMITS_AND_NEW_AGENT_CONTROLLER_BINDING_NOT_LIVE_VALIDATED",
        "TWO_LARGE_QT_RESOURCE_FILES_REQUIRE_FULL_CONTENT_REVIEW; DEFAULT_LIMIT_NOT_RELAXED",
        "NEW_SOURCE_BOUND_SUPPORT_ZIP_AND_DAEMON_IMAGE_PRESENCE_NOT_VERIFIED",
    ]
    review = {
        "status": "BLOCKED_NOT_REQUESTED",
        "mode": "DEV_TEST",
        "created_at": datetime.now(UTC).isoformat(),
        "expires_at": None,
        "activation_allowed": False,
        "commands": [],
        "requested_approvals": [],
        "scope": {
            "operation": "VISION_INERT_PAYLOAD_AND_CPU_OFFSCREEN_CLOSURE_PROPOSAL",
            "environment_sha256": env_hash,
            "materialization_plan_sha256": sha(
                output / "manifests/wheel-payload-materialization-plan.json"
            ),
            "implementation_manifest_sha256": sha(
                output / "manifests/implementation-revision.json"
            ),
            "runtime_contract_sha256": sha(
                output / "manifests/runtime-execution-contract.PROPOSED.json"
            ),
            "content_review_sha256": sha(output / "manifests/content-review.PROPOSED.json"),
            "materializations_proposed": 1,
            "materialization_seconds_proposed": 1800,
            "network_requests": 0,
            "downloads": 0,
            "installations": 0,
            "runtime_live_attempts_authorized": 0,
        },
        "blocking_conditions": blocking,
    }
    save(output, "review-final/execution-approval-request.json", review)
    digest = sha(output / "review-final/execution-approval-request.json")
    (output / "review-final/execution-approval-request.sha256").write_text(
        digest + "  execution-approval-request.json\n"
    )
    summary = {
        "wheels": len(plan["sources"]),
        "source_members": len(plan["members"]),
        "kept_members": sum(r["disposition"] == "KEEP" for r in plan["members"]),
        "excluded_members": sum(r["disposition"] != "KEEP" for r in plan["members"]),
        "unique_payload_files": plan["payload_unique_files"],
        "identical_shared_paths": len(plan["shared_files"]),
        "payload_bytes_planned": plan["payload_bytes"],
        "expanded_source_bytes": plan["expanded_source_bytes"],
        "native_consumers_with_base": len(native["selected_consumers"]),
        "native_edges": len(native["edges"]),
        "version_requirements": len(native["version_checks"]),
        "missing_sonames": native["missing_sonames"],
        "unresolved_versions": len(native["unresolved_versions"]),
        "unevaluated_provider_dependencies": len(native["provider_dependencies_not_evaluated"]),
        "materializations": 0,
        "runtime_executions": 0,
        "review_status": review["status"],
        "review_sha256": digest,
    }
    save(output, "manifests/preparation-summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--base-native-supplement", type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output, base_supplement=args.base_native_supplement), indent=2))
