"""Pure Edge review over existing Builder/Docker policies; never execute or approve."""

import hashlib
import re

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessSpecification,
    ContainerPlatform,
)
from adaptive_agent_harness.harness.builder import render_dockerfile
from adaptive_agent_harness.runtime.docker import DockerCLI


def edge_review(
    specification: ContainerHarnessSpecification,
    *,
    image_inspect: dict,
    daemon_info: dict,
    buildkit_available: bool,
) -> dict:
    """Local image config ID is distinct from registry manifest digest.

    These supplied observations are not attestations or execution grants. Real
    execution must repeat ManagedDockerCLI preflight and exact approval checks.
    """
    spec = ContainerHarnessSpecification.model_validate_json(specification.model_dump_json())
    blockers = []
    platform = spec.container_platform.value
    reference = spec.image.reference
    if "@sha256:" not in reference:
        blockers.append("IMMUTABLE_IMAGE_REFERENCE_REQUIRED")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_inspect.get("Id", "")):
        blockers.append("LOCAL_IMAGE_CONFIG_ID_INVALID")
    if reference not in image_inspect.get("RepoDigests", []):
        blockers.append("LOCAL_IMAGE_DIGEST_UNVERIFIED")
    actual_platform = f"{image_inspect.get('Os')}/{image_inspect.get('Architecture')}"
    if platform is None or actual_platform != platform.value:
        blockers.append("IMAGE_ARCHITECTURE_MISMATCH")
    config = image_inspect.get("Config", {})
    if config.get("OnBuild") or config.get("Volumes"):
        blockers.append("INHERITED_EXECUTION_OR_VOLUMES_FORBIDDEN")
    if daemon_info.get("OSType") != "linux" or daemon_info.get("CgroupVersion") != "2":
        blockers.append("LINUX_CGROUP_V2_REQUIRED")
    if not buildkit_available:
        blockers.append("BUILDKIT_UNAVAILABLE")
    if spec.compatibility.verdict.value != "FIT" or spec.unknowns:
        blockers.append("CORE_REVIEW_REQUIRED")
    if spec.installation.mode != "NONE":
        blockers.append("DEPENDENCY_INSTALLATION_SEPARATE_APPROVAL")
    if spec.mounts:
        blockers.append("MANAGED_BIND_MOUNTS_UNSUPPORTED")
    if spec.environment_references:
        blockers.append("ENVIRONMENT_BINDING_SEPARATE_REVIEW")
    if spec.network.effective_network_mode != "none":
        blockers.append("NETWORK_MUST_BE_DENIED")
    if spec.security.read_only_rootfs_compatible.value is not True:
        blockers.append("READ_ONLY_ROOTFS_REQUIRED")
    limits = spec.resource_limits
    if limits.cpu_cores is None or limits.ram_bytes is None:
        blockers.append("RESOURCE_BUDGET_UNKNOWN")
    elif limits.cpu_cores > daemon_info.get("NCPU", 0) or limits.ram_bytes > daemon_info.get(
        "MemTotal", 0
    ):
        blockers.append("DAEMON_CAPACITY_EXCEEDED")
    if spec.placement and any(
        cpu >= daemon_info.get("NCPU", 0) for cpu in spec.placement.cpu_affinity
    ):
        blockers.append("CPU_AFFINITY_UNAVAILABLE")
    commands = None
    if not blockers:
        commands = DockerCLI().create_arguments(
            "aah-00000000-0000-0000-0000-000000000000",
            "sha256:" + "0" * 64,
            spec,
            {},
        )
    return {
        "runtime": "DOCKER_BUILDKIT",
        "status": "BLOCKED_NOT_EXECUTABLE" if blockers else "REVIEW_REQUIRED",
        "blockers": blockers,
        "specification_sha256": content_hash(spec.model_dump(mode="json")),
        "dockerfile_sha256": hashlib.sha256(render_dockerfile(spec)).hexdigest(),
        "registry_reference": reference,
        "local_image_config_id": image_inspect.get("Id"),
        "target_platform": platform.value if platform else None,
        "observed_local_platform": actual_platform,
        "create_argv_template": commands,
        "template_is_executable_authority": False,
        "image_built": False,
        "execution_verified": False,
        "phase6a": "BLOCKED / INCONCLUSIVE",
    }


def edge_targets() -> tuple[dict, ...]:
    """An ARM declaration never manufactures an ARM image or target evidence."""
    return tuple(
        {
            "platform": p.value,
            "image_digest": None,
            "build_verified": False,
            "runtime_verified": False,
            "deployment_authority": "NONE",
        }
        for p in ContainerPlatform
    )


def progress(review: dict) -> str:
    """Presentation only, suitable for the existing conversation/TUI renderer."""
    return (
        f"Porting {review['target_platform'] or 'UNKNOWN'} | {review['runtime']} | "
        f"{review['status']} | build=NOT_EXECUTED | runtime=UNKNOWN"
    )


def inspect_main(values) -> int:
    """Explicit offline CLI: bounded read-only input, no Docker/DB invocation."""
    import json
    from pathlib import Path

    from adaptive_agent_harness.cli import _Parser
    from adaptive_agent_harness.harness._utils import read_regular

    parser = _Parser(prog="aah porting")
    parser.add_argument("operation", choices=("inspect",))
    parser.add_argument("--specification", required=True)
    parser.add_argument("--image-evidence", required=True)
    parser.add_argument("--daemon-evidence", required=True)
    parser.add_argument("--buildkit-declared-available", action="store_true")
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(values)

        def read(value):
            path = Path(value).absolute()
            body, _ = read_regular(path.parent, path.name, 1024**2)
            return json.loads(body)

        spec = ContainerHarnessSpecification.model_validate(read(args.specification))
        result = edge_review(
            spec,
            image_inspect=read(args.image_evidence),
            daemon_info=read(args.daemon_evidence),
            buildkit_available=args.buildkit_declared_available,
        )
        result["evidence_scope"] = "SUPPLIED_OFFLINE_OBSERVATIONS_REVALIDATE_BEFORE_EXECUTION"
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else progress(result))
        return 0
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        print("PORTING_REVIEW_INVALID")
        return 2


def live_progress(database) -> dict:
    """Read-only checkpoint; stored progress never attests current liveness."""
    from adaptive_agent_harness.contracts.dev_test import DevDockerLedger
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    with SQLiteHarnessStateStore(database, read_only=True) as store:
        state = store.load()
    if not isinstance(state, DevDockerLedger):
        raise ValueError("DOCKER_DEV_TEST_DATABASE_REQUIRED")
    return {
        "runtime": "DOCKER_BUILDKIT",
        "recorded_stage": state.latest_stage,
        "stage_scope": "LAST_OPERATION_ONLY_NOT_WORKFLOW_OUTCOME",
        "recorded_worker": state.latest_worker,
        "recorded_metrics_worker": state.latest_metric_worker,
        "metrics_scope": "LAST_GUEST_RECEIPT_NOT_LATEST_OPERATION",
        "recorded_cpu_seconds": state.latest_cpu_seconds,
        "recorded_rss_swap_bytes": state.latest_rss_swap_bytes,
        "reserved_operations": len(state.reservations),
        "completed_receipts": sum(e.kind == "RESPONSE" for e in state.reports.audit),
        "current_liveness": "UNKNOWN",
        "execution_authority": False,
    }
