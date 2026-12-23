"""Private, atomic, no-overwrite local result storage."""

import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionReceipt
from adaptive_agent_harness.contracts.runtime import BaselineResult


def publish_private_json(path: Path, value: object) -> Path:
    """Atomic exclusive JSON publication through the existing private result store."""
    store = JsonResultStore(path.parent)
    store.require_private_directory()
    return store._save(path, json.dumps(value, ensure_ascii=False, indent=2))


@contextmanager
def private_output_root(root: Path):
    """Walk without following links; pin and recheck each directory identity.

    Private output roots exclude other UIDs. A malicious same-UID process remains
    outside this isolation boundary; descriptors prevent redirection at mkdir.
    """
    root = Path(root)
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("OUTPUT_PATH_INVALID")
    descriptors = [os.open("/", os.O_RDONLY | os.O_DIRECTORY)]
    links = []
    try:
        for name in root.parts[1:]:
            parent = descriptors[-1]
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            descriptors.append(fd)
            value = os.fstat(fd)
            mode = stat.S_IMODE(value.st_mode)
            if value.st_uid not in (0, os.getuid()) or (
                mode & 0o022 and not (value.st_uid == 0 and mode & stat.S_ISVTX)
            ):
                raise ValueError("OUTPUT_ANCESTOR_UNSAFE")
            links.append((parent, name, value.st_dev, value.st_ino))
        value = os.fstat(descriptors[-1])
        if value.st_uid != os.getuid() or stat.S_IMODE(value.st_mode) != 0o700:
            raise ValueError("OUTPUT_ROOT_NOT_PRIVATE")

        def verify():
            for parent, name, device, inode in links:
                current = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (
                    device,
                    inode,
                ):
                    raise ValueError("OUTPUT_ROOT_CHANGED")
            current = os.fstat(descriptors[-1])
            if current.st_uid != os.getuid() or stat.S_IMODE(current.st_mode) != 0o700:
                raise ValueError("OUTPUT_ROOT_CHANGED")

        verify()
        yield descriptors[-1], verify
        verify()
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def check_output_child(root: Path, destination: Path) -> dict:
    """Read-only preflight. Absence alone never constitutes runtime readiness."""
    root, destination = Path(root), Path(destination)
    if destination.parent != root or destination.name in ("", ".", ".."):
        raise ValueError("OUTPUT_SCOPE_MISMATCH")
    with private_output_root(root) as (fd, verify):
        verify()
        try:
            os.stat(destination.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            value = os.fstat(fd)
            return {
                "root": str(root),
                "device": value.st_dev,
                "inode": value.st_ino,
                "uid": value.st_uid,
                "mode": "0700",
                "destination": str(destination),
                "status": "CREATION_REQUIRED_NOT_RUNTIME_READY",
            }
        raise FileExistsError("OUTPUT_COLLISION")


def create_private_output(root: Path, destination: Path) -> Path:
    """Exclusive single-child creation; no parents/chmod/overwrite/cleanup."""
    expected = check_output_child(root, destination)
    with private_output_root(root) as (fd, verify):
        verify()
        current_root = os.fstat(fd)
        if (current_root.st_dev, current_root.st_ino) != (expected["device"], expected["inode"]):
            raise ValueError("OUTPUT_ROOT_CHANGED")
        os.mkdir(destination.name, mode=0o700, dir_fd=fd)
        child = os.open(destination.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            value = os.fstat(child)
            verify()
            current = os.stat(destination.name, dir_fd=fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (value.st_dev, value.st_ino):
                raise ValueError("OUTPUT_DIRECTORY_CHANGED")
            if value.st_uid != os.getuid() or stat.S_IMODE(value.st_mode) != 0o700:
                raise ValueError("OUTPUT_DIRECTORY_NOT_PRIVATE")
            if destination.resolve(strict=True) != destination:
                raise ValueError("OUTPUT_PATH_CHANGED")
            os.fsync(fd)
        finally:
            os.close(child)
    return destination


class JsonResultStore:
    def __init__(self, directory: Path):
        self._requested_directory = directory.absolute()
        self.directory = directory.resolve(strict=True)
        if not self.directory.is_dir():
            raise ValueError("Result directory must already exist")
        self._private_identity = None

    def require_private_directory(self) -> None:
        if self._requested_directory != self.directory:
            raise ValueError("UNSAFE_RESULT_DIRECTORY")
        current = self.directory
        for part in (current, *current.parents):
            if part.is_symlink():
                raise ValueError("UNSAFE_RESULT_DIRECTORY")
        value = current.stat()
        if value.st_uid != os.getuid() or stat.S_IMODE(value.st_mode) != 0o700:
            raise ValueError("PRIVATE_RESULT_DIRECTORY_REQUIRED")
        self._private_identity = (value.st_dev, value.st_ino)

    @contextmanager
    def _private_directory(self):
        descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            value = os.fstat(descriptor)
            if (
                (value.st_dev, value.st_ino) != self._private_identity
                or value.st_uid != os.getuid()
                or stat.S_IMODE(value.st_mode) != 0o700
                or self.directory.resolve() != self.directory
            ):
                raise ValueError("RESULT_DIRECTORY_CHANGED")
            yield descriptor
        finally:
            os.close(descriptor)

    def save(self, result: BaselineResult) -> Path:
        path = self.directory / f"{result.runtime.run_id}.json"
        return self._save(path, result.model_dump_json(indent=2))

    def claim_execution(self, run_id: UUID) -> None:
        """Durable single-use intent. Failure/crash consumes it; never auto retry."""
        if not isinstance(run_id, UUID):
            raise ValueError("EXECUTION_RUN_ID_REQUIRED")
        path = self.directory / f"{run_id}.intent"
        with self._private_directory() as directory:
            fd = os.open(
                path.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(str(run_id))
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)

    def save_managed(self, receipt: ManagedExecutionReceipt) -> Path:
        return self._save(
            self.directory / f"{receipt.run_id}.receipt.json", receipt.model_dump_json(indent=2)
        )

    def _save(self, path: Path, payload: str) -> Path:
        if self._private_identity is not None:
            with self._private_directory() as directory:
                temporary = ".baseline-" + str(uuid4())
                fd = os.open(
                    temporary,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.link(
                        temporary,
                        path.name,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                        follow_symlinks=False,
                    )
                    os.fsync(directory)
                finally:
                    os.unlink(temporary, dir_fd=directory)
            return path
        descriptor, temporary = tempfile.mkstemp(prefix=".baseline-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, path)
        finally:
            os.unlink(temporary)
        return path
