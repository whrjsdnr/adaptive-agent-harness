"""Phase20E read-only closure diagnostics; never install, import or execute Agent payloads."""

import argparse
import hashlib
import json
import posixpath
import zipfile
from pathlib import Path

from scripts import drone_wheel_review as dr
from scripts import vision_wheel_acquisition as wheels

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.oci_rootfs import inspect_native_diagnostic as inspect_native
from adaptive_agent_harness.porting.oci_rootfs import parse_readelf_fields
from adaptive_agent_harness.porting.wheel_policy import (
    classify_credential_contexts as classify_content,
)

# Legacy script API; implementation now belongs to the reusable Backend.
parse_readelf = parse_readelf_fields

PRIOR = Path("artifacts/phase20d-overnight-20261102/metadata-normalization-recovery")


def save(root, name, value):
    path = root / name
    with path.open("x") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def normalize_origin(consumer, entry):
    """Virtual site-packages paths only. This never grants a Loader exception."""
    if not entry or entry.startswith("/"):
        raise ValueError("ORIGIN_ABSOLUTE_OR_EMPTY")
    expanded = entry.replace("${ORIGIN}", "$ORIGIN")
    if not (expanded == "$ORIGIN" or expanded.startswith("$ORIGIN/")):
        raise ValueError("ORIGIN_UNSUPPORTED_TOKEN")
    normalized = posixpath.normpath(
        posixpath.join(posixpath.dirname(consumer), expanded[7:].lstrip("/"))
    )
    if normalized == ".." or normalized.startswith("../") or "$" in normalized:
        raise ValueError("ORIGIN_ESCAPE")
    return normalized


def inputs():
    review = PRIOR / "review-final/execution-approval-request.json"
    if wheels.sha(review) != "0069467dd49a74ca09ad2833af15aa026d019fe1457b0afa2117ea57b6444a8b":
        raise ValueError("CLOSURE_PREVIOUS_REVIEW_CHANGED")
    scope = json.loads(review.read_bytes())["scope"]
    execution = PRIOR / "review-final/execution"
    proof = wheels.restore(execution)
    result = json.loads((execution / "final-report.json").read_bytes())
    if (
        result["status"] != "COMPLETED_QUARANTINE_DIAGNOSTICS_ONLY"
        or proof["audit"]["events"] != 65
        or result["requests_used"] != 15
    ):
        raise ValueError("CLOSURE_PREVIOUS_SESSION_CHANGED")
    cached = {ref["artifact"]["name"]: Path(ref["path"]) for ref in scope["reused_artifacts"]}
    return [
        (r, cached.get(r["artifact"]["name"], execution / "quarantine" / r["artifact"]["filename"]))
        for r in result["reports"]
    ], proof


def prepare(root):
    root = root.absolute()
    if not root.is_relative_to(Path.cwd() / "artifacts"):
        raise ValueError("CLOSURE_OUTPUT_ROOT")
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    no_symlink_ancestors(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    scratch = root / "scratch"
    scratch.mkdir(mode=0o700)
    sources, proof = inputs()
    save(root, "prior-independent-restore.json", proof)
    reports, natives, content, exclusions, startup = [], [], [], [], []
    for original, path in sources:
        artifact = original["artifact"]
        report = wheels.inspect(
            path.parent, artifact, expanded_limit=dr.EXPANDED_LIMIT, collect_policy_blocks=True
        )
        dr.verify_publisher_binding(report, diagnostic_only=True)
        reports.append(report)
        with zipfile.ZipFile(path) as archive:
            native_paths = {n["path"] for n in report["native_files"]}
            for info in archive.infolist():
                name = info.filename
                if info.is_dir():
                    continue
                if name in native_paths:
                    with archive.open(info) as stream:
                        expected = hashlib.file_digest(stream, "sha256").hexdigest()
                    with archive.open(info) as stream:
                        diagnostic = inspect_native(stream, info.file_size, expected, scratch)
                    diagnostic.update(
                        package=artifact["name"],
                        path=name,
                        mode=oct(info.external_attr >> 16),
                        wheel_sha256=artifact["sha256"],
                    )
                    natives.append(diagnostic)
                if name.endswith(".pth"):
                    body = archive.read(info)
                    startup.append(
                        {
                            "package": artifact["name"],
                            "path": name,
                            "sha256": hashlib.sha256(body).hexdigest(),
                            "bytes": len(body),
                            "proposal": "EXCLUDE_STARTUP_HOOK_FROM_CANDIDATE_PAYLOAD; retain original; validate imports separately",
                            "activated": False,
                        }
                    )
                if (
                    "/tests/" in name or "/__pycache__/" in name or name.endswith(".pth")
                ) and not any(
                    word in Path(name).name.lower()
                    for word in ("license", "copying", "notice", "authors")
                ):
                    exclusions.append(
                        {
                            "package": artifact["name"],
                            "path": name,
                            "reason": "TESTS"
                            if "/tests/" in name
                            else "BYTECODE"
                            if "/__pycache__/" in name
                            else "STARTUP_HOOK",
                            "original_retained": True,
                        }
                    )
                if "CONTENT_POLICY_REJECTED:" + name in report["policy_findings"]:
                    body = archive.read(info)
                    content.append(
                        {
                            "package": artifact["name"],
                            "version": artifact["version"],
                            "wheel_sha256": artifact["sha256"],
                            "path": name,
                            "sha256": hashlib.sha256(body).hexdigest(),
                            "mode": oct(info.external_attr >> 16),
                            "bytes": len(body),
                            "matches": classify_content(body, name),
                            "runtime_required": "UNKNOWN_STATIC_REACHABILITY_IS_NOT_RUNTIME_PROOF",
                            "exception_status": "PROPOSED_ONLY_NOT_APPROVED",
                            "environment_fingerprint": None,
                        }
                    )
        print(artifact["name"], len(natives), flush=True)
    save(root, "wheel-revalidation.json", reports)
    save(root, "native-readelf.json", natives)
    save(root, "content-review-candidates.json", content)
    save(
        root,
        "runtime-payload-exclusion-plan.json",
        {
            "status": "PROPOSED_NOT_MATERIALIZED",
            "excluded_files": exclusions,
            "licenses": "PRESERVE_ALL_LICENSE_AND_DIST_INFO_METADATA_RECORDS",
            "startup_hooks": startup,
            "original_wheels_modified": False,
        },
    )
    save(root, "resolver.json", dr.diagnostic_closure(reports))
    # Virtual package inventory: does not extract or install a combined Payload.
    manifest = []
    for report, (_old, path) in zip(reports, sources, strict=True):
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                with archive.open(info) as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                manifest.append(
                    {
                        "package": report["artifact"]["name"],
                        "path": info.filename,
                        "sha256": digest,
                        "bytes": info.file_size,
                        "mode": info.external_attr >> 16,
                        "guest_uid": 1000,
                        "guest_gid": 1000,
                        "ownership_status": "PROPOSED_NOT_APPLIED",
                    }
                )
    save(
        root,
        "runtime-payload-file-plan.json",
        {
            "status": "NOT_MATERIALIZED_NOT_APPROVED",
            "files": manifest,
            "sha256": content_hash(manifest),
        },
    )
    scratch.rmdir()
    return {
        "packages": len(reports),
        "record_members": sum(r["record"]["members_verified"] for r in reports),
        "native_elfs": len(natives),
        "content_files": len(content),
        "runtime_verified": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output)))
