"""Immutable compile-only paths and deterministic Docker request data."""

from pathlib import Path, PurePosixPath
from uuid import UUID

from pydantic import Field, model_validator

from .base import Contract
from .px4_build_checkpoint import ImageDigest


class PX4SourceMount(Contract):
    source: Path
    destination: str

    @model_validator(mode="after")
    def safe_syntax(self):
        guest = PurePosixPath(self.destination)
        if (
            not self.source.is_absolute()
            or not guest.is_absolute()
            or ".." in guest.parts
            or str(guest) != self.destination
            or any(c in str(self.source) + self.destination for c in ",\n\r")
        ):
            raise ValueError("PX4_MOUNT_SYNTAX_INVALID")
        return self

    def render(self) -> str:
        return f"type=bind,src={self.source},dst={self.destination},readonly"


class PX4CompilePaths(Contract):
    run_id: UUID
    image_id: ImageDigest
    source_mounts: tuple[PX4SourceMount, ...] = Field(min_length=1)
    prepared_root: Path
    artifact_root: Path
    execution_root: Path
    owner_uid: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def independent_roots(self):
        roots = [self.artifact_root, self.execution_root, self.prepared_root]
        roots.extend(m.source for m in self.source_mounts)
        if any(not p.is_absolute() or ".." in p.parts for p in roots):
            raise ValueError("PX4_ROOT_NOT_ABSOLUTE")
        for i, left in enumerate(roots):
            for right in roots[i + 1 :]:
                if left == right or left in right.parents or right in left.parents:
                    raise ValueError("PX4_ROOTS_OVERLAP")
        destinations = [m.destination for m in self.mounts]
        for i, left in enumerate(destinations):
            for right in destinations[i + 1 :]:
                if left == right or PurePosixPath(left) in PurePosixPath(right).parents:
                    raise ValueError("PX4_MOUNT_DESTINATION_OVERLAP")
                if PurePosixPath(right) in PurePosixPath(left).parents:
                    raise ValueError("PX4_MOUNT_DESTINATION_OVERLAP")
        return self

    @property
    def mounts(self) -> tuple[PX4SourceMount, ...]:
        return (
            PX4SourceMount(source=self.prepared_root, destination="/opt/aah-input/prepared"),
            *self.source_mounts,
            PX4SourceMount(
                source=self.artifact_root / "checkpoint-binding.json",
                destination="/opt/aah-binding/checkpoint.json",
            ),
        )

    def create_argv(self) -> list[str]:
        args = [
            "/usr/bin/docker",
            "--host",
            "unix:///var/run/docker.sock",
            "create",
            "--pull",
            "never",
            "--name",
            f"aah-px4-compile-{self.run_id}",
            "--label",
            f"org.adaptive-harness.phase13-build={self.run_id}",
            "--cpus",
            "2",
            "--cpuset-cpus",
            "0,1",
            "--memory",
            "3221225472",
            "--memory-swap",
            "3221225472",
            "--pids-limit",
            "128",
            "--network",
            "none",
            "--user",
            "0:0",
            "--cap-drop",
            "NET_RAW",
            "--security-opt",
            "no-new-privileges:true",
            "--env",
            "AAH_PHASE13_BUILD_ONLY=1",
        ]
        for mount in self.mounts:
            args.extend(["--mount", mount.render()])
        return args + [
            "--entrypoint",
            "/usr/bin/python3",
            self.image_id,
            "-I",
            "-B",
            "/opt/aah-input/prepared/compile_checkpoint_driver.py",
        ]
