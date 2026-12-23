"""Read-only SOC reporting port and inert Mock. Never imports or starts SOC."""

from typing import Protocol

from adaptive_agent_harness.contracts.security_report import SOCObservation


class SOCObservationUnavailable(RuntimeError):
    """Sanitized boundary error; raw SOC exception messages are not report content."""


class SOCObservationSource(Protocol):
    """Future authenticated transport implements this port outside the engine.

    There is deliberately no start/advance/approve/execute method. SOCRuntime.start
    starts an investigation workflow, not an OS process or reporting service.
    """

    def observe(self) -> SOCObservation: ...


class UnavailableSOCAdapter:
    """An unconfigured read-only source, never a simulated or invented report."""

    read_only = True

    def observe(self) -> SOCObservation:
        raise SOCObservationUnavailable("SOC_PROVIDER_NOT_CONFIGURED")


class MockSOCAdapter:
    """Fixed, simulated input; no timers, real tools, model calls or network."""

    def __init__(self, observation: SOCObservation | None = None) -> None:
        self._observation = None
        if observation is not None:
            checked = SOCObservation.model_validate_json(observation.model_dump_json())
            if checked.report.execution_evidence != "SIMULATED":
                raise ValueError("MOCK_REQUIRES_SIMULATED_PROVENANCE")
            self._observation = checked

    def observe(self) -> SOCObservation:
        if self._observation is None:
            raise SOCObservationUnavailable("MOCK_REPORT_GENERATION_FAILED")
        return self._observation
