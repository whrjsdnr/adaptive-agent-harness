"""Camera-only DEV_TEST reservation adapter over the existing append-only authority."""

import re
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from adaptive_agent_harness.runtime.vision_standalone import (
    VisionStandaloneAuthority,
    VisionStandaloneSessionPolicy,
)


class CameraLiveSessionPolicy(VisionStandaloneSessionPolicy):
    authority: Literal["EXPLICIT_USER_CAMERA_E2E"] = "EXPLICIT_USER_CAMERA_E2E"
    max_runs: Literal[3] = 3
    container_seconds: Literal[240] = 240


class CameraSingleSessionPolicy(CameraLiveSessionPolicy):
    """Fresh exact single-attempt review; never migrate an old ledger."""

    max_runs: Literal[1] = 1


class CameraGoalSessionPolicy(CameraLiveSessionPolicy):
    """New exact6hour/15attempt personal review only; no old budget migration."""

    max_runs: Literal[15] = 15
    max_seconds: Literal[21600] = 21600


class CameraContinuationSessionPolicy(CameraGoalSessionPolicy):
    """Fresh authority after a scope stop, capped at the13remaining overall attempts."""

    max_runs: Literal[13] = 13


def camera_session_policy_type(scope):
    budget = scope.get("session_seconds"), scope.get("camera_attempts")
    if budget == (1800, 3):
        return CameraLiveSessionPolicy
    if budget == (1800, 1):
        return CameraSingleSessionPolicy
    if budget == (21600, 15) and scope.get("goal_delegation") == "CAMERA_E2E_6H_15_V1":
        return CameraGoalSessionPolicy
    if (
        budget == (21600, 13)
        and scope.get("goal_delegation") == "CAMERA_E2E_6H_CONTINUATION_13_V1"
        and scope.get("prior_used_attempts") == 2
        and scope.get("goal_deadline")
    ):
        return CameraContinuationSessionPolicy
    raise ValueError("CAMERA_EXACT_SESSION_BUDGET_REQUIRED")


class CameraLiveAuthority(VisionStandaloneAuthority):
    def reserve_camera(self, *, rationale: str, revision_sha256: str, now=None):
        now = now or datetime.now(UTC)
        if type(self.policy) not in (
            CameraLiveSessionPolicy,
            CameraSingleSessionPolicy,
            CameraGoalSessionPolicy,
            CameraContinuationSessionPolicy,
        ):
            raise ValueError("CAMERA_POLICY_TYPE_REQUIRED")
        if not rationale.strip() or not re.fullmatch(r"[0-9a-f]{64}", revision_sha256):
            raise ValueError("CAMERA_REVISION_REQUIRED")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            state = self.snapshot()
            if (
                state["halted"]
                or state["pending"]
                or state["completed"]
                or state["used"] >= self.policy.max_runs
            ):
                raise ValueError("CAMERA_SESSION_STOPPED_OR_EXHAUSTED")
            if (
                not self.policy.created_at <= now < self.policy.expires_at
                or (self.policy.expires_at - now).total_seconds() < 240
            ):
                raise ValueError("CAMERA_SESSION_EXPIRED")
            run_id = str(uuid4())
            self._append(
                {
                    "kind": "RESERVE",
                    "phase": "camera",
                    "run_id": run_id,
                    "revision_sha256": revision_sha256,
                    "rationale": rationale,
                    "at": now.isoformat(),
                    "scope_sha256": self.policy.scope_sha256,
                }
            )
            self.db.execute("COMMIT")
            return run_id
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
