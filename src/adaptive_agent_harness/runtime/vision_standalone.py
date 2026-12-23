"""Personal Vision session adapter over the existing append-only authority.

No Docker execution or automatic approval. Managed and PX4 reserve paths are unchanged.
"""

import re
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import Field

from adaptive_agent_harness.contracts.base import SHA256, content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.runtime.simulation_development import (
    SimulationDevelopmentAuthority,
    SimulationDevelopmentPolicy,
)


class VisionStandaloneSessionPolicy(SimulationDevelopmentPolicy):
    authority: Literal["EXPLICIT_USER_VISION_STANDALONE"] = "EXPLICIT_USER_VISION_STANDALONE"
    image_id: Literal["sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"] = (
        "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc"
    )
    max_runs: Literal[6] = 6
    max_seconds: Literal[1800] = 1800
    review_sha256: SHA256
    scope_sha256: SHA256


class Arm64VisionStandaloneSessionPolicy(VisionStandaloneSessionPolicy):
    """Separate opt-in authority over the acquired ARM64 Config, same bounded lifecycle."""

    authority: Literal["EXPLICIT_USER_ARM64_QEMU_STANDALONE"] = (
        "EXPLICIT_USER_ARM64_QEMU_STANDALONE"
    )
    image_id: Literal["sha256:ce9a404c2c0138e747a43e6ea022d2f7e670ed868df35d627a663ba7fb940ea9"] = (
        "sha256:ce9a404c2c0138e747a43e6ea022d2f7e670ed868df35d627a663ba7fb940ea9"
    )


class Arm64RootfsSessionPolicy(Arm64VisionStandaloneSessionPolicy):
    """Fresh opt-in policy; never expands an existing session or historical grant."""

    authority: Literal["EXPLICIT_USER_ARM64_ROOTFS_QEMU"] = "EXPLICIT_USER_ARM64_ROOTFS_QEMU"
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    rootfs_manifest_sha256: SHA256
    materialization_plan_sha256: SHA256
    environment_sha256: SHA256 | None = None
    max_runs: Literal[18] = 18
    max_seconds: Literal[28800] = 28800


class Arm64MaterializationSessionPolicy(Arm64RootfsSessionPolicy):
    """Build files only; no image identifier or foreign execution authority."""

    authority: Literal["EXPLICIT_USER_ARM64_MATERIALIZATION_ONLY"] = (
        "EXPLICIT_USER_ARM64_MATERIALIZATION_ONLY"
    )
    image_id: Literal[None] = None
    max_runs: Literal[1] = 1
    max_seconds: Literal[1800] = 1800


def approval_subjects(scope: dict) -> dict:
    return {
        action: content_hash(
            {"operation": scope["protocol"], "action": action, "scope_sha256": content_hash(scope)}
        )
        for action in ("SESSION_OPEN", "INVOKE_TOOL", "EXECUTE_AGENT", "TERMINATE_AGENT")
    }


def require_grants(scope: dict, review_sha256: str, grants: list[dict], *, now=None) -> None:
    now = now or datetime.now(UTC)
    expected = approval_subjects(scope)
    parsed = [IntegrationApproval.model_validate(row) for row in grants]
    if len(parsed) != len(expected):
        raise ValueError("VISION_EXACT_FOUR_GRANTS_REQUIRED")
    for action, subject in expected.items():
        matches = [g for g in parsed if g.action.value == action]
        if (
            len(matches) != 1
            or matches[0].status != "APPROVED"
            or matches[0].subject_sha256 != subject
            or matches[0].review_sha256 != review_sha256
            or matches[0].expires_at <= now
        ):
            raise ValueError("VISION_GRANT_NOT_AUTHORIZED:" + action)


