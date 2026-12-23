"""COPY-only runtime assembly data and explicit local PX4 image qualification."""

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4 import PX4LocalRuntimeImage
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.px4_runtime_bundle import resolve_image_file
from adaptive_agent_harness.porting.px4_runtime_finalization import (
    finalized_runtime_environment,
    inspect_finalization_export,
    verify_finalized_runtime_tree,
)

LOCAL_BASE_REFERENCE = (
    r"aah-px4-installed(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?@sha256:[0-9a-f]{64}"
)


def pinned_local_base_reference(image: dict, expected_id: str) -> str:
    """Select an existing local tag AND immutable digest; never tag, pull or build.

    Selection is not full base qualification or proof of BuildKit resolution.
    This installed PX4 base uses the same ID and OCI descriptor digest.
    """
    if (
        re.fullmatch(r"sha256:[0-9a-f]{64}", expected_id) is None
        or image.get("Id") != expected_id
        or image.get("Descriptor", {}).get("digest") != expected_id
        or "aah-px4-installed@" + expected_id not in image.get("RepoDigests", [])
    ):
        raise ValueError("PX4_LOCAL_BASE_IDENTITY_CHANGED")
    for tag in sorted(image.get("RepoTags", [])):
        reference = tag + "@" + expected_id
        if re.fullmatch(LOCAL_BASE_REFERENCE, reference):
            return reference
    raise ValueError("PX4_LOCAL_BASE_TAG_MISSING")


def runtime_context_inventory(root: Path) -> dict:
    rows = inspect_finalization_export(root, owner_uid=os.getuid())
    for name, row in rows.items():
        if row["kind"] != "symlink":
            row["mode"] = (root / name).stat().st_mode & 0o7777
    return rows


def prepare_runtime_image_context(
    export: Path, manifest: dict, materials: Path, destination: Path, *, base_reference: str
) -> dict:
    """Copy verified artifacts into a fresh context; never build or invoke tools."""
    if verify_finalized_runtime_tree(export, owner_uid=os.getuid()) != manifest["records"]:
        raise ValueError("PX4_EXPORT_MANIFEST_CHANGED")
    no_symlink_ancestors(destination)
    if destination.exists():
        raise ValueError("PX4_CONTEXT_ALREADY_EXISTS")
    recipe, _ = read_regular(materials, "Dockerfile.runtime", 65536, reject_hardlinks=True)
    lines = recipe.decode().splitlines()
    if (
        not lines
        or sum(line.startswith("FROM ") for line in lines) != 1
        or lines[0] != "FROM " + manifest["image_id"]
        or any(
            line.split(" ", 1)[0] not in {"FROM", "COPY", "ENV", "USER", "WORKDIR", "ENTRYPOINT"}
            for line in lines
        )
    ):
        raise ValueError("PX4_COPY_ONLY_RECIPE_REQUIRED")
    copies = [line for line in lines if line.startswith("COPY ")]
    if copies != [
        "COPY --chown=0:0 runtime/ /opt/aah-runtime/",
        "COPY --chown=0:0 px4_ros2/ /opt/px4_ros2/",
        "COPY --chown=0:0 agent/ /opt/agent/",
        "COPY --chown=0:0 ros2_policy_probe.py /opt/harness/ros2_policy_probe.py",
        "COPY --chown=0:0 launchers/ /usr/local/bin/",
    ] or lines[-3:] != ["USER 65532:65532", "WORKDIR /work", "ENTRYPOINT []"]:
        raise ValueError("PX4_COPY_DESTINATIONS_CHANGED")
    if re.fullmatch(LOCAL_BASE_REFERENCE, base_reference) is None:
        raise ValueError("PX4_LOCAL_BASE_REPODIGEST_REQUIRED")
    # The reviewed installed image uses its OCI manifest digest as this local ID.
    if base_reference.split("@", 1)[1] != manifest["image_id"]:
        raise ValueError("PX4_LOCAL_BASE_IDENTITY_MISMATCH")
    lines[0] = "FROM " + base_reference
    destination.mkdir(mode=0o700)
    for name in ("runtime", "px4_ros2"):
        shutil.copytree(export / name, destination / name, symlinks=True)
    for name in ("agent", "launchers"):
        # Verify bounded, regular source material before copying it.
        for path in (materials / name).rglob("*"):
            if path.is_file() or path.is_symlink():
                read_regular(
                    materials,
                    path.relative_to(materials).as_posix(),
                    1024**2,
                    reject_hardlinks=True,
                )
        shutil.copytree(materials / name, destination / name)
    raw, _ = read_regular(materials, "ros2_policy_probe.py", 65536, reject_hardlinks=True)
    (destination / "ros2_policy_probe.py").write_bytes(raw)
    (destination / "Dockerfile.runtime").write_text("\n".join([*lines, "CMD []", ""]))
    for path in destination.rglob("*"):
        if path.is_symlink():
            continue
        executable = (
            path.parent == destination / "runtime/bin" or path.parent == destination / "launchers"
        )
        path.chmod(0o555 if path.is_dir() or executable else 0o444)
    return runtime_context_inventory(destination)


