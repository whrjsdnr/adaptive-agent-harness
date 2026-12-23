"""Canonical, offline-reviewed ZeroMQ probe; validation does not prove ABI safety."""

import hashlib


def render_zeromq_probe() -> str:
    return """cmake_minimum_required(VERSION 3.28)
project(AAH_CPPZMQ_PREFLIGHT LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(gz-cmake3 REQUIRED)
list(PREPEND CMAKE_MODULE_PATH "/usr/share/cmake/gz-cmake3/cmake3")
find_package(ZeroMQ 4 REQUIRED)
find_package(CPPZMQ REQUIRED)
if(NOT TARGET CPPZMQ::CPPZMQ)
  message(FATAL_ERROR "Required official CPPZMQ target missing")
endif()
get_target_property(header_dirs CPPZMQ::CPPZMQ INTERFACE_INCLUDE_DIRECTORIES)
if(NOT EXISTS "/usr/include/zmq.hpp")
  message(FATAL_ERROR "Locked cppzmq header missing")
endif()
find_package(gz-transport13 REQUIRED)
if(NOT TARGET gz-transport13::gz-transport13)
  message(FATAL_ERROR "Gazebo transport target missing")
endif()
add_executable(cppzmq_link_probe probe.cpp)
target_link_libraries(cppzmq_link_probe PRIVATE CPPZMQ::CPPZMQ ${ZeroMQ_TARGET})
file(WRITE "${CMAKE_BINARY_DIR}/target-evidence.txt" "CPPZMQ::CPPZMQ\\n${header_dirs}\\ngz-transport13::gz-transport13\\n")
"""


def validate_zeromq_probe(
    source: str, *, modules: dict[str, bytes], expected_hashes: dict[str, str]
) -> dict[str, object]:
    """Check the exact supported template and pinned official module contract.

    This is deliberately not a general CMake interpreter or execution approval.
    Package signature/manifest verification must supply the module hashes.
    """
    required = {"FindZeroMQ.cmake", "FindCPPZMQ.cmake", "gz-transport13-config.cmake"}
    if set(modules) != required or set(expected_hashes) != required:
        raise ValueError("CMAKE_PROBE_MODULE_SET_MISMATCH")
    for name, raw in modules.items():
        if hashlib.sha256(raw).hexdigest() != expected_hashes[name]:
            raise ValueError("CMAKE_PROBE_MODULE_HASH_CHANGED")
    if source != render_zeromq_probe():
        raise ValueError("CMAKE_PROBE_UNREVIEWED_SOURCE_OR_MISSING_VERSION")
    tokens = {
        "FindZeroMQ.cmake": (
            "ZeroMQ_FIND_VERSION",
            'gz_pkg_check_modules(ZeroMQ "libzmq >= ${ZeroMQ_FIND_VERSION}")',
            "set(ZeroMQ_TARGET ZeroMQ::ZeroMQ)",
        ),
        "FindCPPZMQ.cmake": (
            "find_path(CPPZMQ_INCLUDE_DIRS zmq.hpp",
            "gz_import_target(CPPZMQ INTERFACE)",
        ),
        "gz-transport13-config.cmake": ("find_package(CPPZMQ",),
    }
    for name, expected in tokens.items():
        text = modules[name].decode("utf-8")
        if any(token not in text for token in expected):
            raise ValueError("CMAKE_PROBE_OFFICIAL_MODULE_CONTRACT_CHANGED")
    return {
        "status": "STATIC_VERIFIED",
        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "minimum_zeromq_version": "4",
        "module_sha256": dict(expected_hashes),
        "actual_configure": False,
        "actual_compile_link": False,
        "ABI": "UNKNOWN",
        "execution_authority": False,
    }