class VisionStandaloneAuthority(SimulationDevelopmentAuthority):
    """Fresh policy only; inherited chain/settlement/complete never reset old ledgers."""

    def __init__(self, path, policy, *, create=False):
        if isinstance(policy, WheelPayloadSessionPolicy) and not isinstance(
            self, WheelPayloadAuthority
        ):
            raise ValueError("WHEEL_PAYLOAD_DEDICATED_AUTHORITY_REQUIRED")
        if isinstance(policy, Arm64RootfsSessionPolicy) and not isinstance(
            self, Arm64RootfsAuthority
        ):
            raise ValueError("ARM64_ROOTFS_DEDICATED_AUTHORITY_REQUIRED")
        super().__init__(path, policy, create=create)

    def _phase_limits(self):
        return {"probe": 3, "agent": 3}

    def _required_phase(self, phase):
        return "probe" if phase == "agent" else None

    def reserve_phase(self, phase: str, *, rationale: str, revision_sha256: str, now=None) -> str:
        now = now or datetime.now(UTC)
        if (
            phase not in self._phase_limits()
            or not re.fullmatch(r"[0-9a-f]{64}", revision_sha256)
            or not rationale.strip()
        ):
            raise ValueError("VISION_PHASE_REVISION_REQUIRED")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if state["pending"] or state["halted"] or state["completed"]:
                raise ValueError("VISION_SESSION_STOPPED_OR_PENDING")
            if not self.policy.created_at <= now < self.policy.expires_at:
                raise ValueError("VISION_SESSION_EXPIRED")
            if (self.policy.expires_at - now).total_seconds() < 180:
                raise ValueError("VISION_TIME_INSUFFICIENT")
            starts = [e for e in state["events"] if e["kind"] == "RESERVE"]
            if (
                sum(e["phase"] == phase for e in starts) >= self._phase_limits()[phase]
                or len(starts) >= self.policy.max_runs
            ):
                raise ValueError("VISION_PHASE_BUDGET_EXHAUSTED")
            required = self._required_phase(phase)
            if required:
                # The accepted Probe must cover this exact implementation revision.
                successful = [
                    e
                    for e in state["events"]
                    if e["kind"] == "RESULT"
                    and e.get("phase") == required
                    and e.get("accepted") is True
                    and e.get("revision_sha256") == revision_sha256
                ]
                if not successful:
                    raise ValueError("VISION_ACCEPTED_" + required.upper() + "_REQUIRED")
            run_id = str(uuid4())
            self._append(
                {
                    "kind": "RESERVE",
                    "phase": phase,
                    "run_id": run_id,
                    "rationale": rationale,
                    "revision_sha256": revision_sha256,
                    "at": now.isoformat(),
                }
            )
            self.db.execute("COMMIT")
            return run_id
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def settle_phase(
        self, run_id: str, receipt_sha256: str, *, accepted: bool, safety_failure=None
    ):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            starts = [e for e in state["events"] if e["kind"] == "RESERVE"]
            if not state["pending"] or not starts or starts[-1]["run_id"] != run_id:
                raise ValueError("VISION_RESULT_NOT_PENDING")
            last = starts[-1]
            if (
                not re.fullmatch(r"[0-9a-f]{64}", receipt_sha256)
                or type(accepted) is not bool
                or (accepted and safety_failure)
            ):
                raise ValueError("VISION_RECEIPT_INVALID")
            self._append(
                {
                    "kind": "RESULT",
                    "phase": last["phase"],
                    "run_id": run_id,
                    "revision_sha256": last["revision_sha256"],
                    "accepted": accepted,
                    "receipt_sha256": receipt_sha256,
                }
            )
            if safety_failure:
                self._append({"kind": "HALT", "reason": safety_failure})
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def reserve_cwd_recovery(
        self,
        *,
        rationale: str,
        revision_sha256: str,
        probe_revision_sha256: str,
        before: bytes,
        after: bytes,
        now=None,
    ):
        """Reuse qualified ABI only for the sole Agent cwd correction inside /work.

        No dependency, image, Mount, version, resource or original Agent change is
        represented by this narrow launch revision. Record both distinct revisions.
        """
        old = b'argv, cwd="/opt/agent", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
        new = b'argv, cwd="/work", stdout=stream, stderr=subprocess.STDOUT, start_new_session=True'
        if (
            before.count(old) != 1
            or before.replace(old, new) != after
            or not re.fullmatch(r"[0-9a-f]{64}", revision_sha256)
            or not re.fullmatch(r"[0-9a-f]{64}", probe_revision_sha256)
            or not rationale.strip()
        ):
            raise ValueError("VISION_CWD_ONLY_REVISION_REQUIRED")
        now = now or datetime.now(UTC)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if state["pending"] or state["halted"] or state["completed"]:
                raise ValueError("VISION_SESSION_STOPPED_OR_PENDING")
            if (
                not self.policy.created_at <= now < self.policy.expires_at
                or (self.policy.expires_at - now).total_seconds() < 180
            ):
                raise ValueError("VISION_SESSION_EXPIRED")
            starts = [e for e in state["events"] if e["kind"] == "RESERVE"]
            if len(starts) >= 6 or sum(e["phase"] == "agent" for e in starts) >= 3:
                raise ValueError("VISION_PHASE_BUDGET_EXHAUSTED")
            probes = [
                e
                for e in state["events"]
                if e["kind"] == "RESULT"
                and e.get("phase") == "probe"
                and e.get("accepted") is True
                and e.get("revision_sha256") == probe_revision_sha256
            ]
            if not probes:
                raise ValueError("VISION_ACCEPTED_PROBE_REQUIRED")
            run_id = str(uuid4())
            self._append(
                {
                    "kind": "RESERVE",
                    "phase": "agent",
                    "run_id": run_id,
                    "revision_sha256": revision_sha256,
                    "abi_revision_sha256": probe_revision_sha256,
                    "abi_receipt_sha256": probes[-1]["receipt_sha256"],
                    "launch_only_revision": "AAH_AGENT_CWD_OPT_AGENT_TO_WORK",
                    "scope_sha256": self.policy.scope_sha256,
                    "rationale": rationale,
                    "at": now.isoformat(),
                }
            )
            self.db.execute("COMMIT")
            return run_id
        except BaseException:
            self.db.execute("ROLLBACK")
            raise


