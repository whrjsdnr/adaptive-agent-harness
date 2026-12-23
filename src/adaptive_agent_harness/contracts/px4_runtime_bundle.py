"""Local runtime inventory is separate from build success and execution approval."""

from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .base import SHA256, Contract
from .px4_build_checkpoint import ImageDigest

RuntimeRole = Literal[
    "PX4",
    "GAZEBO_PLUGIN",
    "SUPPORT_LIBRARY",
    "STARTUP",
    "AIRFRAME",
    "WORLD",
    "MODEL",
    "XRCE_AGENT",
    "ROS2_TYPE_SUPPORT",
    "MESSAGE_DEFINITION",
]


class PX4RuntimeFile(Contract):
    role: RuntimeRole
    root: Path
    relative_path: str
    sha256: SHA256
    size_bytes: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def safe_path(self):
        relative = Path(self.relative_path)
        if (
            not self.root.is_absolute()
            or ".." in self.root.parts
            or relative.is_absolute()
            or ".." in relative.parts
            or relative.as_posix() != self.relative_path
            or self.relative_path in ("", ".")
        ):
            raise ValueError("PX4_BUNDLE_PATH_INVALID")
        return self


class PX4RuntimeBundle(Contract):
    installed_image_id: ImageDigest
    build_receipt_sha256: SHA256
    firmware_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    files: tuple[PX4RuntimeFile, ...] = Field(max_length=20000)
    required_plugins: tuple[str, ...] = Field(min_length=1, max_length=64)
    # Explicit observations from the matching runtime image, never inferred from source.
    runtime_image_inventory_verified: bool = False
    shared_libraries_verified: bool = False
    xrce_2_4_3_verified: bool = False
    ros2_jazzy_types_verified: bool = False
    four_message_definitions_verified: bool = False
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def unique_paths_and_plugins(self):
        paths = [(f.root, f.relative_path) for f in self.files]
        if len(set(paths)) != len(paths) or len(set(self.required_plugins)) != len(
            self.required_plugins
        ):
            raise ValueError("PX4_BUNDLE_DUPLICATE_ENTRY")
        if any(Path(n).name != n or not n.endswith(".so") for n in self.required_plugins):
            raise ValueError("PX4_BUNDLE_PLUGIN_NAME_INVALID")
        return self
