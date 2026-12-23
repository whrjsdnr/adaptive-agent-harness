"""Local policy checks. No downloader, startup execution, or implicit exceptions."""

import ast
import hashlib
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from packaging.utils import canonicalize_name

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import WheelArtifact
from adaptive_agent_harness.contracts.wheel_policy import (
    AcquiredDistributionEvidence,
    CredentialContentApproval,
    CredentialContentReview,
    CredentialMatch,
    PthAnalysis,
    PthExceptionApproval,
    PthStartupValidation,
)
from adaptive_agent_harness.data.local import regular_file

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.environment import EnvironmentSpecification
    from adaptive_agent_harness.contracts.installation import StartupDiagnosticBinding


def environment_policy_hash(spec: "EnvironmentSpecification") -> str:
    """Approval records are excluded to avoid circular hashes; legacy hashes remain stable."""
    return content_hash(
        spec.model_dump(
            mode="json",
            exclude={
                "pth_exceptions",
                "pth_startup_validations",
                "credential_reviews",
                "credential_approvals",
            },
        )
    )


def credential_scanner_hash() -> str:
    from adaptive_agent_harness.contracts import harness

    return hashlib.sha256(
        Path(__file__).read_bytes() + Path(harness.__file__).read_bytes()
    ).hexdigest()


def credential_matches(body: bytes) -> tuple[CredentialMatch, ...]:
    """Read-only rule evidence. Existing content rejection remains the decision gate."""
    from adaptive_agent_harness.contracts.harness import _credential_patterns

    text = body.decode("utf-8", errors="replace")
    return tuple(
        CredentialMatch(
            rule_id=f"credential-pattern-{number}",
            start=m.start(),
            end=m.end(),
            line=text.count("\n", 0, m.start()) + 1,
            matched_sha256=hashlib.sha256(m.group().encode()).hexdigest(),
        )
        for number, pattern in enumerate(_credential_patterns())
        for m in re.finditer(pattern, text)
    )


def authorize_packaging_content(
    path: str,
    body: bytes,
    *,
    name: str,
    version: str,
    wheel_sha256: str,
    runtime_sha256: str | None,
    reviews: tuple[CredentialContentReview, ...] = (),
    approvals: tuple[CredentialContentApproval, ...] = (),
) -> None:
    from adaptive_agent_harness.contracts.harness import reject_packaging_content

    try:
        reject_packaging_content(path, body)
        return
    except ValueError:
        if not reviews and not approvals:
            # Preserve the legacy rejection and diagnostic when no exception was supplied.
            raise
    reviews = tuple(
        CredentialContentReview.model_validate_json(r.model_dump_json()) for r in reviews
    )
    approvals = tuple(
        CredentialContentApproval.model_validate_json(a.model_dump_json()) for a in approvals
    )
    actual = credential_matches(body)
    matching = [
        r
        for r in reviews
        if canonicalize_name(r.distribution) == canonicalize_name(name)
        and r.version == version
        and r.wheel_sha256 == wheel_sha256
        and r.member == path
        and r.member_sha256 == hashlib.sha256(body).hexdigest()
        and r.scanner_sha256 == credential_scanner_hash()
        and r.classification == "FALSE_POSITIVE"
        and [m.model_dump(exclude={"created_at"}) for m in r.matches]
        == [m.model_dump(exclude={"created_at"}) for m in actual]
    ]
    if len(matching) != 1 or not actual or runtime_sha256 is None:
        raise ValueError("EXACT_CREDENTIAL_CONTENT_REVIEW_REQUIRED")
    review_hash = content_hash(matching[0].model_dump(mode="json"))
    authorized = [
        a
        for a in approvals
        if a.review_sha256 == review_hash
        and a.environment_sha256 == runtime_sha256
        and a.decision == "APPROVE"
        and a.expires_at > datetime.now(UTC)
    ]
    if len(authorized) != 1:
        raise ValueError("EXACT_CREDENTIAL_CONTENT_APPROVAL_REQUIRED")