def runtime_image_labels(proof: PX4LocalRuntimeImage) -> dict[str, str]:
    return {
        "org.adaptive-harness.px4.base": proof.base_image_id,
        "org.adaptive-harness.px4.bundle": proof.bundle_manifest_sha256,
        "org.adaptive-harness.px4.context": proof.context_sha256,
        "org.adaptive-harness.px4.recipe": proof.recipe_sha256,
        "org.adaptive-harness.px4.firmware": proof.firmware_revision,
        "org.adaptive-harness.px4.messages": proof.messages_revision,
        "org.adaptive-harness.px4.policy": proof.runtime_policy_sha256,
    }


def verify_local_runtime_image(image: dict, proof: PX4LocalRuntimeImage) -> None:
    """Actual image metadata must attest the declared immutable local identity."""
    config = image.get("Config", {})
    layers = image.get("RootFS", {}).get("Layers", [])
    prefix = list(proof.base_rootfs_diff_ids)
    env = dict(row.split("=", 1) for row in config.get("Env", []) if "=" in row)
    expected_env = finalized_runtime_environment()
    if (
        image.get("Id") != proof.image_id
        or image.get("Descriptor", {}).get("digest") != proof.manifest_digest
        or proof.reference not in image.get("RepoDigests", [])
        or image.get("Os") != "linux"
        or image.get("Architecture") != "amd64"
        or len(layers) <= len(prefix)
        or layers[: len(prefix)] != prefix
        or config.get("User") != "65532:65532"
        or config.get("WorkingDir") != "/work"
        or config.get("Entrypoint") not in (None, [])
        or config.get("Cmd") not in (None, [])
        or config.get("Volumes")
        or config.get("OnBuild")
        or config.get("Labels", {}).get("org.adaptive-harness.install.base")
        != proof.upstream_base_digest
        or any(config.get("Labels", {}).get(k) != v for k, v in runtime_image_labels(proof).items())
        or content_hash(expected_env) != proof.environment_sha256
        or any(env.get(k) != v for k, v in expected_env.items())
    ):
        raise ValueError("PX4_LOCAL_IMAGE_PROVENANCE_UNVERIFIED")


def approved_runtime_build_request(
    root: Path, inventory: dict, plan: dict, approval: IntegrationApproval
) -> tuple[str, bytes]:
    """Return a bounded Engine BuildKit request only after exact new BUILD consent."""
    approval.require(IntegrationAction.BUILD, content_hash(plan))
    if approval.review_sha256 is None or plan.get("kind") != "PX4_RUNTIME_COPY_ONLY":
        raise ValueError("PX4_RUNTIME_EXACT_REVIEW_REQUIRED")
    return runtime_image_build_request(root, inventory, plan)


