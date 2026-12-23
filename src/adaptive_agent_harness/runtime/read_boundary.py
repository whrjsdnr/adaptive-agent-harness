"""Hash-bound read checks for an explicitly approved CPython audit observer.

This stdlib-only module can be copied into a pinned diagnostic Driver. It never
installs an audit hook on import. Audit callbacks precede operations: their
success is UNKNOWN. Only this verifier's descriptor reads have measured outcomes.
The OS sandbox and readonly mounts remain mandatory; this is not a syscall guard.
"""

import errno
import hashlib
import json
import os
import stat
import sys
import threading
from collections.abc import Mapping


class ReadBoundary:
    """Exact files plus manifest-derived directory enumeration, default deny."""

    def __init__(
        self,
        files: Mapping[str, tuple[str, int, str]],
        *,
        max_events: int = 128,
        max_validation_bytes: int = 16 * 1024**2,
    ) -> None:
        self.files = dict(files)
        self.directories: set[str] = set()
        for path, (digest, size, source) in self.files.items():
            if (
                self.normalize(path) != path
                or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or type(size) is not int
                or size < 0
                or source not in {"RUNTIME", "HOOK", "WHEEL"}
            ):
                raise ValueError("INVALID_EXACT_READ_MANIFEST")
            parent = os.path.dirname(path)
            while parent != "/":
                self.directories.add(parent)
                parent = os.path.dirname(parent)
        self.events: list[dict] = []
        self.max_events = max_events
        self.max_validation_bytes = max_validation_bytes
        self.validation_bytes = 0
        self.overflow = False
        self._log_bytes = 0
        self._local = threading.local()

    @classmethod
    def from_runtime_manifest(
        cls,
        body: bytes,
        approved_sha256: str,
        *,
        runtime_root: str,
        hook_files: Mapping[str, tuple[str, int, str]],
    ) -> "ReadBoundary":
        """A changed manifest cannot reuse an earlier approval fingerprint."""
        if hashlib.sha256(body).hexdigest() != approved_sha256:
            raise ValueError("RUNTIME_MANIFEST_APPROVAL_MISMATCH")
        if cls.normalize(runtime_root) != runtime_root or runtime_root == "/":
            raise ValueError("EXACT_RUNTIME_ROOT_REQUIRED")
        manifest = json.loads(body)
        files = {}
        for relative, item in manifest["files"].items():
            path = runtime_root + "/" + relative
            if relative.startswith("/") or cls.normalize(path) != path:
                raise ValueError("UNSAFE_RUNTIME_MANIFEST_PATH")
            files[path] = (item["sha256"], item["size_bytes"], "RUNTIME")
        if set(files) & set(hook_files):
            raise ValueError("OVERLAPPING_RUNTIME_HOOK_MANIFEST")
        if any(item[2] not in {"HOOK", "WHEEL"} for item in hook_files.values()):
            raise ValueError("SEPARATE_HOOK_MANIFEST_REQUIRED")
        return cls(files | dict(hook_files))

    @property
    def is_verifying(self) -> bool:
        return getattr(self._local, "verifying", False)

    @staticmethod
    def normalize(path: object) -> str | None:
        # Reject, rather than resolve, traversal and alternative spellings.
        if (
            type(path) is not str
            or not path.startswith("/")
            or path.startswith("//")
            or len(path) > 4096
        ):
            return None
        if "\x00" in path or "\\" in path or any(p in {".", ".."} for p in path.split("/")):
            return None
        if os.path.normpath(path) != path:
            return None
        return path

    def _entry(self, path: object, operation: str, origin: str) -> dict:
        if len(self.events) >= self.max_events:
            self.overflow = True
            raise PermissionError(errno.EACCES, "READ_EVENT_BUDGET")
        normalized = self.normalize(path)
        # Unknown caller-provided paths can contain secrets. Log only a digest.
        visible = (
            normalized in self.files
            or normalized in self.directories
            or self._cache_source(normalized) is not None
        )
        entry = {
            "operation": operation,
            "normalized_path": normalized if visible else None,
            "requested_path_sha256": hashlib.sha256(
                path.encode("utf-8", errors="replace") if type(path) is str else b"NON_STRING_PATH"
            ).hexdigest(),
            "manifest_match": normalized in self.files,
            "source": self.files[normalized][2] if normalized in self.files else "UNAPPROVED",
            "origin": origin,
            "decision": "DENY",
            "reason": "NON_CANONICAL_PATH" if normalized is None else "NOT_IN_MANIFEST",
            "request_read_succeeded": None,
            "verifier_read_succeeded": None,
            "validation_read_succeeded": False,
            "validation_errno": None,
        }
        # Reserve headroom for fixed outcome fields added after validation.
        cost = len(json.dumps(entry).encode()) + 256
        if self._log_bytes + cost > 32768:
            self.overflow = True
            raise PermissionError(errno.EACCES, "READ_LOG_BYTE_BUDGET")
        self._log_bytes += cost
        self.events.append(entry)
        return entry

    @staticmethod
    def _open(path: str, directory: bool = False) -> int:
        """Traverse every component with directory fds; never follow a symlink."""
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parts = path.split("/")[1:]
            for index, part in enumerate(parts):
                is_dir = index < len(parts) - 1 or directory
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                if is_dir:
                    flags |= os.O_DIRECTORY
                child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            result, descriptor = descriptor, -1
            return result
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def _cache_source(self, path: str | None) -> str | None:
        if path is None:
            return None
        parent, name = os.path.split(path)
        if os.path.basename(parent) != "__pycache__" or not name.endswith(".pyc"):
            return None
        module = name.split(".", 1)[0]
        if name not in {
            module + ".cpython-312.pyc",
            module + ".cpython-312.opt-1.pyc",
            module + ".cpython-312.opt-2.pyc",
        }:
            return None
        source = os.path.join(os.path.dirname(parent), module + ".py")
        if source not in self.files or self.files[source][2] not in {"RUNTIME", "HOOK"}:
            return None
        return source

    def _missing_cache(self, path: str) -> bool:
        # A denied, absent pyc lookup may fall back to an approved source file.
        # Never grant a read to a pyc not in the manifest, even if it appears later.
        if self._cache_source(path) is None:
            return False
        try:
            descriptor = self._open(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        else:
            os.close(descriptor)
            return False

    def read_bytes(self, path: str, *, origin: str = "OBSERVER_VERIFICATION") -> bytes:
        """Return only bytes verified on the same fd; never expose them in logs."""
        entry = self._entry(path, "VERIFIED_READ", origin)
        previous = getattr(self._local, "verifying", False)
        self._local.verifying = True
        try:
            body = self._verify(path, entry)
            entry["request_read_succeeded"] = True
            return body
        except OSError:
            entry["request_read_succeeded"] = False
            raise
        finally:
            self._local.verifying = previous

    def _verify(self, path: object, entry: dict) -> bytes:
        normalized = self.normalize(path)
        if normalized not in self.files:
            if normalized is not None and self._missing_cache(normalized):
                entry["reason"] = "MISSING_BYTECODE_CACHE_DENIED"
                entry["validation_errno"] = errno.ENOENT
                raise FileNotFoundError(errno.ENOENT, entry["reason"])
            raise PermissionError(errno.EACCES, entry["reason"])
        digest, size, _ = self.files[normalized]
        if self.validation_bytes + size > self.max_validation_bytes:
            entry["reason"] = "READ_BYTE_BUDGET"
            raise PermissionError(errno.EACCES, entry["reason"])
        descriptor = None
        try:
            descriptor = self._open(normalized)
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                entry["reason"] = "REGULAR_SINGLE_LINK_REQUIRED"
                raise PermissionError(errno.EACCES, entry["reason"])
            if before.st_mode & 0o222:
                entry["reason"] = "READONLY_FILE_REQUIRED"
                raise PermissionError(errno.EACCES, entry["reason"])
            if before.st_size != size:
                entry["reason"] = "SIZE_MISMATCH"
                raise PermissionError(errno.EACCES, entry["reason"])
            chunks = []
            remaining = size + 1
            while remaining:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
                self.validation_bytes += len(chunk)
            body = b"".join(chunks)
            entry["verifier_read_succeeded"] = True
            after = os.fstat(descriptor)

            def signature(st):
                return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

            if signature(before) != signature(after) or after.st_nlink != 1:
                entry["reason"] = "FILE_CHANGED_DURING_VALIDATION"
                raise PermissionError(errno.EACCES, entry["reason"])
            if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
                entry["reason"] = "HASH_MISMATCH"
                raise PermissionError(errno.EACCES, entry["reason"])
            entry.update(
                decision="ALLOW", reason="EXACT_HASH_VERIFIED", validation_read_succeeded=True
            )
            return body
        except OSError as exc:
            entry["validation_errno"] = exc.errno
            if entry["verifier_read_succeeded"] is None:
                entry["verifier_read_succeeded"] = False
            if entry["reason"] == "NOT_IN_MANIFEST":
                entry["reason"] = "PATH_OPEN_OR_VALIDATION_FAILED"
            raise
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def origin(self) -> str:
        """Best effort call stack category, never an authenticated caller identity."""
        frame = sys._getframe(1)
        for _ in range(12):
            if frame is None:
                break
            name = frame.f_code.co_filename
            if name in self.files:
                return self.files[name][2]
            if name.startswith("<frozen importlib"):
                return "PYTHON_IMPORT"
            if name.startswith("<frozen codecs"):
                return "CODEC"
            frame = frame.f_back
        return "UNATTRIBUTED"

    def audit(self, event: str, args: tuple) -> None:
        """Pre-operation check. Reentrant verifier I/O is trusted and scoped per thread."""
        if event not in {"open", "os.listdir", "os.scandir"} or getattr(
            self._local, "verifying", False
        ):
            return
        self._local.verifying = True
        entry = None
        try:
            path = args[0] if args else None
            entry = self._entry(path, event, self.origin())
            if event == "open":
                mode = args[1] if len(args) > 1 else None
                flags = args[2] if len(args) > 2 else 0
                if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                    type(flags) is int
                    and (
                        flags & os.O_ACCMODE != os.O_RDONLY
                        or flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND)
                    )
                ):
                    entry["reason"] = "WRITE_FORBIDDEN"
                    raise PermissionError(errno.EACCES, entry["reason"])
                self._verify(path, entry)
            else:
                normalized = self.normalize(path)
                if normalized not in self.directories:
                    raise PermissionError(errno.EACCES, entry["reason"])
                descriptor = self._open(normalized, directory=True)
                os.close(descriptor)
                entry.update(decision="ALLOW", reason="MANIFEST_ANCESTOR_DIRECTORY")
        except OSError:
            if entry is not None:
                entry["request_read_succeeded"] = False
            raise
        finally:
            self._local.verifying = False
