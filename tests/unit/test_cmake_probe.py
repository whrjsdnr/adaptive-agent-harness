"""Static failures are rejected before installation; never claim native ABI proof."""

import hashlib

import pytest

from adaptive_agent_harness.porting.cmake_probe import render_zeromq_probe, validate_zeromq_probe


@pytest.fixture
def contract():
    modules = {
        "FindZeroMQ.cmake": b'${ZeroMQ_FIND_VERSION}\ngz_pkg_check_modules(ZeroMQ "libzmq >= ${ZeroMQ_FIND_VERSION}")\nset(ZeroMQ_TARGET ZeroMQ::ZeroMQ)\n',
        "FindCPPZMQ.cmake": b"find_path(CPPZMQ_INCLUDE_DIRS zmq.hpp\ngz_import_target(CPPZMQ INTERFACE)\n",
        "gz-transport13-config.cmake": b"find_package(CPPZMQ REQUIRED)\n",
    }
    return modules, {name: hashlib.sha256(raw).hexdigest() for name, raw in modules.items()}


def test_valid_template_is_static_only(contract):
    modules, hashes = contract
    result = validate_zeromq_probe(render_zeromq_probe(), modules=modules, expected_hashes=hashes)
    assert result["status"] == "STATIC_VERIFIED"
    assert not result["actual_compile_link"] and result["ABI"] == "UNKNOWN"
    assert not result["execution_authority"]


@pytest.mark.parametrize(
    "change",
    [
        "no_version",
        "wrong_version",
        "comment_only",
        "fake_alias",
        "network_code",
        "wrong_link_target",
    ],
)
def test_unreviewed_or_unversioned_probe_blocked(contract, change):
    source = render_zeromq_probe()
    if change == "no_version":
        source = source.replace("ZeroMQ 4 REQUIRED", "ZeroMQ REQUIRED")
    elif change == "wrong_version":
        source = source.replace("ZeroMQ 4 REQUIRED", "ZeroMQ 3 REQUIRED")
    elif change == "comment_only":
        source = source.replace(
            "find_package(ZeroMQ 4 REQUIRED)", "# find_package(ZeroMQ 4 REQUIRED)"
        )
    elif change == "fake_alias":
        source += "add_library(CPPZMQ::CPPZMQ ALIAS fake)\n"
    elif change == "network_code":
        source += "execute_process(COMMAND curl example.invalid)\n"
    else:
        source = source.replace("${ZeroMQ_TARGET}", "invented_alias")
    with pytest.raises(ValueError, match="SOURCE_OR_MISSING_VERSION"):
        validate_zeromq_probe(source, modules=contract[0], expected_hashes=contract[1])


def test_module_tamper_rejected(contract):
    modules, hashes = contract
    modules["FindZeroMQ.cmake"] += b"changed"
    with pytest.raises(ValueError, match="HASH_CHANGED"):
        validate_zeromq_probe(render_zeromq_probe(), modules=modules, expected_hashes=hashes)


def test_unknown_module_behavior_requires_review(contract):
    modules, hashes = contract
    modules["FindZeroMQ.cmake"] = b"different module contract"
    hashes["FindZeroMQ.cmake"] = hashlib.sha256(modules["FindZeroMQ.cmake"]).hexdigest()
    with pytest.raises(ValueError, match="CONTRACT_CHANGED"):
        validate_zeromq_probe(render_zeromq_probe(), modules=modules, expected_hashes=hashes)


def test_module_missing_rejected(contract):
    modules, hashes = contract
    modules.pop("FindCPPZMQ.cmake")
    with pytest.raises(ValueError, match="MODULE_SET"):
        validate_zeromq_probe(render_zeromq_probe(), modules=modules, expected_hashes=hashes)
