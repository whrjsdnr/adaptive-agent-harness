"""Read-only evidence projections over original stores; links grant no execution authority."""

import hashlib
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.campaign import (
    AdaptationCampaignState,
    AgentBinding,
    HarnessCandidate,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.user_incubation import _artifact, _mutate, load_project
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

PREFIX = "linked-platform-evidence-"
ROLES = {
    "campaign_manifest",
    "harness_specification",
    "agent_binding",
    "runtime_result",
    "gazebo_report",
    "io_adaptation",
    "camera_review",
}


def campaign_selections(project: Path) -> tuple[dict, ...]:
    """Recheck existing Evaluator selections for this Agent; never compose a new winner."""
    from adaptive_agent_harness.orchestration.adaptation_campaign import pin_campaign_selection

    linked_platform_evidence(project)
    state = load_project(project)
    if state.agent is None:
        raise ValueError("TUI_REGISTERED_AGENT_REQUIRED")
    names = [n for n in state.artifacts if n.startswith(PREFIX)]
    if not names:
        return ()
    reference = read_pin(Path(state.workspace_root) / names[-1], state.artifacts[names[-1]])
    ref = reference["references"].get("campaign_manifest")
    if ref is None:
        return ()
    manifest_path = Path(ref["path"])
    manifest = read_pin(manifest_path, ref["sha256"])
    pairs = []
    for row in manifest["files"]:
        if not row["path"].endswith("/campaign.sqlite"):
            continue
        path = manifest_path.parent / row["path"]
        raw, _ = read_regular(path.parent, path.name, 32 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError("TUI_CAMPAIGN_DATABASE_CHANGED")
        with SQLiteHarnessStateStore(path, read_only=True) as store:
            campaign = store.load()
        for cycle in campaign.cycles:
            if (
                cycle.baseline.binding.agent_source_sha256
                == state.agent.analysis.source.content_sha256
                and cycle.decision.get("disposition") == "ADOPT_OFFLINE"
            ):
                pairs.append(pin_campaign_selection(cycle))
    return tuple(pairs)


def read_pin(path: Path, digest: str) -> dict:
    raw, _ = read_regular(path.parent, path.name, 32 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("TUI_LINKED_EVIDENCE_CHANGED")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("TUI_LINKED_DOCUMENT_OBJECT_REQUIRED")
    return value


def link_platform_evidence(project: Path, references: dict) -> None:
    state = load_project(project)
    if not references or set(references) - ROLES:
        raise ValueError("TUI_LINKED_EVIDENCE_ROLE")
    if ("harness_specification" in references) != ("agent_binding" in references):
        raise ValueError("TUI_LINKED_HARNESS_BINDING_PAIR_REQUIRED")
    for ref in references.values():
        path = Path(ref["path"])
        if (
            not path.is_absolute()
            or ".." in path.parts
            or not path.is_relative_to(Path(state.project_root) / "artifacts")
        ):
            raise ValueError("TUI_LINKED_EVIDENCE_PRIVATE_ROOT")
        no_symlink_ancestors(path)
        read_pin(path, ref["sha256"])
    reference = {
        "protocol": "AAH_READ_ONLY_PLATFORM_EVIDENCE_V1",
        "references": references,
        "execution_authority": False,
    }
    _mutate(
        project,
        "LINK_READ_ONLY_PLATFORM_EVIDENCE",
        lambda s: _artifact(s, PREFIX + uuid4().hex + ".json", reference),
    )


def linked_platform_evidence(project: Path) -> dict:
    state = load_project(project)
    names = [n for n in state.artifacts if n.startswith(PREFIX)]
    if not names:
        return {}
    reference = read_pin(Path(state.workspace_root) / names[-1], state.artifacts[names[-1]])
    if (
        reference.get("protocol") != "AAH_READ_ONLY_PLATFORM_EVIDENCE_V1"
        or reference.get("execution_authority") is not False
        or set(reference["references"]) - ROLES
    ):
        raise ValueError("TUI_LINKED_REFERENCE_SCOPE")
    pins = []
    for role, ref in sorted(reference["references"].items()):
        path = Path(ref["path"])
        if not path.is_absolute() or not path.is_relative_to(
            Path(state.project_root) / "artifacts"
        ):
            raise ValueError("TUI_LINKED_EVIDENCE_PRIVATE_ROOT")
        no_symlink_ancestors(path)
        info = path.stat()
        pins.append(
            (role, str(path), ref["sha256"], info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        )
        if role == "campaign_manifest":
            manifest = read_pin(path, ref["sha256"])
            if manifest.get("scope") != "OFFLINE_ONLY" or len(manifest["files"]) > 256:
                raise ValueError("TUI_CAMPAIGN_MANIFEST_SCOPE_OR_LIMIT")
            for row in manifest["files"]:
                if row["path"].endswith("/campaign.sqlite"):
                    relative = Path(row["path"])
                    if relative.is_absolute() or ".." in relative.parts:
                        raise ValueError("TUI_CAMPAIGN_MANIFEST_PATH")
                    db = path.parent / relative
                    no_symlink_ancestors(db)
                    wal = Path(str(db) + "-wal")
                    if wal.exists() and wal.stat().st_size:
                        raise ValueError("TUI_CAMPAIGN_UNCHECKPOINTED_WRITER")
                    info = db.stat()
                    pins.append(
                        (
                            "campaign_db",
                            str(db),
                            row["sha256"],
                            info.st_size,
                            info.st_mtime_ns,
                            info.st_ctime_ns,
                        )
                    )
    source = state.agent.analysis.source.content_sha256 if state.agent else None
    return deepcopy(_project(tuple(pins), source))


@lru_cache(maxsize=16)
def _project(pins: tuple, source: str | None) -> dict:
    result = {"scope": "STORED_READ_ONLY_EVIDENCE_NOT_LIVE", "execution_authority": False}
    documents = {}
    all_cycles, seen = [], set()
    for role, name, digest, *_ in pins:
        path = Path(name)
        if role != "campaign_db":
            documents[role] = read_pin(path, digest)
            continue
        raw, _ = read_regular(path.parent, path.name, 32 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("TUI_CAMPAIGN_DATABASE_CHANGED")
        with SQLiteHarnessStateStore(path, read_only=True) as store:
            campaign = store.load()
        if not isinstance(campaign, AdaptationCampaignState) or len(campaign.cycles) != len(
            campaign.reports.audit
        ):
            raise ValueError("TUI_CAMPAIGN_CHECKPOINT_REQUIRED")
        for cycle, event in zip(campaign.cycles, campaign.reports.audit, strict=True):
            if event.subject_sha256 != content_hash(cycle.model_dump(mode="json")) or (
                cycle.cycle_id in seen
            ):
                raise ValueError("TUI_CAMPAIGN_AUDIT_OR_DUPLICATE")
            seen.add(cycle.cycle_id)
            all_cycles.append(cycle)
    if all_cycles:
        result["adaptation"] = {
            "cycles": len(all_cycles),
            "candidates": sum(len(c.candidates) for c in all_cycles),
            "adopted_offline": sum(
                c.decision["disposition"] == "ADOPT_OFFLINE" for c in all_cycles
            ),
            "hold": sum(c.decision["disposition"] == "HOLD" for c in all_cycles),
            "selected_agent_cycles": sum(
                c.baseline.binding.agent_source_sha256 == source for c in all_cycles
            ),
            "sources": len({c.baseline.binding.agent_source_sha256 for c in all_cycles}),
            "scope": "OFFLINE_FIXTURE_NOT_AGENT_EXECUTION",
            "cycles_detail": [
                {
                    "id": c.cycle_id,
                    "problem": c.problem.kind,
                    "decision": c.decision["disposition"],
                    "source_sha256": c.baseline.binding.agent_source_sha256,
                }
                for c in all_cycles
            ],
        }
    if "harness_specification" in documents:
        spec_document = documents["harness_specification"]
        binding_document = documents["agent_binding"]
        spec = ContainerHarnessSpecification.model_validate(
            spec_document.get("specification", spec_document)
        )
        binding = AgentBinding.model_validate(binding_document.get("binding", binding_document))
        HarnessCandidate(specification=spec, binding=binding)
        if source is not None and source != spec.agent_source_sha256:
            raise ValueError("TUI_LINKED_HARNESS_SOURCE_OR_BINDING_CHANGED")
        result["harness"] = {
            "status": "ARCHIVED_STATIC_SPEC_REVIEW_REQUIRED_NOT_ACTIVE_HARNESS",
            "source_sha256": spec.agent_source_sha256,
            "specification_sha256": binding.specification_sha256,
            "argv": spec.argv,
            "binding": binding.model_dump(mode="json"),
        }
    if "io_adaptation" in documents:
        doc = documents["io_adaptation"]
        from adaptive_agent_harness.contracts.campaign import AdaptationCycle
        from adaptive_agent_harness.contracts.io_adaptation import IOAdaptationInput

        cycle = AdaptationCycle.model_validate(doc["cycle"])
        context = IOAdaptationInput.model_validate(doc["input"])
        if (
            doc.get("protocol") != "IO_ADAPTATION_PROPOSAL_V1"
            or doc.get("execution_authority") is not False
            or cycle.baseline.binding.agent_source_sha256 != source
            or context.agent_source_sha256 != source
            or context.target_hardware_sha256 != cycle.baseline.binding.hardware_sha256
            or cycle.problem.evidence_sha256 != content_hash(context.model_dump(mode="json"))
        ):
            raise ValueError("TUI_IO_EVIDENCE_BINDING")
        result["io_adaptation"] = {
            "scope": "OFFLINE_NOT_MATERIALIZED",
            "storage": context.profile.model_dump(),
            "storage_fingerprint": context.profile.fingerprint,
            "hardware_fingerprint": cycle.baseline.binding.hardware_sha256,
            "baseline": cycle.baseline.model_dump(mode="json"),
            "candidate_count": len(cycle.candidates),
            "decision": cycle.decision,
            "candidates": [
                {
                    "id": o.candidate_sha256,
                    "settings": o.diagnostics["strategy"],
                    "gates": o.gates,
                    "metrics": o.metrics,
                    "replay": o.diagnostics["replay"],
                    "diff": c.diff_from(cycle.baseline),
                }
                for c, o in zip(cycle.candidates, cycle.observations[1:], strict=True)
            ],
            "runtime_ready": False,
            "approval": "NEW_EXACT_REVIEW_REQUIRED",
        }
    for role in ("runtime_result", "gazebo_report"):
        if role in documents:
            result[role] = documents[role]
    if "camera_review" in documents:
        from adaptive_agent_harness.contracts.vision_input import camera_file_agent

        review = documents["camera_review"]
        scope = review["scope"]
        profile = camera_file_agent(scope)
        if (
            scope.get("protocol") != "CAMERA_VISION_E2E_DEV_TEST_V1"
            or profile is None
            or profile.binding.agent_source_sha256 != source
        ):
            raise ValueError("TUI_CAMERA_REVIEW_SOURCE_BINDING")
        result["camera_review"] = {
            "path": next(row[1] for row in pins if row[0] == "camera_review"),
            "sha256": next(row[2] for row in pins if row[0] == "camera_review"),
            "status": review["status"],
            "harness_id": scope["harness_id"],
            "argv": list(profile.binding.argv),
            "sample_indices": list(profile.sample_indices),
            "world": "default",
            "model": "x500_mono_cam",
            "expires_at": scope["expires_at"],
            "execution_authority": False,
            "runtime_verified": False,
            "blockers": review.get("blocking_gates", []),
        }
    return result
