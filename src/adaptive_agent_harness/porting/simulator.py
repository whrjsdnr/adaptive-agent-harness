"""Porting Manager adapter boundary. All operations are optional and capability-gated."""

from pathlib import Path

from pydantic import JsonValue

from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
from adaptive_agent_harness.contracts.simulator import (
    SimulatorCapability,
    SimulatorOperation,
    SimulatorResponse,
)
from adaptive_agent_harness.contracts.user_world import (
    CameraBridgeBinding,
    GazeboWorldCapabilities,
    UserWorldHarnessPlan,
    UserWorldInspection,
)
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy


class SimulatorAdapter:
    def __init__(self, capability: SimulatorCapability):
        self.capability = SimulatorCapability.model_validate_json(capability.model_dump_json())

    def invoke(
        self, operation: SimulatorOperation, payload: dict[str, JsonValue] | None = None
    ) -> SimulatorResponse:
        operation = SimulatorOperation(operation)
        if operation == SimulatorOperation.LOAD_WORLD:
            return SimulatorResponse(
                operation=operation, status="ERROR", error_code="WORLD_APPROVAL_REQUIRED"
            )
        supported = self.capability.support(operation)
        if supported.value is None:
            return SimulatorResponse(
                operation=operation, status="UNKNOWN", error_code="CAPABILITY_UNKNOWN"
            )
        if supported.value is False:
            return SimulatorResponse(
                operation=operation, status="UNSUPPORTED", error_code="OPERATION_UNSUPPORTED"
            )
        return self._perform(operation, payload or {})

    def _perform(
        self, operation: SimulatorOperation, payload: dict[str, JsonValue]
    ) -> SimulatorResponse:
        return SimulatorResponse(
            operation=operation, status="UNSUPPORTED", error_code="ADAPTER_NOT_IMPLEMENTED"
        )

    def sensor_adapter(self, requirement, source):
        """Create a read-only conversion port; grants no simulator/device execution."""
        from .sensors import SensorAdapter

        return SensorAdapter(requirement, source)

    def plan_camera_bridge(self, bindings: tuple[CameraBridgeBinding, ...]) -> dict:
        """Expose the existing sensor binding review path without launching ROS."""
        from .user_world import plan_camera_bridge

        return plan_camera_bridge(bindings)

    def camera_runtime_plan(self, root: Path, records: dict, model: str) -> dict:
        from .camera_runtime import inspect_camera_runtime

        return inspect_camera_runtime(root, records, model)

    def vision_input_adapter(
        self,
        root: Path,
        requirement: SensorRequirement,
        source: SensorProvision,
        policy: VisionFilePolicy,
    ):
        from .vision_input import VisionFileInputAdapter

        return VisionFileInputAdapter(root, self.sensor_adapter(requirement, source), policy)

    def connect(self) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.CONNECT)

    def disconnect(self) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.DISCONNECT)

    def reset(self) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.RESET)

    def step(self) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.STEP)

    def observe(self) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.OBSERVE)

    def send_action(self, action: dict[str, JsonValue]) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.SEND_ACTION, action)

    def get_status(self) -> SimulatorResponse:
        return self.invoke(SimulatorOperation.GET_STATUS)

    def inspect_world(
        self,
        project: Path,
        selected_world: str,
        capabilities: GazeboWorldCapabilities | None = None,
    ) -> UserWorldInspection:
        from .user_world import inspect_user_world

        return inspect_user_world(project, selected_world, capabilities)

    def prepare_world(self, project: Path, selected_world: str, **context) -> UserWorldHarnessPlan:
        from .user_world import plan_user_world

        return plan_user_world(project, selected_world, **context)

    def load_user_world(
        self,
        project: Path,
        plan: UserWorldHarnessPlan,
        approval: IntegrationApproval,
    ) -> SimulatorResponse:
        """Only an exact fresh execution scope can reach an adapter's LOAD_WORLD port."""
        from adaptive_agent_harness.contracts.base import content_hash
        from adaptive_agent_harness.contracts.integration import IntegrationAction

        from .user_world import revalidate_user_world

        plan = UserWorldHarnessPlan.model_validate_json(plan.model_dump_json())
        subject = content_hash(plan.model_dump(mode="json"))
        approval.require(IntegrationAction.EXECUTE, subject)
        if plan.status == "BLOCKED":
            raise ValueError("WORLD_PLAN_BLOCKED")
        revalidate_user_world(project, plan.world)
        approval.require(IntegrationAction.EXECUTE, subject)
        supported = self.capability.support(SimulatorOperation.LOAD_WORLD)
        if supported.value is not True:
            return SimulatorResponse(
                operation=SimulatorOperation.LOAD_WORLD,
                status="UNKNOWN" if supported.value is None else "UNSUPPORTED",
                error_code="WORLD_LOAD_CAPABILITY_UNAVAILABLE",
            )
        return self._perform(
            SimulatorOperation.LOAD_WORLD,
            {
                "world_plan": plan.model_dump(mode="json"),
                "world_plan_sha256": subject,
                "resource_root": str(project.absolute() / "maps"),
                "read_only": True,
            },
        )
