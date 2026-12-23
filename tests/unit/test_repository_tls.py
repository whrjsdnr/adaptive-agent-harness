"""Offline TLS evidence cannot authorize transport, trust or package execution."""

import json
from datetime import UTC, datetime

import pytest

from adaptive_agent_harness.porting.apt_repository import (
    diagnose_repository_tls,
    redact_repository_proxy,
)

URL = "https://packages.ros.org/ros2/ubuntu/dists/noble/InRelease"


@pytest.fixture(autouse=True)
def no_external_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline diagnostics attempted external operation")

    monkeypatch.setattr("socket.getaddrinfo", forbidden)
    monkeypatch.setattr("subprocess.run", forbidden)


def certificate(name="packages.ros.org", expires="Oct 27 00:00:00 2027 GMT"):
    return {
        "subjectAltName": (("DNS", name),),
        "subject": ((("commonName", "packages.ros.org"),),),
        "notBefore": "Oct 27 00:00:00 2025 GMT",
        "notAfter": expires,
    }


def test_hostname_mismatch_is_distinct_from_ca_and_unknown_peer():
    result = diagnose_repository_tls(
        URL, 60, "SSL: no alternative certificate subject name matches target host name"
    )
    assert result["observed_failure"] == "HOSTNAME_MISMATCH"
    assert result["supplied_certificate_name"] == "UNKNOWN"
    assert result["connection_ip"] is None
    assert not result["chain_trust_verified"]
    assert result["underlying_cause"] == "UNKNOWN"


def test_san_mismatch_overrides_matching_subject_common_name():
    result = diagnose_repository_tls(URL, 60, "", certificate=certificate("different.invalid"))
    assert result["supplied_certificate_name"] == "MISMATCH_OR_MISSING_NAME"
    assert not result["peer_certificate_provenance_verified"]


def test_expired_cert_is_not_repaired_by_matching_hostname():
    result = diagnose_repository_tls(
        URL,
        60,
        "certificate has expired",
        certificate=certificate(expires="Oct 26 00:00:00 2026 GMT"),
        now=datetime(2026, 10, 27, tzinfo=UTC),
    )
    assert result["observed_failure"] == "CERTIFICATE_TIME_INVALID"
    assert result["supplied_certificate_name"] == "MATCH"
    assert result["supplied_certificate_time"] == "OUTSIDE_VALIDITY"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("*.ros.org", "MATCH"),
        ("*.org", "MISMATCH_OR_MISSING_NAME"),
        ("packages.ros.org.attacker.invalid", "MISMATCH_OR_MISSING_NAME"),
    ],
)
def test_scope_specific_san_wildcard_is_one_label_only(name, expected):
    result = diagnose_repository_tls(URL, 60, "", certificate=certificate(name))
    assert result["supplied_certificate_name"] == expected


def test_certificate_time_must_be_valid_and_clock_must_be_aware():
    result = diagnose_repository_tls(URL, 60, "", certificate=certificate(expires="bad"))
    assert result["supplied_certificate_time"] == "INVALID_CERTIFICATE_TIME"
    with pytest.raises(ValueError, match="TLS_DIAGNOSTIC_UTC_REQUIRED"):
        diagnose_repository_tls(URL, 60, "", certificate=certificate(), now=datetime(2026, 10, 27))


@pytest.mark.parametrize(
    ("code", "error", "expected"),
    [
        (60, "unable to get local issuer certificate", "CA_CHAIN_UNTRUSTED"),
        (60, "self-signed certificate", "CA_CHAIN_UNTRUSTED"),
        (60, "unspecified certificate validation error", "UNKNOWN"),
        (5, "Could not resolve proxy", "UNKNOWN"),
        (0, "", "UNKNOWN"),
    ],
)
def test_transport_evidence_does_not_invent_cause_or_success(code, error, expected):
    result = diagnose_repository_tls(URL, code, error)
    assert result["observed_failure"] == expected
    assert result["network_requests"] == 0
    assert not result["execution_authority"]
    assert not result["chain_trust_verified"]


@pytest.mark.parametrize(
    "url",
    [
        URL.replace("https:", "http:"),
        URL.replace("packages.ros.org", "packages.ros.org.attacker.invalid"),
        URL.replace("packages.ros.org", "user:secret@packages.ros.org"),
        URL + "?redirect=evil",
        URL + "#fragment",
        URL.replace("/noble/", "/../noble/"),
        URL.replace("InRelease", "Release"),
        URL.replace("packages.ros.org", "packages.ros.org:broken"),
    ],
)
def test_unreviewed_repository_url_is_rejected(url):
    with pytest.raises(ValueError, match="ROS_METADATA_URL_NOT_REVIEWED"):
        diagnose_repository_tls(url, 60, "")


def test_proxy_credentials_and_path_query_never_reach_report():
    result = redact_repository_proxy(
        "http://private-user:private-password@proxy.invalid:8080/private-token?password=secret"
    )
    raw = json.dumps(result)
    assert result["credentials_present"]
    assert result["host"] == "proxy.invalid"
    assert all(
        secret not in raw
        for secret in ["private-user", "private-password", "private-token", "secret"]
    )


@pytest.mark.parametrize(
    "value", ["http://proxy.invalid:bad", "http://[invalid", "http://", "file:///secret"]
)
def test_bad_proxy_is_reported_without_echoing_input(value):
    result = redact_repository_proxy(value)
    assert not result["parse_valid"]
    assert result["value_redacted"]


def test_unset_proxy_is_not_a_bad_proxy():
    assert redact_repository_proxy(None) == {"configured": False}
