"""Read-only installation blocker analysis; never invokes a process or grants authority."""

import hashlib
import math
import zipfile
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from adaptive_agent_harness.contracts.base import Fact, content_hash
from adaptive_agent_harness.contracts.environment import EnvironmentSpecification
from adaptive_agent_harness.contracts.installation import (
    OfflineInstallationPlan,
    StartupDiagnosticBinding,
)
from adaptive_agent_harness.contracts.installation_review import (
    CredentialApprovalCandidate,
    InstallationBatch,
    InstallationCapacity,
    InstallationWheelReview,
    PthApplicationCandidate,
)
from adaptive_agent_harness.contracts.wheel_policy import CredentialContentReview
from adaptive_agent_harness.data.local import regular_file

from .dependencies import audit_wheel, validate_wheel_closure
from .wheel_policy import credential_matches, credential_scanner_hash, environment_policy_hash


class InstallationReviewPlanner:
    def credential_candidate(
        self,
        spec: EnvironmentSpecification,
        review: CredentialContentReview,
        *,
        wheel_root: Path,
        installation_context_sha256: str,
    ) -> CredentialApprovalCandidate:
        """Recheck exact bytes and scanner, but issue no CredentialContentApproval."""
        wheel = next(
            (
                w
                for w in spec.dependencies.wheels
                if canonicalize_name(w.name) == canonicalize_name(review.distribution)
            ),
            None,
        )
        if wheel is None or wheel.sha256 != review.wheel_sha256 or wheel.version != review.version:
            raise ValueError("CREDENTIAL_WHEEL_BINDING_CHANGED")
        if review.classification != "FALSE_POSITIVE":
            raise ValueError("CREDENTIAL_REVIEW_IS_NOT_A_CONFIRMED_FALSE_POSITIVE")
        with regular_file(wheel_root, wheel.filename) as stream:
            if (
                hashlib.file_digest(stream, "sha256").hexdigest() != wheel.sha256
                or stream.seek(0, 2) != wheel.size_bytes
            ):
                raise ValueError("CREDENTIAL_WHEEL_INTEGRITY_CHANGED")
            stream.seek(0)
            with zipfile.ZipFile(stream) as z:
                if z.getinfo(review.member).file_size > 16 * 1024**2:
                    raise ValueError("CREDENTIAL_MEMBER_SIZE_LIMIT")
                body = z.read(review.member)
        actual = credential_matches(body)
        if (
            hashlib.sha256(body).hexdigest() != review.member_sha256
            or review.scanner_sha256 != credential_scanner_hash()
            or [m.model_dump(exclude={"created_at"}) for m in actual]
            != [m.model_dump(exclude={"created_at"}) for m in review.matches]
        ):
            raise ValueError("CREDENTIAL_MEMBER_RULE_OR_SCANNER_CHANGED")
        return CredentialApprovalCandidate(
            review=review,
            review_sha256=content_hash(review.model_dump(mode="json")),
            environment_sha256=environment_policy_hash(spec),
            installation_context_sha256=installation_context_sha256,
        )

    def pth_candidate(
        self,
        plan: OfflineInstallationPlan,
        diagnostic: StartupDiagnosticBinding,
        *,
        installation_context_sha256: str,
    ) -> PthApplicationCandidate:
        # Verify every historical evidence file, not just an untrusted PASS string.
        from .wheel_policy import bind_startup_diagnostic

        def evidence(digest):
            candidates = [Path(p) for p, sha in diagnostic.evidence_files.items() if sha == digest]
            if len(candidates) != 1:
                raise ValueError("PTH_EVIDENCE_REFERENCE_AMBIGUOUS")
            return candidates[0]

        from adaptive_agent_harness.harness._utils import read_regular

        plan = OfflineInstallationPlan.model_validate_json(plan.model_dump_json())
        for path, digest in diagnostic.evidence_files.items():
            p = Path(path)
            raw, _ = read_regular(p.parent, p.name, 256 * 1024**2)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("PTH_HISTORICAL_EVIDENCE_CHANGED")
        bound = bind_startup_diagnostic(
            evidence(diagnostic.review_sha256),
            evidence(diagnostic.receipt_sha256),
            evidence(diagnostic.report_sha256),
            review_sha256=diagnostic.review_sha256,
            receipt_sha256=diagnostic.receipt_sha256,
            report_sha256=diagnostic.report_sha256,
        )
        if content_hash(bound.model_dump(mode="json")) != content_hash(
            diagnostic.model_dump(mode="json")
        ):
            raise ValueError("PTH_DIAGNOSTIC_BINDING_CHANGED")
        matching = (
            plan.runtime_manifest_sha256 == diagnostic.runtime_manifest_sha256
            and plan.libraries_manifest_sha256 == diagnostic.libraries_manifest_sha256
            and plan.sandbox.image_id == diagnostic.image_id
            and plan.specification.python_version == diagnostic.python_version
            and any(
                w.sha256 == diagnostic.wheel_sha256 for w in plan.specification.dependencies.wheels
            )
        )
        differences = (
            "Past hook directory /input differs from final venv site-packages",
            "Final distribution set and environment fingerprint differ",
            "Explicit site.addsitedir is not natural installed-environment startup",
            "Past CPU/RAM/locale/observer scope does not authorize new installation limits",
            "Shared User Namespace needs new exact-scope acceptance",
            "CPython audit observations do not cover all native syscalls",
        )
        return PthApplicationCandidate(
            diagnostic=diagnostic,
            matching_input_hashes=matching,
            proposed_environment_sha256=environment_policy_hash(plan.specification),
            proposed_installation_context_sha256=installation_context_sha256,
            context_differences=differences,
        )

    def wheels(
        self,
        spec: EnvironmentSpecification,
        roots: dict[str, Path],
    ) -> tuple[
        tuple[InstallationWheelReview, ...], str, tuple[str, ...], dict[str, tuple[str, ...]]
    ]:
        reviews, distributions, blockers = [], [], []
        for w in spec.dependencies.wheels:
            if w.filename not in roots:
                raise ValueError("INSTALL_REVIEW_WHEEL_MISSING")
            root = roots[w.filename].absolute()
            audit = audit_wheel(root, w.filename, expected=w, max_bytes=spec.max_wheel_bytes)
            distributions.append(audit.distribution)
            if not any(str(t) in spec.compatible_tags for t in parse_wheel_filename(w.filename)[3]):
                blockers.append("WHEEL_TAG_INCOMPATIBLE:" + w.name)
            if audit.distribution.requires_python and Version(
                spec.python_version
            ) not in SpecifierSet(audit.distribution.requires_python):
                blockers.append("WHEEL_PYTHON_INCOMPATIBLE:" + w.name)
            with regular_file(root, w.filename) as stream, zipfile.ZipFile(stream) as z:
                metadata = [
                    n
                    for n in z.namelist()
                    if len(Path(n).parts) == 2 and n.endswith(".dist-info/WHEEL")
                ]
                wheel_hash = hashlib.sha256(z.read(metadata[0])).hexdigest()
                layouts = tuple(
                    n
                    for n in z.namelist()
                    if not n.endswith("/")
                    and (".data/" in n or n.endswith(".dist-info/entry_points.txt"))
                )
                unpacked = sum(e.file_size for e in z.infolist())
            reviews.append(
                InstallationWheelReview(
                    wheel=w,
                    archive_path=str(root / w.filename),
                    declared_unpacked_bytes=unpacked,
                    wheel_metadata_sha256=wheel_hash,
                    active_dependencies=(),
                    startup_members=tuple(h.path for h in audit.startup_hooks),
                    layout_members_requiring_review=layouts,
                )
            )
        status, reasons, graph = validate_wheel_closure(
            spec.dependencies, tuple(distributions), python_version=spec.python_version
        )
        reviews = [
            r.model_copy(update={"active_dependencies": graph[canonicalize_name(r.wheel.name)]})
            for r in reviews
        ]
        return tuple(reviews), status, tuple(sorted(set(blockers) | set(reasons))), graph

    def batches(
        self,
        plan: OfflineInstallationPlan,
        wheels: tuple[InstallationWheelReview, ...],
        graph: dict[str, tuple[str, ...]],
    ) -> tuple[InstallationBatch, ...]:
        """Hook distributions and their reverse closure form the last dependency-closed unit."""
        by_name = {canonicalize_name(w.wheel.name): w for w in wheels}
        if (
            {(w.wheel.filename, w.wheel.sha256) for w in wheels}
            != {(w.filename, w.sha256) for w in plan.specification.dependencies.wheels}
            or len(by_name) != len(wheels)
            or graph != {n: w.active_dependencies for n, w in by_name.items()}
        ):
            raise ValueError("BATCH_GRAPH_OR_WHEEL_EVIDENCE_MISMATCH")
        if set(graph) != set(by_name) or any(set(deps) - set(graph) for deps in graph.values()):
            raise ValueError("BATCH_DEPENDENCY_GRAPH_NOT_CLOSED")
        late = {n for n, w in by_name.items() if w.startup_members}
        while True:
            expanded = late | {n for n, deps in graph.items() if set(deps) & late}
            if expanded == late:
                break
            late = expanded
        groups = [set(graph) - late, late]
        prefix, batches = set(), []
        for group in groups:
            if not group:
                continue
            ordered, remaining = [], set(group)
            while remaining:
                ready = sorted(n for n in remaining if not (set(graph[n]) & remaining))
                if not ready:
                    ready = sorted(
                        remaining
                    )  # Cycles share one invocation; this is not a filesystem transaction.
                ordered.extend(ready)
                remaining.difference_update(ready)
            if any(set(graph[n]) - (prefix | group) for n in group):
                raise ValueError("BATCH_DEPENDENCY_PREFIX_NOT_CLOSED")
            lock = "".join(
                f"{n}=={by_name[n].wheel.version} --hash=sha256:{by_name[n].wheel.sha256}\n"
                for n in ordered
            )
            index = len(batches) + 1
            argv = list(plan.commands[1].argv)
            argv[-1] = str(Path(plan.candidate_root) / "readonly" / f"batch-{index}.lock")
            batches.append(
                InstallationBatch(
                    index=index, names=tuple(ordered), requirements_lock=lock, argv=tuple(argv)
                )
            )
            prefix.update(group)
        if prefix != set(by_name):
            raise ValueError("INSTALL_BATCH_OMISSION")
        return tuple(batches)

    def capacity(
        self,
        wheels: tuple[InstallationWheelReview, ...],
        *,
        fixture_scaffold_bytes: Fact[int],
        original_output_bytes: int,
    ) -> InstallationCapacity:
        from adaptive_agent_harness.contracts.base import Knowledge

        unpacked = sum(w.declared_unpacked_bytes for w in wheels)
        scaffold = (
            fixture_scaffold_bytes.value if fixture_scaffold_bytes.status == Knowledge.KNOWN else 0
        )
        # Explicit estimates, not observed SOC use or a guaranteed upper bound.
        scratch = unpacked
        margin = max(256 * 1024**2, math.ceil((2 * unpacked + scaffold) / 4))
        minimum = max(1, 2 * unpacked + scaffold + margin)
        proposed = math.ceil(minimum / 1024**3) * 1024**3
        return InstallationCapacity(
            wheel_archive_bytes=sum(w.wheel.size_bytes for w in wheels),
            wheel_declared_unpacked_bytes=unpacked,
            fixture_scaffold_bytes=fixture_scaffold_bytes,
            temporary_allowance_bytes=scratch,
            safety_margin_bytes=margin,
            estimated_minimum_output_bytes=minimum,
            proposed_tmpfs_bytes=proposed,
            minimum_installer_ram_budget_bytes=2 * proposed,
            original_output_sufficient=original_output_bytes >= minimum,
            estimation_policy="One extra unpacked-copy allowance plus max(256MiB,25 percent) margin; Fixture scaffold is not SOC installed size. Unknown scaffold contributes no measured bound.",
        )
