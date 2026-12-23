"""Bounded immutable staging. Existing model artifacts are never modified."""

import hashlib
import os
import stat
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.laya_worker import WorkerPlan
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular


def implementation_hash(root: Path | None = None) -> str:
    root = root or Path(__file__).parent.parent
    return content_hash(
        {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*.py"))
        }
    )


def snapshot_model(plan: WorkerPlan, destination: Path) -> None:
    source = Path(plan.model_root)
    no_symlink_ancestors(source)
    actual = set()
    for directory, dirs, files in os.walk(source, followlinks=False):
        for name in [*dirs, *files]:
            p = Path(directory) / name
            if p.is_symlink():
                raise ValueError("WORKER_MODEL_UNSAFE_PATH")
        actual.update(str((Path(directory) / f).relative_to(source)) for f in files)
    if actual != {f.path for f in plan.model_files}:
        raise ValueError("WORKER_MODEL_MANIFEST_MISMATCH")
    destination.mkdir(mode=0o755)
    for item in plan.model_files:
        target = destination / item.path
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        descriptors = []
        try:
            fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            descriptors.append(fd)
            parts = Path(item.path).parts
            for component in parts[:-1]:
                fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                descriptors.append(fd)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            descriptors.append(fd)
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.getuid()
                or before.st_mode & 0o022
                or before.st_size != item.size_bytes
            ):
                raise ValueError("WORKER_MODEL_UNSAFE_FILE")
            digest = hashlib.sha256()
            count = 0
            with target.open("xb") as output:
                while chunk := os.read(fd, 1024 * 1024):
                    count += len(chunk)
                    if count > item.size_bytes:
                        raise ValueError("WORKER_MODEL_CHANGED")
                    digest.update(chunk)
                    output.write(chunk)
            after = os.fstat(fd)
            if (
                digest.hexdigest() != item.sha256
                or count != item.size_bytes
                or (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            ):
                raise ValueError("WORKER_MODEL_HASH_MISMATCH")
            target.chmod(0o444)
        finally:
            for fd in reversed(descriptors):
                os.close(fd)


def snapshot_engine(destination: Path, expected: str) -> None:
    source = Path(__file__).parent.parent
    destination.mkdir(mode=0o755)
    package = destination / "adaptive_agent_harness"
    for file in sorted(source.rglob("*.py")):
        relative = str(file.relative_to(source))
        data, _ = read_regular(
            source, relative, 4 * 1024**2, reject_hardlinks=True, expected_owner=os.getuid()
        )
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        with target.open("xb") as stream:
            stream.write(data)
        target.chmod(0o444)
    if implementation_hash(package) != expected:
        raise ValueError("WORKER_IMPLEMENTATION_CHANGED")
