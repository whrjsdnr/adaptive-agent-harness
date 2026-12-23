"""Read existing uv lock metadata without importing or installing the Agent."""

import tomllib
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from adaptive_agent_harness.harness._utils import read_regular


def resolved_requirements(source: Path) -> tuple[str, ...]:
    project, _ = read_regular(source, "pyproject.toml", 2_000_000)
    lock, _ = read_regular(source, "uv.lock", 16 * 1024**2)
    metadata = tomllib.loads(project.decode())
    packages = {}
    for item in tomllib.loads(lock.decode())["package"]:
        name = canonicalize_name(item["name"])
        if name in packages:
            raise ValueError("SOC_AMBIGUOUS_LOCK_VERSION")
        packages[name] = item
    environment = default_environment() | {
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_machine": "x86_64",
        "python_version": "3.12",
        "python_full_version": "3.12.14",
    }
    pending = [Requirement(value) for value in metadata["project"].get("dependencies", [])]
    selected = {}
    while pending:
        requirement = pending.pop()
        if requirement.marker and not requirement.marker.evaluate(environment):
            continue
        name = canonicalize_name(requirement.name)
        package = packages.get(name)
        if (
            package is None
            or "version" not in package
            or requirement.url
            or requirement.extras
            or not requirement.specifier.contains(package["version"])
        ):
            raise ValueError("SOC_UNRESOLVED_RUNTIME_DEPENDENCY")
        if name in selected:
            continue
        selected[name] = package["version"]
        for dependency in package.get("dependencies", []):
            value = dependency["name"]
            if "marker" in dependency:
                value += "; " + dependency["marker"]
            pending.append(Requirement(value))
    # The reviewed SOC build backend is metadata-only uv_build; disable isolated resolution.
    build = metadata.get("build-system", {})
    if build.get("build-backend") != "uv_build" or set(build) != {"requires", "build-backend"}:
        raise ValueError("SOC_BUILD_BACKEND_NOT_REVIEWED")
    backend = [Requirement(value) for value in build["requires"]]
    if (
        len(backend) != 1
        or canonicalize_name(backend[0].name) != "uv-build"
        or backend[0].url is not None
        or backend[0].marker is not None
        or bool(backend[0].extras)
        or "0.12.8" not in backend[0].specifier
    ):
        raise ValueError("SOC_BUILD_REQUIREMENTS_NOT_REVIEWED")
    selected["uv-build"] = "0.12.8"
    return tuple(f"{name}=={version}" for name, version in sorted(selected.items()))