class Arm64RootfsAuthority(VisionStandaloneAuthority):
    """Same append-only ledger, new exact-policy phases and prerequisites."""

    def __init__(self, path, policy, *, create=False):
        if isinstance(policy, Arm64MaterializationSessionPolicy) and not isinstance(
            self, Arm64MaterializationAuthority
        ):
            raise ValueError("ARM64_MATERIALIZATION_ONLY_AUTHORITY_REQUIRED")
        if not isinstance(policy, Arm64RootfsSessionPolicy):
            raise ValueError("ARM64_ROOTFS_EXACT_POLICY_REQUIRED")
        super().__init__(path, policy, create=create)

    def _phase_limits(self):
        return {"rootfs": 3, "probe": 10, "agent": 5}

    def _required_phase(self, phase):
        return {"rootfs": None, "probe": "rootfs", "agent": "probe"}[phase]

    def reserve_cwd_recovery(self, *args, **kwargs):
        raise ValueError("ARM64_ROOTFS_NEW_REVISION_REVIEW_REQUIRED")


class Arm64MaterializationAuthority(Arm64RootfsAuthority):
    def __init__(self, path, policy, *, create=False):
        if not isinstance(policy, Arm64MaterializationSessionPolicy):
            raise ValueError("ARM64_MATERIALIZATION_POLICY_REQUIRED")
        super().__init__(path, policy, create=create)

    def _phase_limits(self):
        return {"rootfs": 1}

    def _required_phase(self, phase):
        return None


class WheelPayloadSessionPolicy(VisionStandaloneSessionPolicy):
    """One inert x86/Python Wheel tree, with no image or Agent execution authority."""

    authority: Literal["EXPLICIT_USER_INERT_WHEEL_PAYLOAD"] = "EXPLICIT_USER_INERT_WHEEL_PAYLOAD"
    image_id: Literal[None] = None
    max_runs: Literal[1] = 1
    max_seconds: Literal[1800] = 1800
    materialization_plan_sha256: SHA256
    environment_sha256: SHA256


class WheelPayloadAuthority(VisionStandaloneAuthority):
    def __init__(self, path, policy, *, create=False):
        if not isinstance(policy, WheelPayloadSessionPolicy):
            raise ValueError("WHEEL_PAYLOAD_EXACT_POLICY_REQUIRED")
        super().__init__(path, policy, create=create)

    def _phase_limits(self):
        return {"materialization": 1}

    def _required_phase(self, phase):
        return None

    def reserve_cwd_recovery(self, *args, **kwargs):
        raise ValueError("WHEEL_PAYLOAD_NOT_AN_AGENT_AUTHORITY")
