"""Exact reviewed product policy comparison, without installing or granting exceptions."""

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.personal_installation import PersonalInstallationPolicy
from adaptive_agent_harness.porting.cli_installation_checks import PRODUCT_INSTALL_PINS

PINNED_RUNTIME = "fa67443527ed9647f760d807e2a38f26340757123e643c4639cf273ed15d5ea7"
PINNED_INSTALLER = "fe60af3d6b1771ecea15fdfd3821959912009e1612b3767a4988f135bc3cdd9d"
PINNED_RUNTIME_MANIFEST = "aadbd252d2929baee421ce8dfbdb757dce713b24477313b62ef4a2e98efaf2c2"
PINNED_LIBRARIES = "4cacf6fe65e9545afcc3fa69886afef847fb2207a518d87b8be8f24833ee89ed"


def validate_personal_review(
    policy: PersonalInstallationPolicy,
    *,
    expected_policy_sha256: str,
    implementation_sha256: str,
    environment_sha256: str,
    output_root: str,
    cli_checks_sha256: str,
) -> tuple[str, ...]:
    """Check externally reviewed scope; return unresolved authority/capability gates.

    Risk references alone are never authenticated approval and cannot switch the
    executor's default namespace policy. Existing installation and Credential gates
    must still validate actual approved contracts and bytes immediately before use.
    """
    p = PersonalInstallationPolicy.model_validate_json(policy.model_dump_json())
    if content_hash(p.model_dump(mode="json")) != expected_policy_sha256:
        raise ValueError("PERSONAL_INSTALL_POLICY_HASH_MISMATCH")
    if p.wheels != PRODUCT_INSTALL_PINS or len(p.wheels) != 7:
        raise ValueError("PERSONAL_INSTALL_WHEEL_SET_MISMATCH")
    if (
        p.runtime_sha256,
        p.installer_sha256,
        p.runtime_manifest_sha256,
        p.libraries_manifest_sha256,
    ) != (PINNED_RUNTIME, PINNED_INSTALLER, PINNED_RUNTIME_MANIFEST, PINNED_LIBRARIES):
        raise ValueError("PERSONAL_INSTALL_RUNTIME_TOOL_MISMATCH")
    if (p.implementation_sha256, p.environment_sha256, p.output_root, p.cli_checks_sha256) != (
        implementation_sha256,
        environment_sha256,
        output_root,
        cli_checks_sha256,
    ):
        raise ValueError("PERSONAL_INSTALL_SCOPE_MISMATCH")
    gates = ["CREDENTIAL_APPROVAL_REQUIRED", "NEW_EXACT_INSTALLATION_APPROVAL_REQUIRED"]
    if p.namespace == "SHARED_RISK_REVIEW_ONLY":
        gates += [
            "SHARED_INSTALL_POLICY_NOT_ACTIVATED",
            "AUTHENTICATED_EXACT_RISK_APPROVAL_REQUIRED",
        ]
    else:
        gates += ["DISTINCT_USER_NAMESPACE_EVIDENCE_REQUIRED"]
    return tuple(gates)