def bind_startup_diagnostic(
    review_path: Path,
    receipt_path: Path,
    report_path: Path,
    *,
    review_sha256: str,
    receipt_sha256: str,
    report_sha256: str,
) -> "StartupDiagnosticBinding":
    """Bind historical measured evidence; never grant an exception to another runtime."""
    from adaptive_agent_harness.contracts.installation import StartupDiagnosticBinding
    from adaptive_agent_harness.harness._utils import read_regular

    files = {}

    def load(path, digest):
        body, _ = read_regular(path.parent.absolute(), path.name, 2 * 1024**2)
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("STARTUP_EVIDENCE_HASH_MISMATCH")
        files[str(path.absolute())] = digest
        return json.loads(body)

    review = load(review_path, review_sha256)
    receipt = load(receipt_path, receipt_sha256)
    report = load(report_path, report_sha256)
    required_probes = {
        "python31214",
        "all_runtime_file_hashes",
        "all_system_library_hashes",
        "loaded_files_pinned",
        "readonly_mounts",
        "nonroot",
        "pids16",
        "ram512MiB",
        "cpu1",
        "no_caps",
        "nnp",
        "seccomp",
        "pid_distinct",
        "net_distinct",
        "mnt_distinct",
        "ipc_distinct",
    }
    if (
        receipt.get("approved_review_sha256") != review_sha256
        or receipt.get("status") != "PASS_LIMITED_EXPLICIT_PTH_DIAGNOSTIC"
        or receipt.get("runtime_sha256") != review["runtime_sha256"]
        or receipt.get("image_requested") != review["image_id"]
        or not all(
            receipt.get(k)
            for k in [
                "cleanup_verified",
                "private_staging_removed",
                "all_original_hashes_unchanged",
                "budgets_met",
                "hook_completed",
                "isolation_verified",
            ]
        )
        or not report.get("passed")
        or not report.get("isolation_verified")
        or not report.get("probe")
        or not required_probes.issubset(report["probe"])
        or not all(report["probe"].values())
        or report.get("python") != "3.12.14"
        or report.get("meta_path_added") != ["_distutils_hack.DistutilsMetaFinder"]
        or report.get("meta_path_removed")
        or report.get("hook_module_path") != "/input/_distutils_hack/__init__.py"
    ):
        raise ValueError("STARTUP_EVIDENCE_BINDING_MISMATCH")
    state = receipt.get("container_exit_state", {})
    if state.get("Running") or state.get("ExitCode") != 0 or state.get("OOMKilled"):
        raise ValueError("STARTUP_EXIT_NOT_SUCCESSFUL")
    effect = report.get("audit_counts", {})
    if any(
        effect.get(k, True)
        for k in [
            "filesystem_write_attempts",
            "process_attempts",
            "network_attempts",
            "audit_overflow",
        ]
    ):
        raise ValueError("STARTUP_EFFECT_NOT_APPROVED")
    manifest_path = Path(review["runtime_manifest"])
    manifest_hash = review["preflight_artifact_hashes"][str(manifest_path)]
    load(manifest_path, manifest_hash)
    libraries_path = Path(review["libraries_manifest"])
    libraries_hash = review["preflight_artifact_hashes"][str(libraries_path)]
    load(libraries_path, libraries_hash)
    sandbox_path = Path(review["build_sandbox_specification"])
    load(sandbox_path, review["preflight_artifact_hashes"][str(sandbox_path)])
    hook_manifest_path = Path(review["driver_inputs"]["expected.json"]["source"])
    expected = load(hook_manifest_path, review["driver_inputs"]["expected.json"]["sha256"])
    if (
        expected["wheel_sha256"] != review["wheel"]["sha256"]
        or expected["input_files"] != review["input_files"]
        or expected["runtime_manifest_sha256"] != manifest_hash
        or expected["libraries_manifest_sha256"] != libraries_hash
        or expected["observer_sha256"] != review["driver_inputs"]["observer.py"]["sha256"]
    ):
        raise ValueError("STARTUP_WHEEL_HOOK_BINDING_MISMATCH")
    for item in review["driver_inputs"].values():
        path = Path(item["source"])
        body, _ = read_regular(path.parent, path.name, 2 * 1024**2)
        if len(body) != item["size_bytes"] or hashlib.sha256(body).hexdigest() != item["sha256"]:
            raise ValueError("STARTUP_DRIVER_EVIDENCE_CHANGED")
        files[str(path)] = item["sha256"]
    wheel = review["wheel"]
    with regular_file(Path(wheel["source"]).parent, Path(wheel["source"]).name) as stream:
        if (
            hashlib.file_digest(stream, "sha256").hexdigest() != wheel["sha256"]
            or stream.tell() != wheel["size_bytes"]
        ):
            raise ValueError("STARTUP_WHEEL_CHANGED")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            if any(
                hashlib.sha256(archive.read(n)).hexdigest() != h
                for n, h in review["input_files"].items()
            ):
                raise ValueError("STARTUP_HOOK_CHANGED")
    files[wheel["source"]] = wheel["sha256"]
    userns = report.get("user_namespace")
    if userns not in {"OBSERVED_DISTINCT", "UNSUPPORTED_SHARED_WITH_HOST"} or (
        userns == "UNSUPPORTED_SHARED_WITH_HOST"
        and review["policy"]["require_distinct_user_namespace"]
    ):
        raise ValueError("STARTUP_USER_NAMESPACE_SCOPE_MISMATCH")
    return StartupDiagnosticBinding(
        review_sha256=review_sha256,
        receipt_sha256=receipt_sha256,
        report_sha256=report_sha256,
        runtime_sha256=review["runtime_sha256"],
        runtime_manifest_sha256=manifest_hash,
        libraries_manifest_sha256=libraries_hash,
        wheel_sha256=wheel["sha256"],
        pth_sha256=review["input_files"]["distutils-precedence.pth"],
        image_id=review["image_id"],
        evidence_files=files,
        user_namespace="SHARED" if userns == "UNSUPPORTED_SHARED_WITH_HOST" else "DISTINCT",
    )


