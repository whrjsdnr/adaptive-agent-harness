"""Execute one exact, separately approved metadata-bound Wheel acquisition; never install."""

import argparse
import email
import hashlib
import io
import json
import resource
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename

from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.storage.baseline import create_private_output


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("REDIRECT_DENIED")


def verify_metadata(raw: bytes, record: dict) -> dict:
    name, version, _, tags = parse_wheel_filename(record["filename"])
    prefix = f"{name.replace('-', '_')}-{version}.dist-info/"
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if len(members) > 1024 or sum(m.file_size for m in members) > 8 * 1024**2:
            raise ValueError("ARCHIVE_LIMIT")
        if len({m.filename for m in members}) != len(members):
            raise ValueError("DUPLICATE_MEMBER")
        for member in members:
            p = Path(member.filename)
            if p.is_absolute() or ".." in p.parts or "\\" in member.filename:
                raise ValueError("UNSAFE_ARCHIVE_PATH")
        metadata = email.message_from_bytes(archive.read(prefix + "METADATA"))
        wheel = email.message_from_bytes(archive.read(prefix + "WHEEL"))
    if canonicalize_name(metadata["Name"]) != name or metadata["Version"] != str(version):
        raise ValueError("DISTRIBUTION_MISMATCH")
    requires = metadata.get_all("Requires-Dist", [])
    if sorted(map(lambda x: str(Requirement(x)), requires)) != sorted(
        map(lambda x: str(Requirement(x)), record["requires_dist"])
    ):
        raise ValueError("ORIGINAL_METADATA_CHANGED")
    python = metadata.get("Requires-Python") or ""
    if python != (record["requires_python"] or "") or "3.12.14" not in SpecifierSet(python):
        raise ValueError("PYTHON_METADATA_MISMATCH")
    if set(wheel.get_all("Tag", [])) != {str(t) for t in tags}:
        raise ValueError("WHEEL_TAG_MISMATCH")
    return {
        "name": metadata["Name"],
        "version": metadata["Version"],
        "requires_python": python,
        "requires_dist": requires,
        "tags": wheel.get_all("Tag", []),
    }


def main(path: Path, approved_sha256: str) -> None:
    raw, _ = read_regular(path.absolute().parent, path.name, 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != approved_sha256:
        raise ValueError("APPROVAL_HASH_MISMATCH")
    review = json.loads(raw)
    if review["driver_sha256"] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        raise ValueError("DRIVER_CHANGED")
    if review["python_sha256"] != hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest():
        raise ValueError("INTERPRETER_CHANGED")
    from datetime import UTC, datetime

    if datetime.now(UTC) >= datetime.fromisoformat(review["expires_at"]):
        raise ValueError("APPROVAL_EXPIRED")
    if review["implementation_sha256"] != implementation_hash():
        raise ValueError("IMPLEMENTATION_CHANGED")
    if (
        not 0 < resource.getrlimit(resource.RLIMIT_AS)[0] <= 536870912
        or not 0 < resource.getrlimit(resource.RLIMIT_CPU)[0] <= 20
    ):
        raise ValueError("PROCESS_LIMITS_REQUIRED")
    if not 0 < review["max_seconds"] <= 60:
        raise ValueError("TIME_BUDGET")
    records = review["files"]
    if (
        len(records) != 5
        or not 0 < sum(r["bytes"] for r in records) < review["max_bytes"] <= 524288
    ):
        raise ValueError("BUDGET_MISMATCH")
    output = Path(review["output_directory"])
    if output.parent != path.absolute().parent or output.name != "backend-acquisition-once":
        raise ValueError("OUTPUT_SCOPE")
    for record in records:
        url = urllib.parse.urlsplit(record["url"])
        if (
            url.scheme != "https"
            or url.hostname != "files.pythonhosted.org"
            or url.username
            or url.password
            or url.query
            or url.fragment
            or Path(record["filename"]).name != record["filename"]
        ):
            raise ValueError("SOURCE_DENIED")
    create_private_output(output.parent, output)
    started = time.monotonic()
    results = []
    failure = None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        for record in records:
            remaining = review["max_seconds"] - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("TOTAL_DEADLINE")
            data = bytearray()
            with opener.open(record["url"], timeout=min(15, remaining)) as response:
                if (
                    response.status != 200
                    or int(response.headers.get("Content-Length", "-1")) != record["bytes"]
                ):
                    raise ValueError("RESPONSE_SIZE_MISMATCH")
                while True:
                    if time.monotonic() - started >= review["max_seconds"]:
                        raise TimeoutError("TOTAL_DEADLINE")
                    chunk = response.read(min(65536, record["bytes"] + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > record["bytes"]:
                        raise ValueError("FILE_LIMIT")
            if len(data) != record["bytes"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
                raise ValueError("WHEEL_INTEGRITY_MISMATCH")
            metadata = verify_metadata(bytes(data), record)
            with (output / record["filename"]).open("xb") as stream:
                stream.write(data)
            results.append(
                {
                    "filename": record["filename"],
                    "bytes": len(data),
                    "sha256": record["sha256"],
                    "metadata": metadata,
                }
            )
    except Exception as exc:
        failure = type(exc).__name__  # No URLs/credentials/response body in error log.
        raise
    finally:
        with (output / "receipt.json").open("x") as stream:
            json.dump(
                {
                    "results": results,
                    "failure_type": failure,
                    "elapsed_seconds": time.monotonic() - started,
                    "install_performed": False,
                    "retry_count": 0,
                },
                stream,
                indent=2,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    args = parser.parse_args()
    main(args.review, args.approved_sha256)
