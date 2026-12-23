"""Explicit identity-bound Docker observation/termination after a host restart.

Never build/create/start/exec or infer Agent quality. Same-UID host/Docker-daemon
compromise is outside these local hash/label checks; no network authentication claim.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import (
    IntegrationAction,
    IntegrationApproval,
    OnboardedAgent,
    StoredIntegratedRun,
)
from adaptive_agent_harness.contracts.runtime_recovery import RuntimeObservation
from adaptive_agent_harness.runtime.docker import DockerCLI, RuntimeFailure
from adaptive_agent_harness.runtime.managed import ManagedDockerCLI, implementation_hash


class DockerReconnection:
    def __init__(
        self,
        row: StoredIntegratedRun,
        record: OnboardedAgent,
        *,
        binary: str = "/usr/bin/docker",
        termination_approval: IntegrationApproval | None = None,
    ) -> None:
        self.row, self.record = row, record
        self.grant = termination_approval
        self.runtime = ManagedDockerCLI(row.execution.runtime_approval, binary=binary)
        self.name = f"aah-{row.execution.context.run_id}"
        self.container_id = row.container_id
        self.last_inspection = None

    def start(self) -> None:
        raise ValueError("RECOVERY_RESTART_FORBIDDEN")

    def _tool_and_daemon(self):
        permit = self.row.execution.runtime_approval
        if (
            implementation_hash() != permit.implementation_sha256
            or hashlib.sha256(Path(self.runtime.binary).read_bytes()).hexdigest()
            != permit.docker_sha256
        ):
            raise ValueError("RECOVERY_IMPLEMENTATION_OR_TOOL_CHANGED")
        # Metadata inspection is not renewed execution authority. In particular an
        # expired old execution ticket can never be used to start another process.
        info = DockerCLI.preflight(self.runtime)
        if (
            not self.row.daemon_id
            or info.get("ID") != self.row.daemon_id
            or info.get("CgroupVersion") != "2"
        ):
            raise ValueError("RECOVERY_DAEMON_CHANGED_OR_UNKNOWN")

    def present(self) -> bool:
        self._tool_and_daemon()
        if not self.row.container_id and self.row.recovery is None:
            raise ValueError("RECOVERY_CONTAINER_ID_UNKNOWN")
        raw = (
            self.runtime.command(
                ["ps", "-aq", "--no-trunc", "--filter", f"name=^/{self.name}$"], cwd=Path("/")
            )
            .stdout.decode()
            .split()
        )
        if not raw:
            return False
        if len(raw) != 1 or (self.container_id and raw != [self.container_id]):
            raise ValueError("RECOVERY_CONTAINER_ID_CHANGED")
        self.container_id = raw[0]
        return True

    def observe(self) -> dict | None:
        if not self.present():
            return None  # Absence alone is never success or an exit code.
        data = self.runtime.inspect(self.container_id)
        context = self.row.execution.context
        expected = {
            "aah.context": context.digest,
            "aah.package": context.package_sha256,
            "aah.specification": context.harness_specification_sha256,
        }
        if self.row.recovery:
            expected.update(self.row.recovery.identity.labels)
        if (
            data.get("Id") != self.container_id
            or data.get("Image") != self.row.image_id
            or any(
                data.get("Config", {}).get("Labels", {}).get(k) != v for k, v in expected.items()
            )
        ):
            raise ValueError("RECOVERY_PROCESS_BINDING_MISMATCH")
        self.runtime.verify_policy(self.container_id, self.record.specification)
        self.last_inspection = data
        return data["State"]

    def health(self) -> str:
        try:
            state = self.observe()
            return "RUNNING" if state and state.get("Running") is True else "UNKNOWN"
        except (ValueError, OSError, RuntimeError, RuntimeFailure, KeyError, TypeError):
            return "UNKNOWN"

    def stop(self) -> bool:
        if self.grant is None:
            return False
        self.grant.require(IntegrationAction.TERMINATE, self.row.execution.subject_sha256)
        state = self.observe()
        if state and state.get("Running") is True:
            self.runtime.stop(self.container_id)
            state = self.observe()
        if (
            not state
            or state.get("Running") is not False
            or state.get("Status") != "exited"
            or type(state.get("ExitCode")) is not int
            or type(state.get("OOMKilled")) is not bool
            or not self._timestamp(state.get("StartedAt"))
            or not self._timestamp(state.get("FinishedAt"))
            or self._timestamp(state["FinishedAt"]) < self._timestamp(state["StartedAt"])
        ):
            return False
        # Removal is restricted to this recorded container. Never rm --force by an
        # unverified arbitrary name, and do not remove a tag pointing to another image.
        if state is not None:
            self.runtime.command(["rm", "--volumes", self.container_id], cwd=Path("/"))
        if self.present():
            return False
        tag = f"adaptive-baseline:{self.row.execution.context.run_id}"
        image = (
            self.runtime.command(["image", "ls", "--no-trunc", "-q", tag], cwd=Path("/"))
            .stdout.decode()
            .split()
        )
        if image and image != [self.row.image_id]:
            raise ValueError("RECOVERY_IMAGE_TAG_CHANGED")
        self.runtime.remove_image(tag)
        return True

    @staticmethod
    def _timestamp(value):
        try:
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return result if result.year > 1970 and result.tzinfo else None
        except (ValueError, TypeError, AttributeError):
            return None

    def reconcile_observation(self) -> RuntimeObservation:
        """Read-only: missing/failed queries never authorize resource release."""
        now = datetime.now(UTC)
        try:
            state = self.observe()
            if state is None:
                return RuntimeObservation(
                    decision="UNKNOWN", reason="CONTAINER_NOT_FOUND", observed_at=now
                )
            started = self._timestamp(state.get("StartedAt"))
            finished = self._timestamp(state.get("FinishedAt"))
            decision = "UNKNOWN"
            if (
                state.get("Running") is True
                and state.get("Status") == "running"
                and type(state.get("Pid")) is int
                and state["Pid"] > 0
                and started
            ):
                decision = "REATTACHABLE"
            elif (
                state.get("Running") is False
                and state.get("Status") == "exited"
                and started
                and finished
                and finished >= started
                and type(state.get("ExitCode")) is int
                and type(state.get("OOMKilled")) is bool
            ):
                decision = "TERMINATED_CONFIRMED"
            # Store only selected identity/state, never Env, command output or secrets.
            evidence = {
                "container": self.container_id,
                "image": self.row.image_id,
                "identity": self.row.recovery.identity.digest if self.row.recovery else None,
                "started": started.isoformat() if started else None,
                "finished": finished.isoformat() if finished else None,
                "running": state.get("Running"),
                "status": state.get("Status"),
                "exit_code": state.get("ExitCode"),
                "oom": state.get("OOMKilled"),
            }
            return RuntimeObservation(
                decision=decision,
                reason="IDENTITY_BOUND_DOCKER_OBSERVATION",
                observed_at=now,
                container_id=self.container_id,
                image_id=self.row.image_id,
                started_at=started,
                finished_at=finished,
                exit_code=state.get("ExitCode") if type(state.get("ExitCode")) is int else None,
                oom_killed=state.get("OOMKilled") if type(state.get("OOMKilled")) is bool else None,
                evidence_sha256=content_hash(evidence),
            )
        except (ValueError, OSError, RuntimeError, RuntimeFailure, KeyError, TypeError) as error:
            reason = str(error)
            conflict = reason in (
                "RECOVERY_PROCESS_BINDING_MISMATCH",
                "RECOVERY_CONTAINER_ID_CHANGED",
            )
            unauthorized = (
                getattr(error, "code", None) == "POLICY_MISMATCH"
                or reason == "RECOVERY_IMPLEMENTATION_OR_TOOL_CHANGED"
            )
            return RuntimeObservation(
                decision="CONFLICT" if conflict else "UNAUTHORIZED" if unauthorized else "UNKNOWN",
                reason="IDENTITY_CONFLICT" if conflict else "OBSERVATION_FAILED",
                observed_at=now,
            )

    def orphan_candidates(self, known_ids: set[str]) -> tuple[dict, ...]:
        """Bounded inventory only. Labels are claims, not authority to attach/delete."""
        self._tool_and_daemon()
        ids = (
            self.runtime.command(
                ["ps", "-aq", "--no-trunc", "--filter", "label=aah.owner=integrated-platform-v1"],
                cwd=Path("/"),
            )
            .stdout.decode()
            .split()
        )
        if len(ids) > 256:
            raise ValueError("ORPHAN_INVENTORY_LIMIT")
        result = []
        deadline = monotonic() + 30
        for identifier in ids:
            if monotonic() >= deadline:
                raise ValueError("ORPHAN_INVENTORY_TIMEOUT")
            if identifier in known_ids:
                continue
            data = self.runtime.inspect(identifier)
            labels = data.get("Config", {}).get("Labels", {})
            result.append(
                {
                    "status": "ORPHAN_SUSPECTED",
                    "container_id": identifier,
                    "image_id": data.get("Image"),
                    "ownership_sha256": content_hash(
                        {k: v for k, v in labels.items() if k.startswith("aah.")}
                    ),
                    "resource_occupancy": "UNKNOWN",
                    "automatic_cleanup": False,
                }
            )
        return tuple(result)