def validate_distribution_request(
    wheel: WheelArtifact, url: str, *, method: str = "GET", redirects: int = 0
) -> None:
    """Validate a proposed request, never perform it. Legacy pins remain supported."""
    wheel = WheelArtifact.model_validate_json(wheel.model_dump_json())
    if method != "GET" or redirects != 0 or not wheel.source_url or url != wheel.source_url:
        raise ValueError("EXACT_DISTRIBUTION_REQUEST_REQUIRED")
    if wheel.source_evidence is not None and wheel.source_approval is None:
        raise ValueError("ACQUISITION_EVIDENCE_IS_NOT_NEW_NETWORK_AUTHORITY")
    if wheel.source_approval and wheel.source_approval.expires_at <= datetime.now(UTC):
        raise ValueError("DISTRIBUTION_SOURCE_APPROVAL_EXPIRED")


def validate_cached_provenance(wheel: WheelArtifact) -> None:
    wheel = WheelArtifact.model_validate_json(wheel.model_dump_json())
    if wheel.source_evidence is None and wheel.source_url:
        validate_distribution_request(wheel, wheel.source_url)


def bind_acquired_distribution(
    root: Path,
    wheel: WheelArtifact,
    *,
    review_path: Path,
    review_sha256: str,
    receipt_path: Path,
    receipt_sha256: str,
) -> WheelArtifact:
    """Bind completed, explicitly reviewed acquisition evidence to local bytes only."""
    from adaptive_agent_harness.harness._utils import read_regular

    from .dependencies import inspect_wheel

    def load(path, expected):
        raw, _ = read_regular(path.parent.absolute(), path.name, 2 * 1024**2)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("ACQUISITION_EVIDENCE_CHANGED")
        return json.loads(raw)

    review = load(review_path, review_sha256)
    receipt = load(receipt_path, receipt_sha256)
    if (
        receipt.get("approval_sha256") != review_sha256
        or not receipt.get("approval_unchanged")
        or receipt.get("redirects_followed") != 0
    ):
        raise ValueError("ACQUISITION_APPROVAL_BINDING_MISMATCH")
    requests = [r for r in review["requests"] if r["output_name"] == wheel.filename]
    records = [
        r
        for r in receipt["records"]
        if r.get("filename") == wheel.filename and r.get("state") == "VERIFIED"
    ]
    if len(requests) != 1 or len(records) != 1:
        raise ValueError("VERIFIED_ACQUISITION_REQUIRED")
    request, record = requests[0], records[0]
    if (
        request["expected_sha256"] != wheel.sha256
        or request["expected_body_bytes"] != wheel.size_bytes
        or request["expected_metadata_sha256"] != wheel.metadata_sha256
        or record["sha256"] != wheel.sha256
        or record["body_bytes"] != wheel.size_bytes
        or record["url"] != request["url"]
        or record["validation"]["metadata_sha256"] != wheel.metadata_sha256
    ):
        raise ValueError("ACQUISITION_PIN_MISMATCH")
    from packaging.utils import parse_wheel_filename

    evidence = AcquiredDistributionEvidence(
        url=request["url"],
        filename=wheel.filename,
        size_bytes=wheel.size_bytes,
        sha256=wheel.sha256,
        metadata_sha256=wheel.metadata_sha256,
        tags=tuple(sorted(map(str, parse_wheel_filename(wheel.filename)[3]))),
        review_sha256=review_sha256,
        receipt_sha256=receipt_sha256,
    )
    bound = WheelArtifact.model_validate(
        {**wheel.model_dump(), "source_url": evidence.url, "source_evidence": evidence}
    )
    return inspect_wheel(root, wheel.filename, expected=bound).artifact


