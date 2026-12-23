"""Bounded local Engine telemetry protocol, without connecting to any socket."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from adaptive_agent_harness.runtime.managed import ManagedDockerCLI


@pytest.mark.parametrize(
    "payload,expected",
    [
        (
            {
                "cpu_stats": {"cpu_usage": {"total_usage": 1500000000}},
                "memory_stats": {"max_usage": 8192},
            },
            (1.5, 8192),
        ),
        ({"cpu_stats": {}, "memory_stats": {"usage": 8192}}, (None, None)),
    ],
)
def test_measurement_units_and_unknown(monkeypatch, payload, expected):
    observed = {}

    class Socket:
        def settimeout(self, value):
            observed["timeout"] = value

        def connect(self, path):
            observed["socket"] = path

        def close(self):
            observed["closed_socket"] = True

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path):
            observed["request"] = (method, path)

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda limit: json.dumps(payload).encode())

        def close(self):
            observed["closed_connection"] = True

    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.managed.socket.socket", lambda *args: Socket()
    )
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.managed.http.client.HTTPConnection", Connection
    )
    runtime = ManagedDockerCLI(None)  # Only the read-only measurement method is under test.
    name = f"aah-{uuid4()}"
    assert runtime.measure(name) == expected
    assert observed["request"] == ("GET", f"/containers/{name}/stats?stream=false&one-shot=true")
    assert observed["socket"] == "/var/run/docker.sock"
    assert observed["closed_socket"] and observed["closed_connection"]


def test_measurement_path_injection_rejected():
    with pytest.raises(ValueError, match="CONTAINER_NAME"):
        ManagedDockerCLI(None).measure("../../images/json")
