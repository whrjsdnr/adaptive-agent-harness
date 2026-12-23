"""Bounded HTTP observations and trial diagnostics; no network or credentials."""

import json
import ssl
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
from tests.unit.test_openai_responses import response
from tests.unit.test_personal_llm_trial import scope as trial_scope

from adaptive_agent_harness.llm import personal_trial as trial
from adaptive_agent_harness.llm.providers import HTTPTransport

scope = trial_scope

SECRET = "sensitive-fixture-not-for-receipt"


class Reply(BytesIO):
    status = 200

    def __init__(self, body):
        super().__init__(body)
        self.fp = SimpleNamespace(
            raw=SimpleNamespace(_sock=SimpleNamespace(settimeout=lambda _: None))
        )


def opener(monkeypatch, reply):
    attempts = []

    class Opener:
        def open(self, *args, **kwargs):
            attempts.append(1)
            if isinstance(reply, Exception):
                raise reply
            return reply

    monkeypatch.setattr("adaptive_agent_harness.llm.providers.build_opener", lambda *a: Opener())
    return attempts


@pytest.mark.parametrize(
    "status,code,category",
    [
        (400, "invalid_parameter", "REQUEST_VALIDATION_FAILED"),
        (401, "invalid_api_key", "AUTHENTICATION_FAILED"),
        (403, "permission_denied", "PERMISSION_DENIED"),
        (404, "model_not_found", "MODEL_NOT_AVAILABLE"),
        (404, "other", "UNKNOWN_FAILURE"),
        (429, "rate_limit_exceeded", "RATE_LIMITED"),
        (429, "insufficient_quota", "INSUFFICIENT_QUOTA"),
        (500, "server_error", "UNKNOWN_FAILURE"),
    ],
)
def test_http_errors(scope, monkeypatch, status, code, category):
    raw = json.dumps({"error": {"code": code, "message": SECRET}, "account": SECRET}).encode()
    error = HTTPError("https://example.invalid", status, SECRET, {"X-Secret": SECRET}, BytesIO(raw))
    attempts = opener(monkeypatch, error)
    result = trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1]
    assert result["status"] == "FAILED"
    assert result["failure_stage"] == "HTTP_RESPONSE_ERROR"
    assert result["http_status"] == status
    assert result["transmission_attempted"] and result["response_received"]
    assert result["error_category"] == category
    assert result["http_observation"]["response_bytes"] == len(raw)
    assert result["http_observation"]["elapsed_seconds"] >= 0
    assert SECRET not in json.dumps(result)
    assert result["estimated_token_cost_usd"] is None
    with pytest.raises(FileExistsError):
        trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1]


@pytest.mark.parametrize(
    "failure,category",
    [
        (URLError(ssl.SSLError(SECRET)), "TLS_ERROR"),
        (ssl.SSLError(SECRET), "TLS_ERROR"),
        (URLError(SECRET), "UNKNOWN_FAILURE"),
        (TimeoutError(SECRET), "TRANSPORT_TIMEOUT"),
        (URLError(TimeoutError(SECRET)), "TRANSPORT_TIMEOUT"),
        (AttributeError(SECRET), "UNKNOWN_FAILURE"),
    ],
)
def test_transport_failure(scope, monkeypatch, failure, category):
    attempts = opener(monkeypatch, failure)
    result = trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1]
    assert result["transmission_attempted"] is True
    assert result["response_received"] is False and result["http_status"] is None
    assert result["error_category"] == category
    assert SECRET not in json.dumps(result)