def analyze_pth(path: str, body: bytes) -> PthAnalysis:
    if len(body) > 65536:
        raise ValueError("PTH_SIZE_LIMIT")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("PTH_ENCODING_UNKNOWN") from None
    code, paths, errors = [], [], []
    unsafe = False
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith(("import ", "import\t")):
            code.append(number)
            try:
                ast.parse(line)
            except (SyntaxError, ValueError):
                errors.append(number)
        else:
            paths.append(number)
            value = line.rstrip()
            p = PurePosixPath(value)
            unsafe |= p.is_absolute() or ".." in p.parts or "\\" in value or ":" in value
    return PthAnalysis(
        path=path,
        sha256=hashlib.sha256(body).hexdigest(),
        size_bytes=len(body),
        executable_lines=tuple(code),
        path_lines=tuple(paths),
        syntax_errors=tuple(errors),
        unsafe_paths=unsafe,
        contains_code=bool(code),
        effect="EXECUTABLE_STARTUP_CODE" if code else "PATH_CONFIGURATION" if paths else "EMPTY",
    )


def authorize_pth(
    analyses: tuple[PthAnalysis, ...],
    *,
    name: str,
    version: str,
    wheel_sha256: str,
    approvals: tuple[PthExceptionApproval, ...] = (),
    validations: tuple[PthStartupValidation, ...] = (),
    runtime_sha256: str | None = None,
) -> None:
    approvals = tuple(
        PthExceptionApproval.model_validate_json(a.model_dump_json()) for a in approvals
    )
    validations = tuple(
        PthStartupValidation.model_validate_json(v.model_dump_json()) for v in validations
    )
    for analysis in analyses:
        if analysis.unsafe_paths or analysis.syntax_errors:
            raise ValueError("PTH_UNSAFE_OR_UNKNOWN")
        matching = [
            a
            for a in approvals
            if canonicalize_name(a.distribution) == canonicalize_name(name)
            and a.version == version
            and a.wheel_sha256 == wheel_sha256
            and a.path == analysis.path
            and a.pth_sha256 == analysis.sha256
            and a.analysis_sha256 == content_hash(analysis.model_dump(mode="json"))
            and a.runtime_sha256 == runtime_sha256
        ]
        if len(matching) != 1 or matching[0].decision != "APPROVE":
            raise ValueError("WHEEL_EXTERNAL_PATH_OR_STARTUP_HOOK")
        approval = matching[0]
        if approval.expires_at <= datetime.now(UTC):
            raise ValueError("PTH_APPROVAL_EXPIRED")
        evidence = [
            v
            for v in validations
            if v.approval_id == approval.approval_id
            and v.wheel_sha256 == wheel_sha256
            and v.pth_sha256 == analysis.sha256
            and v.runtime_sha256 == runtime_sha256
        ]
        if len(evidence) != 1 or evidence[0].status != "PASS":
            raise ValueError("PTH_STARTUP_VALIDATION_REQUIRED")


