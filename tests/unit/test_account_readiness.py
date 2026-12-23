import json
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from adaptive_agent_harness.contracts.account_readiness import AccountQueryPlan
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.llm import account_readiness as mod
from adaptive_agent_harness.provider_cli import main


@pytest.fixture
def scope(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("OPENROUTER_API_KEY", "inert-fixture-secret")
    plan = AccountQueryPlan(
        implementation_sha256=mod.implementation_hash(),
        output_path=str(tmp_path / "account-result.json"),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    approval = IntegrationApproval(
        action=IntegrationAction.CONNECT,
        subject_sha256=plan.digest,
        approved_by="fixture",
        expires_at=plan.expires_at,
        status="APPROVED",
    )
    return plan, approval


class Fake:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def get(self, key, plan):
        self.calls += 1
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


@pytest.mark.parametrize("free,remaining", [(True, 3), (False, 100), (True, 0), (None, None)])
def test_safe_result_once(scope, free, remaining):
    p, a = scope
    raw = json.dumps(
        {
            "data": {
                "label": "inert-fixture-secret",
                "is_free_tier": free,
                "free_model_daily_requests": {"remaining": remaining},
            }
        }
    ).encode()
    fake = Fake(raw)
    r = mod.query_account(p, a, transport=fake)
    assert r["status"] == "SIMULATED" and not r["account_verified"]
    assert r["account"]["model_access"] == "UNKNOWN"
    assert r["account"]["free_daily_remaining"] == remaining
    assert "inert-fixture-secret" not in Path(p.output_path).read_text()
    with pytest.raises(FileExistsError):
        mod.query_account(p, a, transport=fake)
    assert fake.calls == 1


@pytest.mark.parametrize(
    "body", [b"bad", b"{}", b'{"data":{"usage":"secret"}}', b'{"data":{"limit":NaN}}', b"x" * 65537]
)
def test_invalid_response(scope, body):
    p, a = scope
    r = mod.query_account(p, a, transport=Fake(body))
    assert r["status"] == "FAILED" and r["account"] is None


@pytest.mark.parametrize("change", ["scope", "expired", "implementation", "path"])
def test_before_key_read(scope, monkeypatch, change):
    p, a = scope
    if change == "scope":
        a = a.model_copy(update={"subject_sha256": "0" * 64})
    if change == "expired":
        a = a.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    if change == "implementation":
        p = p.model_copy(update={"implementation_sha256": "0" * 64})
    if change == "path":
        p = p.model_copy(update={"output_path": "/tmp/../escape"})
    monkeypatch.setattr(
        mod.os.environ, "get", lambda *args: pytest.fail("key read before authorization")
    )
    with pytest.raises(ValueError):
        mod.query_account(p, a, transport=Fake(b"{}"))


def test_sensitive_exception_not_persisted(scope):
    p, a = scope
    r = mod.query_account(p, a, transport=Fake(RuntimeError("inert-fixture-secret")))
    assert r["error_code"] == "ACCOUNT_QUERY_FAILED"
    assert "inert-fixture-secret" not in Path(p.output_path).read_text()


@pytest.mark.parametrize(
    "error,code",
    [
        (
            HTTPError("https://openrouter.ai/api/v1/key", 401, "secret", {}, None),
            "ACCOUNT_HTTP_401",
        ),
        (
            HTTPError("https://openrouter.ai/api/v1/key", 403, "secret", {}, None),
            "ACCOUNT_HTTP_403",
        ),
        (
            HTTPError("https://openrouter.ai/api/v1/key", 429, "secret", {}, None),
            "ACCOUNT_HTTP_429",
        ),
        (TimeoutError("secret"), "ACCOUNT_TIMEOUT"),
        (URLError(ssl.SSLError("secret")), "ACCOUNT_TLS_FAILED"),
        (mod.ProviderError("PROVIDER_REDIRECT_DENIED"), "ACCOUNT_REDIRECT_DENIED"),
    ],
)
def test_transport_errors(scope, monkeypatch, error, code):
    p, _ = scope

    class Opener:
        def open(self, req, timeout):
            assert req.get_method() == "GET" and req.full_url == p.endpoint and timeout == 10
            raise error

    monkeypatch.setattr(mod, "build_opener", lambda *x: Opener())
    with pytest.raises(ValueError, match=code):
        mod.AccountHTTPTransport().get("inert", p)


def test_local_cli_never_reads_key(monkeypatch, capsys):
    original = mod.os.environ.get

    def guarded(name, *args):
        if name == "OPENROUTER_API_KEY":
            pytest.fail("key access")
        return original(name, *args)

    monkeypatch.setattr(mod.os.environ, "get", guarded)
    assert main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["network_requests"] == 0
    assert main(["status", "--remote"]) == 1


@pytest.mark.parametrize("oversize", [False, True])
def test_bounded_get_response(scope, monkeypatch, oversize):
    from types import SimpleNamespace

    p, _ = scope

    class Response:
        status = 200
        fp = SimpleNamespace(raw=SimpleNamespace(_sock=SimpleNamespace(settimeout=lambda v: None)))
        remaining = 65537 if oversize else 2

        def geturl(self):
            return p.endpoint

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read1(self, n):
            take = min(n, self.remaining)
            self.remaining -= take
            return b"x" * take

    class Opener:
        def open(self, req, timeout):
            return Response()

    monkeypatch.setattr(mod, "build_opener", lambda *args: Opener())
    if oversize:
        with pytest.raises(ValueError, match="RESPONSE_LIMIT"):
            mod.AccountHTTPTransport().get("fixture", p)
    else:
        assert mod.AccountHTTPTransport().get("fixture", p) == b"xx"