def runtime_image_build_request(root: Path, inventory: dict, plan: dict) -> tuple[str, bytes]:
    """Encode immutable data for review. No transport, grants or Docker calls."""
    if plan.get("kind") != "PX4_RUNTIME_COPY_ONLY":
        raise ValueError("PX4_RUNTIME_BUILD_PLAN_REQUIRED")
    run = str(UUID(plan["run_id"]))
    if (
        runtime_context_inventory(root) != inventory
        or content_hash(inventory) != plan["context_sha256"]
    ):
        raise ValueError("PX4_RUNTIME_CONTEXT_CHANGED")
    recipe, _ = read_regular(root, "Dockerfile.runtime", 65536, reject_hardlinks=True)
    base_reference = plan.get("base_reference", "")
    if (
        re.fullmatch(LOCAL_BASE_REFERENCE, base_reference) is None
        or recipe.splitlines()[0] != ("FROM " + base_reference).encode()
    ):
        raise ValueError("PX4_EXACT_LOCAL_FROM_REQUIRED")
    if hashlib.sha256(recipe).hexdigest() != plan["recipe_sha256"]:
        raise ValueError("PX4_RUNTIME_RECIPE_CHANGED")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, row in sorted(inventory.items()):
            member = tarfile.TarInfo(name)
            member.uid = member.gid = 0
            if row["kind"] == "directory":
                member.type = tarfile.DIRTYPE
                member.mode = row["mode"]
                tar.addfile(member)
            elif row["kind"] == "symlink":
                member.type = tarfile.SYMTYPE
                member.linkname = row["target"]
                member.mode = 0o777
                tar.addfile(member)
            else:
                raw, mode = read_regular(root, name, 128 * 1024**2, reject_hardlinks=True)
                if hashlib.sha256(raw).hexdigest() != row["sha256"] or mode & 0o7777 != row["mode"]:
                    raise ValueError("PX4_CONTEXT_FILE_CHANGED_DURING_UPLOAD")
                member.size, member.mode = len(raw), row["mode"]
                tar.addfile(member, io.BytesIO(raw))
            if buffer.tell() > 512 * 1024**2:
                raise ValueError("PX4_RUNTIME_UPLOAD_TOO_LARGE")
    query = urlencode(
        {
            "version": "2",
            "t": "aah-px4-runtime:" + run,
            "dockerfile": "Dockerfile.runtime",
            "platform": "linux/amd64",
            "pull": "0",
            "networkmode": "none",
            "rm": "1",
            "forcerm": "1",
            "labels": json.dumps(plan["image_labels"], sort_keys=True),
        }
    )
    return "/v1.52/build?" + query, buffer.getvalue()