def analyze_wheel_pth(root: Path, wheel: WheelArtifact) -> tuple[PthAnalysis, ...]:
    """Audit pinned bytes without authorizing their installation or executing code."""
    wheel = WheelArtifact.model_validate_json(wheel.model_dump_json())
    with regular_file(root.absolute(), wheel.filename) as stream:
        before = hashlib.file_digest(stream, "sha256").hexdigest()
        if stream.tell() != wheel.size_bytes or before != wheel.sha256:
            raise ValueError("WHEEL_HASH_OR_SIZE_MISMATCH")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > 100000:
                raise ValueError("WHEEL_EXPANSION_LIMIT")
            results = []
            for entry in entries:
                if entry.filename.lower().endswith(".pth"):
                    if entry.file_size > 65536:
                        raise ValueError("PTH_SIZE_LIMIT")
                    with archive.open(entry) as item:
                        results.append(analyze_pth(entry.filename, item.read(65537)))
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != before:
            raise ValueError("WHEEL_CHANGED_DURING_INSPECTION")
    return tuple(results)


def classify_credential_contexts(body, path):
    """Only locations/hashes; never print matched credentials or approve an example."""
    import ast

    docs = []
    if path.endswith(".py"):
        try:
            for node in ast.walk(ast.parse(body)):
                if (
                    isinstance(
                        node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    )
                    and node.body
                ):
                    first = node.body[0]
                    if (
                        isinstance(first, ast.Expr)
                        and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)
                    ):
                        docs.append((first.lineno, first.end_lineno))
        except (SyntaxError, UnicodeError):
            pass
    return [
        {
            **m.model_dump(mode="json"),
            "context": "DOCSTRING"
            if any(a <= m.line <= b for a, b in docs)
            else "CODE_OR_OTHER_TEXT",
            "approval": "NOT_GRANTED",
        }
        for m in credential_matches(body)
    ]


class InertPayloadContentGate:
    """Exact operator-approved retention only; never an installation/Loader exception."""

    def __init__(self, contract: dict, approval, *, review_sha256: str):
        from adaptive_agent_harness.contracts.integration import (
            IntegrationAction,
            IntegrationApproval,
        )

        grant = IntegrationApproval.model_validate(approval)
        grant.require(IntegrationAction.TOOL, content_hash(contract))
        if (
            grant.review_sha256 != review_sha256
            or contract.get("protocol") != "EXACT_INERT_PAYLOAD_CONTENT_V1"
            or contract.get("runtime_authorized") is not False
            or contract.get("scanner_sha256") != credential_scanner_hash()
            or len(contract.get("files", [])) > 256
        ):
            raise ValueError("INERT_CONTENT_APPROVAL_SCOPE")
        self.contract = contract
        self.grant = grant
        self.rows = {}
        for row in contract["files"]:
            key = (row["wheel_sha256"], row["path"])
            if key in self.rows or row["classification"] not in {
                "PUBLIC_CA_BUNDLE",
                "DOCUMENTATION_EXAMPLE",
                "UPSTREAM_SOURCE_LITERAL",
                "PUBLIC_BINARY_RESOURCE",
                "UPSTREAM_NATIVE_BINARY",
            }:
                raise ValueError("INERT_CONTENT_FILE_SCOPE")
            self.rows[key] = row

    def require_plan(self, plan: dict):
        if (
            self.contract["plan_sha256"] != plan["plan_sha256"]
            or self.contract["environment_sha256"] != plan["environment_sha256"]
        ):
            raise ValueError("INERT_CONTENT_PLAN_CHANGED")

    def authorize(self, row: dict, artifact: dict, body: bytes):
        from adaptive_agent_harness.contracts.integration import IntegrationAction

        self.grant.require(IntegrationAction.TOOL, content_hash(self.contract))
        pin = self.rows.get((artifact["sha256"], row["path"]))
        if (
            pin is None
            or canonicalize_name(pin["package"]) != canonicalize_name(artifact["name"])
            or pin["version"] != artifact["version"]
            or pin["sha256"] != row["sha256"]
            or len(body) != pin["bytes"]
            or len(body) != row["bytes"]
            or hashlib.sha256(body).hexdigest() != pin["sha256"]
            or pin["source_mode"] != row["source_mode"]
        ):
            raise ValueError("INERT_CONTENT_FILE_CHANGED")
        if pin["classification"] == "PUBLIC_CA_BUNDLE":
            from adaptive_agent_harness.porting.public_certificate import inspect_pem_structure

            proof = inspect_pem_structure(body)
            if proof["certificate_blocks"] != pin["certificate_blocks"]:
                raise ValueError("INERT_CONTENT_PEM_BLOCKS_CHANGED")
        return {"retention_approved": True, "runtime_authorized": False}
