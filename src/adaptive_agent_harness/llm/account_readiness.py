"""One-shot GET account query, independently approved from inference. No raw logging."""

import hashlib
import json
import math
import os
import ssl
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from adaptive_agent_harness.contracts.account_readiness import AccountQueryPlan
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.llm.providers import NoRedirect, ProviderError


def implementation_hash():
    root = Path(__file__).parent.parent
    files = [
        "llm/account_readiness.py",
        "contracts/account_readiness.py",
        "contracts/integration.py",
        "contracts/base.py",
        "llm/providers.py",
        "harness/_utils.py",
        "provider_cli.py",
    ]
    return hashlib.sha256(b"".join((root / n).read_bytes() for n in files)).hexdigest()


def extract_account(raw: bytes):
    """Allowlist typed scalars only; null/missing remains UNKNOWN, never free proof."""
    try:
        body = json.loads(raw)
        data = body["data"]
        if not isinstance(data, dict):
            raise ValueError
        quota = data.get("free_model_daily_requests") or {}
        if not isinstance(quota, dict):
            raise ValueError
        result = {
            "model_access": "UNKNOWN",
            "free_usage_authorized": False,
            "rate_limit_per_minute": None,
        }
        free = data.get("is_free_tier")
        if free is not None and type(free) is not bool:
            raise ValueError
        result["is_free_tier"] = free
        for name in (
            "usage",
            "usage_daily",
            "usage_weekly",
            "usage_monthly",
            "limit",
            "limit_remaining",
        ):
            v = data.get(name)
            if v is not None and (type(v) not in (int, float) or not math.isfinite(v)):
                raise ValueError
            result[name] = v
        for name in ("used", "limit", "remaining"):
            v = quota.get(name)
            if v is not None and (type(v) is not int or v < 0):
                raise ValueError
            result["free_daily_" + name] = v
        return result
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError("ACCOUNT_SCHEMA_INVALID") from None


class AccountHTTPTransport:
    def get(self, key: str, plan: AccountQueryPlan):
        plan = AccountQueryPlan.model_validate_json(plan.model_dump_json())
        request = Request(plan.endpoint, headers={"Authorization": "Bearer " + key}, method="GET")
        # Default HTTPS handler validates certificates/hostname. No proxies or redirects.
        opener = build_opener(ProxyHandler({}), NoRedirect())
        deadline = time.monotonic() + plan.timeout_seconds
        try:
            with opener.open(request, timeout=plan.timeout_seconds) as response:
                if response.geturl() != plan.endpoint or response.status != 200:
                    raise ValueError("ACCOUNT_HTTP_REJECTED")
                chunks = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    response.fp.raw._sock.settimeout(remaining)
                    block = response.read1(min(8192, plan.max_response_bytes - len(chunks) + 1))
                    if not block:
                        break
                    chunks.extend(block)
                    if len(chunks) > plan.max_response_bytes:
                        raise ValueError("ACCOUNT_RESPONSE_LIMIT")
                if time.monotonic() > deadline:
                    raise TimeoutError
                return bytes(chunks)
        except HTTPError as error:
            code = error.code
            error.close()
            raise ValueError(
                {401: "ACCOUNT_HTTP_401", 403: "ACCOUNT_HTTP_403", 429: "ACCOUNT_HTTP_429"}.get(
                    code, "ACCOUNT_HTTP_ERROR"
                )
            ) from None
        except ProviderError:
            raise ValueError("ACCOUNT_REDIRECT_DENIED") from None
        except TimeoutError:
            raise ValueError("ACCOUNT_TIMEOUT") from None
        except ssl.SSLError:
            raise ValueError("ACCOUNT_TLS_FAILED") from None
        except URLError as error:
            raise ValueError(
                "ACCOUNT_TLS_FAILED"
                if isinstance(error.reason, ssl.SSLError)
                else "ACCOUNT_UNAVAILABLE"
            ) from None


