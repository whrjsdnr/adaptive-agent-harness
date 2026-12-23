"""Reviewed R4 and 9F-A product content authorities. No dynamic trust registration or Agent grants."""

import hashlib
from datetime import UTC, datetime
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import read_regular

SOURCE_INVENTORY = "a5971afa9d2ee9e9e4028bb9dc95dd1a94d84f7239ca66c54c426b1a7d14d1bf"
BACKENDS = {
    "hatchling-1.27.0-py3-none-any.whl": "d3a2f3567c4f926ea39849cdf924c7e99e6686c9c8e288ae1037c8fa2a5d937b",
    "packaging-26.3-py3-none-any.whl": "d7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c",
    "pathspec-0.12.1-py3-none-any.whl": "a0d503e138a4c123b27490a4f7beda6a01c6f288df0e4a8b79c7eb0dc7b4cc08",
    "pluggy-1.6.0-py3-none-any.whl": "e920276dd6813095e9377c0bc5566d94c932c33b27a3e3945d8389c374dd4746",
    "trove_classifiers-2026.9.21.13-py3-none-any.whl": "8b1ff4f9c191b1040b71c37f1e445ab99732911e3cd91de52838453a854d7a17",
}
POLICY = {
    "operation": "TRUSTED_PRODUCT_BUILD",
    "baseline": SOURCE_INVENTORY,
    "backends": BACKENDS,
    "require_separate_user_namespace": False,
    "risk": "Shared host user namespace; kernel isolation is not a complete security guarantee",
    "runtime_authority": False,
    "runs": 1,
    "python": "3.12.15",
    "cpu": 1,
    "ram": 536870912,
    "pids": 16,
    "timeout": 180,
}
POLICY_HASH = content_hash(POLICY)


# Separate reviewed release; legacy POLICY and SOURCE_INVENTORY remain unchanged.
RELEASE_INVENTORY = "e6d17c7c5672aaeb3e4617d88345044744642b169c1a49be99c361d67d0e1a57"
RELEASE_OUTPUT = "/home/geonug/kdt-linux/adaptive-agent-harness/artifacts/phase9f-b-release-20261019/build-results"
RELEASE_IMAGE = "sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1"
RELEASE_POLICY = {
    **POLICY,
    "baseline": RELEASE_INVENTORY,
    "release": "9F-A-135-files",
    "source_manifest_sha256": "8dfcdefa64f4624dd0ef2a7bce004e3bab66107cddbb276dd8884ef62ae245ee",
    "output_root": RELEASE_OUTPUT,
    "image_id": RELEASE_IMAGE,
    "file_count": 135,
}
RELEASE_POLICY_HASH = content_hash(RELEASE_POLICY)


def validate_product(build, sandbox) -> str:
    r = build.request
    inventory = content_hash(r.source.files)
    release = inventory == RELEASE_INVENTORY
    if (
        r.source.name != "adaptive-agent-harness"
        or r.source.version != "0.1.0.dev0"
        or len(r.source.files) != (135 if release else 122)
        or inventory not in (SOURCE_INVENTORY, RELEASE_INVENTORY)
        or r.backend_identifier != "hatchling.build"
        or {w.filename: w.sha256 for w in (r.backend, *r.backend_dependencies)} != BACKENDS
    ):
        raise ValueError("UNREVIEWED_PRODUCT_INPUT")
    if (
        sandbox.python_version != "3.12.15"
        or r.target.python_version != "3.12.15"
        or sandbox.cpu_cores != 1
        or sandbox.ram_bytes != 536870912
        or sandbox.pids != 16
        or sandbox.timeout_seconds > 180
    ):
        raise ValueError("PRODUCT_BUILD_POLICY_MISMATCH")
    if release and (
        r.output_root != RELEASE_OUTPUT
        or sandbox.image_id != RELEASE_IMAGE
        or sandbox.timeout_seconds != 180
        or sandbox.output_bytes != 134217728
        or sandbox.cpu_seconds != 60
        or sandbox.address_space_bytes != 536870912
    ):
        raise ValueError("PRODUCT_RELEASE_SCOPE_MISMATCH")
    return RELEASE_POLICY_HASH if release else POLICY_HASH


def validate_authority(plan, approval):
    from .secure_build import execution_implementation_hash

    expected_policy = validate_product(plan.build, plan.sandbox)
    if (
        plan.product_policy_sha256 != expected_policy
        or plan.runtime_implementation_sha256 != execution_implementation_hash()
        or approval is None
        or approval.expires_at <= datetime.now(UTC)
        or approval.plan_sha256 != content_hash(plan.model_dump(mode="json"))
    ):
        raise ValueError("PRODUCT_BUILD_APPROVAL_MISMATCH")


def validate_staged_source(plan, root: Path):
    files = plan.build.request.source.files
    actual = {str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir()}
    if actual != set(files):
        raise ValueError("PRODUCT_STAGING_INVENTORY_MISMATCH")
    for name, digest in files.items():
        data, _ = read_regular(
            root, name, plan.build.request.budget.max_source_bytes, reject_hardlinks=True
        )
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("PRODUCT_STAGING_HASH_MISMATCH")