def verify_runtime_image_archive(
    archive: Path,
    proof: PX4LocalRuntimeImage,
    inventory: dict,
    *,
    deadline: float,
    observe: Callable[[], None] | None = None,
    strict_metadata: bool = False,
    read_rate_bytes_per_second: int | None = None,
) -> dict:
    """Verify OCI blob/diff IDs and every newly copied runtime byte/link/mode.

    Never extract a tar path onto the host. Base layers are immutable provenance;
    only new COPY layers may supply the five reviewed runtime destinations.
    """
    no_symlink_ancestors(archive)
    if archive.stat().st_size > 4 * 1024**3:
        raise ValueError("PX4_IMAGE_ARCHIVE_TOO_LARGE")
    destinations = {
        "runtime": "opt/aah-runtime",
        "px4_ros2": "opt/px4_ros2",
        "agent": "opt/agent",
        "launchers": "usr/local/bin",
        "ros2_policy_probe.py": "opt/harness/ros2_policy_probe.py",
    }
    expected = {}
    expected_directories = set()
    payload_directory_modes = {}
    observed_directories = set()
    for name, row in inventory.items():
        if row["kind"] == "symlink":
            resolve_image_file(inventory, "/" + name)
        head, _, tail = name.partition("/")
        if head in destinations:
            target = destinations[head] + ("/" + tail if tail else "")
            if row["kind"] == "directory":
                expected_directories.add(target)
                # COPY source/ copies its contents. The destination root is a
                # builder-created directory; nested source directories keep modes.
                payload_directory_modes[target] = row["mode"] if tail else 0o755
            else:
                expected[target] = row
    for name in (*expected, *expected_directories):
        expected_directories.update(str(p) for p in Path(name).parents if str(p) != ".")
    observed = {}
    budget = {"decoded": 0, "members": 0}
    rate_started, rate_bytes = time.monotonic(), 0
    if read_rate_bytes_per_second is not None and (
        type(read_rate_bytes_per_second) is not int or read_rate_bytes_per_second <= 0
    ):
        raise ValueError("PX4_ARCHIVE_READ_RATE_INVALID")

    def pace(size):
        nonlocal rate_bytes
        if read_rate_bytes_per_second is None:
            return
        rate_bytes += size
        due = rate_started + rate_bytes / read_rate_bytes_per_second
        while time.monotonic() < due:
            if observe is not None:
                observe()
            if time.monotonic() >= deadline:
                raise TimeoutError("PX4_ARCHIVE_VERIFICATION_DEADLINE")
            time.sleep(max(0, min(0.05, due - time.monotonic())))

    class DigestReader:
        def __init__(self, stream):
            self.stream, self.digest = stream, hashlib.sha256()

        def read(self, size=-1):
            if observe is not None:
                observe()
            if time.monotonic() >= deadline:
                raise TimeoutError("PX4_ARCHIVE_VERIFICATION_DEADLINE")
            data = self.stream.read(size)
            pace(len(data))
            budget["decoded"] += len(data)
            if budget["decoded"] > 8 * 1024**3:
                raise ValueError("PX4_ARCHIVE_DECODE_LIMIT")
            self.digest.update(data)
            return data

    with tarfile.open(archive) as outer:
        members = outer.getmembers()
        table = {m.name: m for m in members}
        if len(table) != len(members) or len(table) > 256:
            raise ValueError("PX4_OCI_ARCHIVE_DUPLICATE_OR_SIZE")

        def blob(digest, maximum=None):
            if not digest.startswith("sha256:") or len(digest) != 71:
                raise ValueError("PX4_OCI_DIGEST_INVALID")
            name = "blobs/sha256/" + digest[7:]
            member = table.get(name)
            if member is None or not member.isfile() or (maximum and member.size > maximum):
                raise ValueError("PX4_OCI_BLOB_MISSING_OR_INVALID")
            with outer.extractfile(member) as stream:
                actual = hashlib.sha256()
                while chunk := stream.read(1024**2):
                    pace(len(chunk))
                    if time.monotonic() >= deadline:
                        raise TimeoutError("PX4_ARCHIVE_VERIFICATION_DEADLINE")
                    if observe is not None:
                        observe()
                    actual.update(chunk)
                if actual.hexdigest() != digest[7:]:
                    raise ValueError("PX4_OCI_BLOB_HASH_MISMATCH")
            return outer.extractfile(member)

        with blob(proof.manifest_digest, 1024**2) as stream:
            manifest = json.load(stream)
        with blob(manifest["config"]["digest"], 1024**2) as stream:
            config = json.load(stream)
        layers, diffids = manifest["layers"], config["rootfs"]["diff_ids"]
        prefix = list(proof.base_rootfs_diff_ids)
        if (
            len(layers) != len(diffids)
            or diffids[: len(prefix)] != prefix
            or len(layers) <= len(prefix)
        ):
            raise ValueError("PX4_OCI_LAYER_LINEAGE_CHANGED")
        for number, descriptor in enumerate(layers):
            raw = blob(descriptor["digest"])
            media = descriptor["mediaType"]
            if media in {
                "application/vnd.oci.image.layer.v1.tar+gzip",
                "application/vnd.docker.image.rootfs.diff.tar.gzip",
            }:
                decoded = gzip.GzipFile(fileobj=raw)
            elif media in {
                "application/vnd.oci.image.layer.v1.tar",
                "application/vnd.docker.image.rootfs.diff.tar",
            }:
                decoded = raw
            else:
                raw.close()
                raise ValueError("PX4_OCI_LAYER_MEDIA_TYPE_UNSUPPORTED")
            stream = DigestReader(decoded)
            if number >= len(prefix):
                with tarfile.open(fileobj=stream, mode="r|") as layer:
                    for member in layer:
                        budget["members"] += 1
                        if budget["members"] > 30000:
                            raise ValueError("PX4_COPY_LAYER_COUNT_EXCEEDED")
                        if member.name in (".", "./") and member.isdir():
                            if member.uid != 0 or member.gid != 0 or member.mode & 0o022:
                                raise ValueError("PX4_COPY_ROOT_INVALID")
                            continue
                        name = member.name.removeprefix("./").rstrip("/")
                        path = Path(name)
                        if (
                            path.is_absolute()
                            or ".." in path.parts
                            or str(path) != name
                            or ".wh." in path.name
                        ):
                            raise ValueError("PX4_COPY_LAYER_PATH_REJECTED")
                        # The fixed recipe's USER 65532:65532 followed by
                        # WORKDIR /work creates this empty directory as that user.
                        # It is not a COPY payload and cannot supply runtime files.
                        if name == "work":
                            if (
                                not member.isdir()
                                or member.uid != 65532
                                or member.gid != 65532
                                or member.mode != 0o755
                                or member.size != 0
                            ):
                                raise ValueError("PX4_WORK_DIRECTORY_INVALID")
                            continue
                        if member.uid != 0 or member.gid != 0:
                            raise ValueError("PX4_COPY_OWNER_INVALID")
                        if member.isdir():
                            if name not in expected_directories or member.mode & 0o022:
                                raise ValueError("PX4_COPY_DIRECTORY_WRITABLE")
                            if strict_metadata and name in payload_directory_modes:
                                if member.mode != payload_directory_modes[name]:
                                    raise ValueError("PX4_COPY_DIRECTORY_MODE_CHANGED:" + name)
                                observed_directories.add(name)
                            continue
                        if name not in expected:
                            raise ValueError("PX4_UNREVIEWED_IMAGE_FILE:" + name)
                        row = expected[name]
                        if strict_metadata and name in observed:
                            raise ValueError("PX4_COPY_DUPLICATE_PAYLOAD:" + name)
                        if member.issym() and row["kind"] == "symlink":
                            if strict_metadata and member.mode != 0o777:
                                raise ValueError("PX4_COPY_SYMLINK_MODE_CHANGED:" + name)
                            actual = {"kind": "symlink", "target": member.linkname}
                            wanted = {"kind": "symlink", "target": row["target"]}
                        elif member.isfile() and row["kind"] == "regular":
                            if member.size != row["bytes"] or member.size > 128 * 1024**2:
                                raise ValueError("PX4_COPY_SIZE_CHANGED")
                            with layer.extractfile(member) as data:
                                digest = hashlib.file_digest(data, "sha256").hexdigest()
                            actual = {"kind": "regular", "sha256": digest, "mode": member.mode}
                            wanted = {
                                "kind": "regular",
                                "sha256": row["sha256"],
                                "mode": row["mode"],
                            }
                        else:
                            raise ValueError("PX4_COPY_TYPE_OR_HARDLINK_INVALID")
                        if actual != wanted:
                            raise ValueError("PX4_IMAGE_CONTENT_OR_MODE_CHANGED:" + name)
                        observed[name] = actual
            while stream.read(1024**2):
                pass
            if "sha256:" + stream.digest.hexdigest() != diffids[number]:
                raise ValueError("PX4_IMAGE_DIFF_ID_MISMATCH")
            decoded.close()
            raw.close()
    if set(observed) != set(expected):
        raise ValueError("PX4_IMAGE_COPIED_FILE_SET_INCOMPLETE")
    if strict_metadata and observed_directories != set(payload_directory_modes):
        raise ValueError("PX4_IMAGE_COPIED_DIRECTORY_SET_INCOMPLETE")
    return {
        "verified_copied_files_and_links": len(observed),
        "layers": len(layers),
        "base_layers": len(prefix),
        "strict_metadata": strict_metadata,
        "read_rate_bytes_per_second": read_rate_bytes_per_second,
        "verified_payload_directories": len(observed_directories),
        "decoded_bytes": budget["decoded"],
        "base_scope": "Pinned inherited layers; installed build dependencies are retained, not removed.",
    }
