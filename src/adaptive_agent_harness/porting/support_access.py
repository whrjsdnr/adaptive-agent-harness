"""Pre-create DAC checks for the read-only /opt/harness mount; no chmod or chown."""

import hashlib
import json
import stat
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular


def permits(mode: int, owner: int, group: int, uid: int, gid: int, bits: int) -> bool:
    """No root bypass, supplementary groups, ACL or userns assumptions."""
    shift = 6 if uid == owner else 3 if gid == group else 0
    return ((mode >> shift) & bits) == bits


def inspect_support_access(
    root: Path,
    files: dict[str, str],
    *,
    uid: int,
    gid: int,
    mount_target: str,
    readonly: bool,
    read_only_rootfs: bool,
    guest_ancestors: dict[str, bool],
) -> dict:
    root = root.absolute()
    no_symlink_ancestors(root)
    if mount_target != "/opt/harness" or not readonly or not read_only_rootfs:
        raise ValueError("SUPPORT_MOUNT_CONTRACT_INVALID")
    if set(guest_ancestors) != {"/", "/opt"} or not all(guest_ancestors.values()):
        raise ValueError("SUPPORT_GUEST_ANCESTOR_TRAVERSE_UNKNOWN_OR_DENIED")
    metadata = {}

    def check(path, directory=False, executable=False):
        no_symlink_ancestors(path)
        s = path.lstat()
        mode = stat.S_IMODE(s.st_mode)
        if directory and not stat.S_ISDIR(s.st_mode):
            raise ValueError("SUPPORT_DIRECTORY_REQUIRED")
        if not directory and (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1):
            raise ValueError("SUPPORT_REGULAR_SINGLE_LINK_REQUIRED")
        required = 1 if directory else 5 if executable else 4
        if not permits(mode, s.st_uid, s.st_gid, uid, gid, required):
            raise ValueError("SUPPORT_GUEST_DAC_DENIED:" + str(path.relative_to(root)))
        if mode & 0o022:
            raise ValueError("SUPPORT_UNTRUSTED_WRITE_PERMISSION")
        metadata[str(path.relative_to(root))] = dict(
            uid=s.st_uid, gid=s.st_gid, mode=mode, device=s.st_dev, inode=s.st_ino, links=s.st_nlink
        )

    check(root, directory=True)
    for name, digest in files.items():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("SUPPORT_RELATIVE_PATH_REQUIRED")
        for parent in reversed(path.parents):
            if str(parent) != ".":
                check(root / parent, directory=True)
        check(root / path, executable=name == "gz")
        raw, _ = read_regular(root, name, 65536, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("SUPPORT_FILE_HASH_CHANGED")
    return {
        "uid": uid,
        "gid": gid,
        "mount_target": mount_target,
        "readonly": readonly,
        "read_only_rootfs": read_only_rootfs,
        "guest_ancestors": guest_ancestors,
        "metadata": metadata,
        "host_ancestor_policy": "Host paths are checked for symlinks; guest sees the bind root, not host private ancestors",
    }


def verify_scope_support_access(scope) -> dict:
    """Same-image historical UID access proves immutable guest ancestors, not this mount."""
    receipt = Path(scope.support_ancestor_receipt_path)
    raw, _ = read_regular(receipt.parent, receipt.name, 1048576, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != scope.support_ancestor_receipt_sha256:
        raise ValueError("SUPPORT_ANCESTOR_PROOF_CHANGED")
    proof = json.loads(raw)
    state = proof.get("container_state") or {}
    config = state.get("Config") or {}
    if (
        proof.get("status") != "LIVE_VALIDATED"
        or proof.get("first_failure")
        or proof.get("cleanup_failure")
        or state.get("Image") != scope.profile.local_runtime.image_id
        or config.get("User")
        != f"{scope.specification.security.user_id}:{scope.specification.security.group_id}"
        or config.get("WorkingDir") != "/work"
    ):
        raise ValueError("SUPPORT_SAME_IMAGE_UID_ANCESTOR_PROOF_INVALID")
    result = inspect_support_access(
        Path(scope.support_root),
        scope.support_sha256,
        uid=scope.specification.security.user_id,
        gid=scope.specification.security.group_id,
        mount_target="/opt/harness",
        readonly=True,
        read_only_rootfs=scope.specification.security.read_only_rootfs_compatible.value is True,
        guest_ancestors={"/": True, "/opt": True},
    )
    result["ancestor_receipt_sha256"] = scope.support_ancestor_receipt_sha256
    if scope.support_access_sha256 != content_hash(result):
        raise ValueError("SUPPORT_ACCESS_METADATA_CHANGED")
    return result


def prepare_support_copy(destination: Path, files: dict[str, bytes]) -> None:
    """Create only a fresh flat execution copy; never chmod an original/ancestor tree."""
    no_symlink_ancestors(destination.absolute())
    if not files or len(files) > 16 or any(Path(n).name != n or n in {".", ".."} for n in files):
        raise ValueError("SUPPORT_COPY_FLAT_FILES_REQUIRED")
    if any(len(raw) > 65536 for raw in files.values()):
        raise ValueError("SUPPORT_COPY_FILE_LIMIT")
    destination.mkdir(mode=0o700)
    for name, raw in files.items():
        with (destination / name).open("xb") as stream:
            stream.write(raw)
        (destination / name).chmod(0o555 if name == "gz" else 0o444)
    destination.chmod(0o555)