def query_account(plan: AccountQueryPlan, approval: IntegrationApproval, *, transport=None):
    plan = AccountQueryPlan.model_validate_json(plan.model_dump_json())
    approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
    approval.require(IntegrationAction.CONNECT, plan.digest)
    if plan.expires_at <= datetime.now(UTC) or approval.expires_at != plan.expires_at:
        raise ValueError("ACCOUNT_APPROVAL_EXPIRED_OR_MISMATCH")
    if plan.implementation_sha256 != implementation_hash():
        raise ValueError("ACCOUNT_IMPLEMENTATION_CHANGED")
    output = Path(plan.output_path)
    if not output.is_absolute() or ".." in output.parts or output.name != "account-result.json":
        raise ValueError("ACCOUNT_OUTPUT_INVALID")
    no_symlink_ancestors(output.parent)
    st = output.parent.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("ACCOUNT_OUTPUT_NOT_PRIVATE")
    fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Both files exclusively reserved before key access; marker persists after failure.
        marker = os.open(
            ".account-query-once",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=fd,
        )
        with os.fdopen(marker, "w") as stream:
            stream.write(plan.digest)
            stream.flush()
            os.fsync(stream.fileno())
        result_fd = os.open(
            output.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
        result = {
            "status": "FAILED",
            "account_verified": False,
            "model_access": "UNKNOWN",
            "plan_sha256": plan.digest,
            "approval_id": str(approval.approval_id),
            "attempts": 0,
            "account": None,
            "error_code": None,
        }
        error_code = None
        try:
            if output.parent.stat().st_ino != os.fstat(fd).st_ino:
                raise ValueError("ACCOUNT_OUTPUT_CHANGED")
            key = os.environ.get("OPENROUTER_API_KEY")
            if not key or "\r" in key or "\n" in key:
                raise ValueError("ACCOUNT_CREDENTIAL_MISSING_OR_INVALID")
            result["attempts"] = 1
            raw = (transport or AccountHTTPTransport()).get(key, plan)
            del key
            if len(raw) > plan.max_response_bytes:
                raise ValueError("ACCOUNT_RESPONSE_LIMIT")
            result["account"] = extract_account(raw)
            del raw
            simulated = transport is not None
            result.update(
                status="SIMULATED" if simulated else "ACCOUNT_RESPONSE_VERIFIED",
                account_verified=not simulated,
            )
        except Exception as exc:
            allowed = {
                "ACCOUNT_OUTPUT_CHANGED",
                "ACCOUNT_CREDENTIAL_MISSING_OR_INVALID",
                "ACCOUNT_RESPONSE_LIMIT",
                "ACCOUNT_SCHEMA_INVALID",
                "ACCOUNT_HTTP_401",
                "ACCOUNT_HTTP_403",
                "ACCOUNT_HTTP_429",
                "ACCOUNT_HTTP_ERROR",
                "ACCOUNT_REDIRECT_DENIED",
                "ACCOUNT_TIMEOUT",
                "ACCOUNT_TLS_FAILED",
                "ACCOUNT_UNAVAILABLE",
                "ACCOUNT_HTTP_REJECTED",
            }
            error_code = (
                str(exc)
                if type(exc) is ValueError and str(exc) in allowed
                else "ACCOUNT_QUERY_FAILED"
            )
        result["error_code"] = error_code
        result["audit"] = [
            "EXACT_CONNECT_APPROVAL_CHECKED",
            "ONE_ATTEMPT_RESERVED",
            result["status"],
        ]
        with os.fdopen(result_fd, "w") as stream:
            json.dump(result, stream, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        return result
    finally:
        os.close(fd)


def query_files(plan_path, approval_path, approval_sha256):
    def read(path):
        p = Path(path).absolute()
        return read_regular(p.parent, p.name, 1048576, reject_hardlinks=True)[0]

    raw = read(approval_path)
    if hashlib.sha256(raw).hexdigest() != approval_sha256:
        raise ValueError("ACCOUNT_APPROVAL_HASH_MISMATCH")
    return query_account(
        AccountQueryPlan.model_validate_json(read(plan_path)),
        IntegrationApproval.model_validate_json(raw),
    )
