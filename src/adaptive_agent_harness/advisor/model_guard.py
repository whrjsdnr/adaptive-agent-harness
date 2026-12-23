"""Streaming verification bound to held file identities; no model/package execution."""

import hashlib
import json
import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from adaptive_agent_harness.contracts.laya_worker import ModelVerificationBinding, VerifiedModelFile
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaPlan
from adaptive_agent_harness.harness._utils import no_symlink_ancestors

from .worker_diagnostics import StageObserver


def _identity(path: str, sha256: str, info: os.stat_result) -> VerifiedModelFile:
    return VerifiedModelFile(
        path=path,
        sha256=sha256,
        size_bytes=info.st_size,
        device=info.st_dev,
        inode=info.st_ino,
        mtime_ns=info.st_mtime_ns,
        ctime_ns=info.st_ctime_ns,
        mode=stat.S_IMODE(info.st_mode),
        uid=info.st_uid,
        nlink=info.st_nlink,
    )


def _open_beneath(root_fd: int, relative: str, stack: ExitStack) -> int:
    parts = Path(relative).parts
    if not parts or any(p in ("..", ".", "/") for p in parts) or Path(relative).is_absolute():
        raise ValueError("MODEL_GUARD_PATH_INVALID")
    parent = root_fd
    for part in parts[:-1]:
        parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        stack.callback(os.close, parent)
    fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


class VerifiedModelGuard:
    def __init__(
        self, root: Path, root_fd: int, binding: ModelVerificationBinding, descriptors: list[int]
    ) -> None:
        self.root, self.root_fd = root, root_fd
        self.binding, self.descriptors = binding, descriptors

    def check(self) -> None:
        """Recheck held descriptors and pathname identities without rehashing weights."""
        no_symlink_ancestors(self.root)
        current = self.root.stat()
        held = os.fstat(self.root_fd)
        if (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
            raise ValueError("MODEL_GUARD_ROOT_CHANGED")
        expected = {item.path for item in self.binding.files}
        actual = set()
        for directory, dirs, files in os.walk(self.root, followlinks=False):
            if any((Path(directory) / name).is_symlink() for name in dirs):
                raise ValueError("MODEL_GUARD_DIRECTORY_SYMLINK")
            for name in files:
                relative = str((Path(directory) / name).relative_to(self.root))
                if relative not in expected:
                    raise ValueError("MODEL_GUARD_EXTRA_FILE")
                actual.add(relative)
        if actual != expected:
            raise ValueError("MODEL_GUARD_FILE_SET_CHANGED")
        for item, fd in zip(self.binding.files, self.descriptors, strict=True):
            info = os.fstat(fd)
            if _identity(item.path, item.sha256, info).model_dump(
                exclude={"created_at"}
            ) != item.model_dump(exclude={"created_at"}):
                raise ValueError("MODEL_GUARD_FILE_CHANGED")
            with ExitStack() as stack:
                reopened = _open_beneath(self.root_fd, item.path, stack)
                info = os.fstat(reopened)
                if _identity(item.path, item.sha256, info).model_dump(
                    exclude={"created_at"}
                ) != item.model_dump(exclude={"created_at"}):
                    raise ValueError("MODEL_GUARD_PATH_CHANGED")


@contextmanager
def verified_model(
    plan: PersonalLayaPlan, model_root: str | Path, observer: StageObserver
) -> Iterator[VerifiedModelGuard]:
    """Keep fds through initialization/prediction; detect replacements before accepting output.

    This does not isolate a hostile process with the same UID. Laya still receives the
    expected SHA set and performs its own verification before parsing/loading.
    """
    root = Path(model_root)
    no_symlink_ancestors(root)
    stages = {
        "model.safetensors": "MODEL_WEIGHTS_HASH",
        "tokenizer/tokenizer.json": "MODEL_TOKENIZER_HASH",
    }
    with ExitStack() as stack:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root_fd)
        root_info = os.fstat(root_fd)
        files, descriptors = [], []
        for item in plan.model_files:
            with observer.stage(stages.get(item.path, "MODEL_CONFIG_HASH")):
                fd = _open_beneath(root_fd, item.path, stack)
                before = os.fstat(fd)
                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_nlink != 1
                    or before.st_uid != os.getuid()
                    or before.st_mode & 0o022
                    or before.st_size != item.size_bytes
                ):
                    raise ValueError("MODEL_GUARD_FILE_UNSAFE")
                with os.fdopen(os.dup(fd), "rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != item.sha256:
                    raise ValueError("MODEL_GUARD_HASH_CHANGED")
                first = _identity(item.path, digest, before)
                after = _identity(item.path, digest, os.fstat(fd))
                if first.model_dump(exclude={"created_at"}) != after.model_dump(
                    exclude={"created_at"}
                ):
                    raise ValueError("MODEL_GUARD_CHANGED_DURING_HASH")
                if item.path.endswith(".json") and item.path != "tokenizer/tokenizer.json":
                    if before.st_size > 65536:
                        raise ValueError("MODEL_GUARD_CONFIG_TOO_LARGE")
                    document = json.loads(os.pread(fd, before.st_size, 0))
                    if "auto_map" in document or document.get("trust_remote_code"):
                        raise ValueError("PERSONAL_LAYA_REMOTE_CODE_DENIED")
                files.append(after)
                descriptors.append(fd)
        binding = ModelVerificationBinding(
            root_device=root_info.st_dev, root_inode=root_info.st_ino, files=tuple(files)
        )
        guard = VerifiedModelGuard(root, root_fd, binding, descriptors)
        guard.check()
        yield guard
        guard.check()