@pytest.mark.parametrize(
    "case,stage,category",
    [
        ("normal", None, None),
        ("json", "JSON_PARSE", "RESPONSE_SCHEMA_INVALID"),
        ("schema", "RESPONSE_SCHEMA_VALIDATION", "RESPONSE_SCHEMA_INVALID"),
        ("incomplete", "RESPONSE_SCHEMA_VALIDATION", "RESPONSE_INCOMPLETE"),
        ("tokens", "TOKEN_COST_VALIDATION", "TOKEN_BUDGET_EXCEEDED"),
        ("missing_usage", "TOKEN_COST_VALIDATION", "UNKNOWN_FAILURE"),
        ("output", "OUTPUT_VALIDATION", "OUTPUT_VALIDATION_FAILED"),
    ],
)
def test_response_stages(scope, monkeypatch, case, stage, category):
    body = response()
    if case == "schema":
        body["output"] = [{}]
    elif case == "incomplete":
        body["status"] = "incomplete"
    elif case == "tokens":
        body["usage"] = {"input_tokens": 1, "output_tokens": 129, "total_tokens": 130}
    elif case == "missing_usage":
        body.pop("usage")
    elif case == "output":
        body = response(text="English only")
    raw = b"not JSON " + SECRET.encode() if case == "json" else json.dumps(body).encode()
    attempts = opener(monkeypatch, Reply(raw))
    result = trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1] and result["http_status"] == 200
    assert result["failure_stage"] == stage and result["error_category"] == category
    assert result["status"] == ("SIMULATED" if case == "normal" else "FAILED")
    assert result["request_sha256"] == scope[0].body_sha256
    assert result["implementation_sha256"] == scope[0].implementation_sha256
    assert SECRET not in json.dumps(result)


def test_http_error_size_bounded(scope, monkeypatch):
    stream = BytesIO(b"x" * 100000)
    attempts = opener(monkeypatch, HTTPError("https://example.invalid", 429, SECRET, {}, stream))
    result = trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1]
    assert result["http_observation"]["response_bytes"] == 65537
    assert result["error_category"] == "RATE_LIMITED"


def test_approval_failure_no_transport_or_output(scope, monkeypatch):
    p, a = scope
    attempts = opener(monkeypatch, Reply(b"{}"))
    with pytest.raises(ValueError):
        trial.execute_trial(
            p, a.model_copy(update={"status": "REQUESTED"}), transport=HTTPTransport()
        )
    assert not attempts


def test_stdlib_http_response_eof_closes_fp(scope, monkeypatch):
    """Actual stdlib response closes fp at Content-Length, without a network socket."""
    from http.client import HTTPResponse

    raw = json.dumps(response()).encode()

    class Stream(BytesIO):
        raw = SimpleNamespace(_sock=SimpleNamespace(settimeout=lambda _: None))

    class Socket:
        def makefile(self, *args):
            return Stream(
                b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(raw)).encode() + b"\r\n\r\n" + raw
            )

    reply = HTTPResponse(Socket())
    reply.begin()
    attempts = opener(monkeypatch, reply)
    result = trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1]
    assert result["status"] == "SIMULATED"
    assert result["http_status"] == 200
    assert result["http_observation"]["response_bytes"] == len(raw)


def test_missing_credential_stops_before_transport(scope, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    attempts = opener(monkeypatch, Reply(b"{}"))
    result = trial.execute_trial(*scope, transport=HTTPTransport())
    assert not attempts
    assert result["failure_stage"] == "CREDENTIAL_LOAD"
    assert result["error_code"] == "PROVIDER_CREDENTIAL_MISSING"
    assert result["transmission_attempted"] is False
    assert result["response_received"] is False


def test_receipt_write_failure_preserves_marker(scope, monkeypatch):
    original = trial.os.open

    def fail_receipt(path, *args, **kwargs):
        if path == "receipt.json":
            raise OSError("fixture storage failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(trial.os, "open", fail_receipt)
    attempts = opener(monkeypatch, Reply(json.dumps(response()).encode()))
    with pytest.raises(OSError):
        trial.execute_trial(*scope, transport=HTTPTransport())
    from pathlib import Path

    root = Path(scope[0].output_root)
    assert (root / "attempt.json").is_file()
    assert not (root / "receipt.json").exists()
    with pytest.raises(FileExistsError):
        trial.execute_trial(*scope, transport=HTTPTransport())
    assert attempts == [1]
