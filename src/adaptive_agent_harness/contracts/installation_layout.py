"""Exact approved Wheel-to-venv transformations; not code execution authority."""

from typing import Literal

from pydantic import Field

from .base import SHA256, Contract
from .harness import SafeText, SourcePath


class InstalledWheelFile(Contract):
    member: SourcePath
    destination: SourcePath
    sha256: SHA256
    size_bytes: int = Field(ge=0)
    mode: Literal["EXACT", "PYTHON_SHEBANG"] = "EXACT"
    tail_sha256: SHA256 | None = None


class ConsoleScript(Contract):
    name: SourcePath
    module: SafeText
    attribute: SafeText
    destination: SourcePath


class WheelInstallationLayout(Contract):
    filename: SourcePath
    wheel_sha256: SHA256
    name: SafeText
    dependencies: tuple[SafeText, ...]
    dist_info: SourcePath
    files: tuple[InstalledWheelFile, ...]
    console_scripts: tuple[ConsoleScript, ...]
    record_destination: SourcePath
