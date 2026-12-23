"""Bounded CPU-index and transitive publisher metadata adapter; never Wheel GET/install."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import uuid4

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version
from scripts.vision_dependency_metadata import ACTIONS, curl_arguments, fetch, save, sha

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import DevTestAuditDurabilityPolicy
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.managed import implementation_hash

OP = "DRONE_CPU_TRANSITIVE_METADATA_EXTENSION_V1"
LIMIT = 64
BODY = 4 * 1024**2
SECONDS = 900
CPU = {"torch": "2.14.0+cpu", "torchvision": "0.29.0+cpu"}
CPU_HOSTS = {"download.pytorch.org", "download-r2.pytorch.org"}
ROOT_NAMES = {
    "ultralytics",
    "opencv-python",
    "numpy",
    "torch",
    "torchvision",
    "pyside6",
    "yt-dlp",
    "matplotlib",
    "pymavlink",
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def safe_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("CLOSURE_PACKAGE_NAME")
    return name


def requirements(texts):
    if not isinstance(texts, (list, tuple)) or len(texts) > 512:
        raise ValueError("CLOSURE_REQUIRES_DIST_UNKNOWN_OR_LIMIT")
    result = []
    for text in texts:
        r = Requirement(text)
        if r.url:
            raise ValueError("CLOSURE_DIRECT_URL_REQUIREMENT")
        result.append(str(r))
    return result


def pypi_candidates(raw, name, bounds):
    if len(raw) > BODY:
        raise ValueError("CLOSURE_METADATA_BODY_LIMIT")
    d = json.loads(raw)
    info = d["info"]
    if canonicalize_name(info["name"]) != safe_name(name):
        raise ValueError("CLOSURE_PUBLISHER_IDENTITY")
    version = str(Version(info["version"]))
    if not all(SpecifierSet(s).contains(version) for s in bounds):
        return {
            "name": name,
            "version": version,
            "status": "VERSION_NOT_SELECTED",
            "wheel_candidates": [],
            "metadata_sha256": digest(raw),
        }
    deps = requirements(info.get("requires_dist") or [])
    matches = []
    for row in d["urls"]:
        if row.get("packagetype") != "bdist_wheel" or row.get("yanked") is not False:
            continue
        n, v, _, tags = parse_wheel_filename(row["filename"])
        if n != name or str(v) != version or not tags.intersection(sys_tags()):
            continue
        if any(
            s and Version("3.12.14") not in SpecifierSet(s)
            for s in (info.get("requires_python"), row.get("requires_python"))
        ):
            continue
        u = urlsplit(row["url"])
        if (
            u.scheme != "https"
            or u.netloc != "files.pythonhosted.org"
            or u.query
            or u.fragment
            or not u.path.startswith("/packages/")
            or "%" in u.path
            or ".." in u.path.split("/")
            or "\\" in u.path
            or u.path.rsplit("/", 1)[-1] != row["filename"]
        ):
            raise ValueError("CLOSURE_PUBLISHER_URL")
        h = row["digests"]["sha256"]
        if (
            not re.fullmatch("[0-9a-f]{64}", h)
            or type(row["size"]) is not int
            or not 0 < row["size"] <= 4 * 1024**3
        ):
            raise ValueError("CLOSURE_PUBLISHER_HASH_SIZE")
        matches.append(
            {
                "name": name,
                "version": version,
                "filename": row["filename"],
                "url": row["url"],
                "sha256": h,
                "size_bytes": row["size"],
                "tags": sorted(map(str, tags)),
                "requires_python": info.get("requires_python"),
                "requires_dist": deps,
                "metadata_sha256": digest(raw),
                "origin": "PUBLISHER_JSON_NOT_WHEEL_CONTENT",
                "artifact_verified": False,
            }
        )
    ranks = {str(t): i for i, t in enumerate(sys_tags())}
    matches.sort(key=lambda x: (min(ranks.get(t, 10**9) for t in x["tags"]), x["filename"]))
    return {
        "name": name,
        "version": version,
        "metadata_sha256": digest(raw),
        "wheel_candidates": matches,
        "status": "CANDIDATE" if matches else "NO_CP312_WHEEL",
    }


class CPUIndex(HTMLParser):
    def __init__(self, name):
        super().__init__(convert_charrefs=True)
        self.name, self.found = name, []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        a = dict(attrs)
        u = urlsplit(a.get("href", ""))
        if (
            u.scheme != "https"
            or u.netloc not in CPU_HOSTS
            or u.query
            or not u.path.startswith("/whl/cpu/")
        ):
            return
        filename = unquote(u.path.rsplit("/", 1)[-1])
        if "/" in filename or "\\" in filename:
            raise ValueError("CLOSURE_CPU_PATH")
        try:
            n, v, _, tags = parse_wheel_filename(filename)
        except ValueError:
            return
        if n != self.name or str(v) != CPU[self.name] or not tags.intersection(sys_tags()):
            return
        if not re.fullmatch("sha256=[0-9a-f]{64}", u.fragment):
            raise ValueError("CLOSURE_CPU_INDEX_SHA_REQUIRED")
        meta = a.get("data-core-metadata", a.get("data-dist-info-metadata"))
        if meta and meta != "true" and not re.fullmatch("sha256=[0-9a-f]{64}", meta):
            raise ValueError("CLOSURE_CPU_METADATA_SHA")
        self.found.append(
            {
                "name": n,
                "version": str(v),
                "filename": filename,
                "url": urlunsplit(u._replace(fragment="")),
                "sha256": u.fragment[7:],
                "tags": sorted(map(str, tags)),
                "metadata_sha256_expected": meta[7:]
                if meta and meta.startswith("sha256=")
                else None,
            }
        )


def cpu_candidate(raw, name):
    if len(raw) > BODY:
        raise ValueError("CLOSURE_CPU_INDEX_LIMIT")
    p = CPUIndex(name)
    p.feed(raw.decode())
    if not p.found:
        raise ValueError("CLOSURE_EXACT_CPU_CANDIDATE_MISSING:" + name)
    ranks = {str(t): i for i, t in enumerate(sys_tags())}
    return min(p.found, key=lambda x: (min(ranks.get(t, 10**9) for t in x["tags"]), x["filename"]))


def frontier(selected, roots):
    env = default_environment() | {
        "python_version": "3.12",
        "python_full_version": "3.12.14",
        "platform_system": "Linux",
        "sys_platform": "linux",
        "os_name": "posix",
        "platform_machine": "x86_64",
    }
    bounds = {n: (["==" + selected[n]["version"]] if n in selected else []) for n in roots}
    if "numpy" in bounds:
        bounds["numpy"].append("<2")
    extras = {n: set() for n in roots}
    pending, expanded = list(roots), set()
    while pending:
        name = pending.pop()
        if name not in selected:
            continue
        c = selected[name]
        key = (name, tuple(sorted(extras[name])))
        if key in expanded:
            continue
        expanded.add(key)
        if len(expanded) > 4096:
            raise ValueError("CLOSURE_GRAPH_LIMIT")
        contexts = extras[name] or {""}
        for text in c["requires_dist"] or []:
            req = Requirement(text)
            if req.url:
                raise ValueError("CLOSURE_DIRECT_URL_REQUIREMENT")
            if req.marker and not any(req.marker.evaluate(env | {"extra": e}) for e in contexts):
                continue
            child = safe_name(canonicalize_name(req.name))
            values = bounds.setdefault(child, [])
            if str(req.specifier) not in values:
                values.append(str(req.specifier))
            ex = extras.setdefault(child, set())
            ex.update(req.extras)
            pending.append(child)
    return bounds, {k: sorted(v) for k, v in extras.items()}


def inputs(project):
    base = project / "artifacts/phase20c-real-runtime-20261102"
    return [
        base / "review-metadata/execution/final-report.json",
        base / "metadata-live-analysis/local-candidate-overlay.json",
        base / "metadata-live-analysis/remaining-cache-metadata.json",
        base / "manifests/current-agent-profile.json",
        base / "manifests/runtime-candidate-evaluation.json",
        project / "AI_DRONE_TEAM_HANDOFF_V2/01_SOURCE/project/requirements.txt",
        project / "AI_DRONE_TEAM_HANDOFF_V2/01_SOURCE/project/requirements-macos-tested.txt",
    ]


def rss_version(raw, name, bounds):
    if len(raw) > BODY or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("CLOSURE_RSS_LIMIT_OR_ENTITY")
    root = ET.fromstring(raw)
    if sum(1 for _ in root.iter()) > 4000:
        raise ValueError("CLOSURE_RSS_NODE_LIMIT")
    versions = []
    for item in root.findall("./channel/item"):
        title, link = item.findtext("title"), item.findtext("link")
        if not title or not link:
            continue
        v = Version(title.strip())
        u = urlsplit(link)
        if u.scheme != "https" or u.netloc != "pypi.org" or u.query or u.fragment:
            raise ValueError("CLOSURE_RSS_SOURCE")
        path = u.path.strip("/").split("/")
        if len(path) != 3 or path[:2] != ["project", safe_name(name)] or Version(path[2]) != v:
            raise ValueError("CLOSURE_RSS_IDENTITY")
        if not v.is_prerelease and all(SpecifierSet(s).contains(v) for s in bounds):
            versions.append(v)
    if not versions:
        raise ValueError("CLOSURE_RSS_VERSION_UNKNOWN")
    return str(max(versions))


def recovery_contract(root, *, allow_expired=False):
    if root is None:
        return 0, 0, None, []
    root = root.absolute()
    if not root.is_relative_to(Path.cwd() / "artifacts") or ".." in root.parts:
        raise ValueError("CLOSURE_RECOVERY_PATH")
    restored = restore(root)
    result = json.loads((root / "final-report.json").read_bytes())
    ledger = json.loads((root / "ledger.json").read_bytes())
    last_transport = (
        json.loads(
            sorted(root.glob("transport-*.json"), key=lambda p: int(p.stem.split("-")[1]))[
                -1
            ].read_bytes()
        )
        if list(root.glob("transport-*.json"))
        else {}
    )
    refused_catalogue = (
        last_transport.get("exit_code") == 63 and last_transport.get("http_status") == "200"
    )
    if (
        result["status"] != "HALTED"
        or not (
            result["first_failure"]["type"] == "TypeError"
            or (
                result["first_failure"]["type"] == "ValueError"
                and (
                    result["first_failure"]["reason"].startswith("CLOSURE_VERSION_CONFLICT:")
                    or refused_catalogue
                )
            )
        )
        or result["secondary_errors"]
    ):
        raise ValueError("CLOSURE_RECOVERY_NOT_ORDINARY_METADATA_TYPE_ERROR")
    preflight = json.loads((root.parent / "approved-preflight.json").read_bytes())
    deadline = datetime.fromisoformat(
        preflight.get("goal_started_at", preflight["at"])
    ) + timedelta(seconds=SECONDS)
    used = ledger.get("prior_requests_used", 0) + restored["requests_used"]
    consumed = ledger.get("prior_response_bytes", 0) + ledger["response_bytes"]
    receipt = json.loads((root / "receipt.json").read_bytes())
    prior_review = root.parent / "execution-approval-request.json"
    if sha(prior_review) != ledger["review_sha256"]:
        raise ValueError("CLOSURE_PRIOR_REVIEW_CHANGED")
    old_scope = json.loads(prior_review.read_bytes())["scope"]
    if (
        sha(root.parent / "executed-runner-snapshot.py")
        != old_scope["bound_files"][str(Path(__file__).absolute())]
    ):
        raise ValueError("CLOSURE_PRIOR_RUNNER_SNAPSHOT_CHANGED")
    files = (
        [root / name for name in receipt["evidence_sha256"]]
        + [prior_review]
        + [root / n for n in ("receipt.json", "ledger.json", "final-report.json")]
        + [root.parent / n for n in ("approved-preflight.json", "executed-runner-snapshot.py")]
    )
    if (
        not 0 <= used < LIMIT
        or consumed >= LIMIT * BODY
        or (datetime.now(UTC) >= deadline and not allow_expired)
    ):
        raise ValueError("CLOSURE_CUMULATIVE_GOAL_BUDGET")
    return used, consumed, deadline, files


def prepare(out, recovery=None, renew_seconds=None):
    project = Path.cwd()
    out = out.absolute()
    if not out.is_relative_to(project / "artifacts") or ".." in out.parts:
        raise ValueError("CLOSURE_OUTPUT_SCOPE")
    no_symlink_ancestors(out)
    out.mkdir(mode=0o700, parents=True)
    files = [
        Path(__file__).absolute(),
        project / "scripts/vision_dependency_metadata.py",
        *inputs(project),
    ]
    if renew_seconds not in (None, SECONDS):
        raise ValueError("CLOSURE_TIME_RENEWAL_SCOPE")
    prior, prior_bytes, deadline, prior_files = recovery_contract(
        recovery, allow_expired=renew_seconds is not None
    )
    files += prior_files
    s = {
        "operation": OP,
        "mode": "DEV_TEST",
        "session_id": str(uuid4()),
        "run_id": str(uuid4()),
        "execution_root": str(out / "execution"),
        "maximum_requests": LIMIT - prior,
        "prior_requests_used": prior,
        "prior_response_bytes": prior_bytes,
        "recovery_from": str(recovery.absolute()) if recovery else None,
        "maximum_seconds": SECONDS,
        "time_renewal_requested_seconds": renew_seconds,
        "prior_goal_deadline": deadline.isoformat() if deadline else None,
        "body_limit_bytes": BODY,
        "maximum_response_bytes": LIMIT * BODY - prior_bytes,
        "expires_at": (
            (datetime.now(UTC) + timedelta(hours=20))
            if renew_seconds
            else (deadline or (datetime.now(UTC) + timedelta(hours=20)))
        ).isoformat(),
        "implementation_sha256": implementation_hash(),
        "bound_files": {str(p): sha(p) for p in files},
        "curl_sha256": sha("/usr/bin/curl"),
        "initial_cpu_indexes": [f"https://download.pytorch.org/whl/cpu/{n}/" for n in CPU],
        "cpu_versions": CPU,
        "request_policy": "Only the two fixed CPU indexes; HEAD/metadata GET of exact hash-bearing CP312 CPU candidates from those indexes; official PyPI release RSS and name/version JSON derived from active Requires-Dist. Never GET a Wheel or follow redirects.",
        "maximum_packages": 96,
        "maximum_versions_per_package": 3,
        "target": {"python": "3.12.14", "os": "Linux", "architecture": "x86_64", "glibc": "2.39"},
        "TLS": "DEFAULT_VERIFIED; sanitized env; no insecure, redirects or retries",
        "host_guard": {
            "memory_full_psi_avg10_max": 10,
            "mem_available_min_bytes": 1024**3,
            "host_oom_delta_max": 0,
        },
        "exclusions": [
            "Wheel/DEB GET",
            "install",
            "Docker",
            "Gazebo/ROS/Agent/QEMU",
            "models",
            "shell dispatch",
            "automatic approval",
            "restarting terminal sessions",
        ],
    }
    save(
        out,
        "prepared-ledger.json",
        {"status": "PREPARED", "requests_used": 0, "session_id": s["session_id"]},
    )
    s["bound_files"][str(out / "prepared-ledger.json")] = sha(out / "prepared-ledger.json")
    r = {
        "status": "REQUESTED_NOT_AUTHORIZED",
        "scope": s,
        "scope_sha256": content_hash(s),
        "approvals": [
            IntegrationApproval(
                action=a,
                subject_sha256=content_hash(s),
                approved_by="USER_APPROVAL_REQUIRED",
                expires_at=s["expires_at"],
                status="REQUESTED",
            ).model_dump(mode="json")
            for a in sorted(ACTIONS)
        ],
    }
    save(out, "execution-approval-request.json", r)
    return {
        "review": str(out / "execution-approval-request.json"),
        "sha256": sha(out / "execution-approval-request.json"),
        "expires_at": s["expires_at"],
    }


def validate(path, expected, grants):
    path = path.absolute()
    raw, _ = read_regular(path.parent, path.name, 1024**2, reject_hardlinks=True)
    if digest(raw) != expected:
        raise ValueError("CLOSURE_REVIEW_SHA")
    r = json.loads(raw)
    s = r["scope"]
    if (
        platform.system() != "Linux"
        or platform.machine() != "x86_64"
        or platform.libc_ver() != ("glibc", "2.39")
        or sys.version_info[:3] != (3, 12, 14)
    ):
        raise ValueError("CLOSURE_HOST_TARGET_MISMATCH")
    prior, prior_bytes, deadline, prior_files = recovery_contract(
        Path(s["recovery_from"]) if s.get("recovery_from") else None,
        allow_expired=s.get("time_renewal_requested_seconds") == SECONDS,
    )
    if (
        s["operation"] != OP
        or s["mode"] != "DEV_TEST"
        or s["maximum_requests"] != LIMIT - prior
        or s.get("prior_requests_used", 0) != prior
        or s.get("prior_response_bytes", 0) != prior_bytes
        or s["maximum_seconds"] != SECONDS
        or s["body_limit_bytes"] != BODY
        or s["maximum_response_bytes"] != LIMIT * BODY - prior_bytes
        or s.get("time_renewal_requested_seconds") not in (None, SECONDS)
        or (
            deadline is not None
            and not s.get("time_renewal_requested_seconds")
            and s["expires_at"] != deadline.isoformat()
        )
        or s["maximum_packages"] != 96
        or s["maximum_versions_per_package"] != 3
        or s["target"]
        != {"python": "3.12.14", "os": "Linux", "architecture": "x86_64", "glibc": "2.39"}
        or s["host_guard"]
        != {
            "memory_full_psi_avg10_max": 10,
            "mem_available_min_bytes": 1024**3,
            "host_oom_delta_max": 0,
        }
        or s["cpu_versions"] != CPU
        or s["initial_cpu_indexes"] != [f"https://download.pytorch.org/whl/cpu/{n}/" for n in CPU]
        or s["execution_root"] != str(path.parent / "execution")
    ):
        raise ValueError("CLOSURE_FIXED_CONTRACT")
    if (
        content_hash(s) != r["scope_sha256"]
        or datetime.now(UTC) >= datetime.fromisoformat(s["expires_at"])
        or s["implementation_sha256"] != implementation_hash()
        or s["curl_sha256"] != sha("/usr/bin/curl")
    ):
        raise ValueError("CLOSURE_EXPIRY_IMPLEMENTATION")
    required = {
        str(p)
        for p in [
            Path(__file__).absolute(),
            Path.cwd() / "scripts/vision_dependency_metadata.py",
            *inputs(Path.cwd()),
            path.parent / "prepared-ledger.json",
            *prior_files,
        ]
    }
    if set(s["bound_files"]) != required:
        raise ValueError("CLOSURE_BINDING_COVERAGE")
    for n, h in s["bound_files"].items():
        p = Path(n)
        b, _ = read_regular(p.parent, p.name, 16 * 1024**2, reject_hardlinks=True)
        if digest(b) != h:
            raise ValueError("CLOSURE_BOUND_INPUT_CHANGED")
    if len(grants) != 4 or {g["action"] for g in grants} != ACTIONS:
        raise ValueError("CLOSURE_APPROVAL_COVERAGE")
    for g in grants:
        a = IntegrationApproval.model_validate(g)
        if a.review_sha256 != expected or a.expires_at > datetime.fromisoformat(s["expires_at"]):
            raise ValueError("CLOSURE_APPROVAL_BINDING")
        a.require(a.action, r["scope_sha256"])
    return r


def restore(root):
    no_symlink_ancestors(root)
    receipt = json.loads((root / "receipt.json").read_bytes())
    ledger = json.loads((root / "ledger.json").read_bytes())
    if (
        sha(root / "ledger.json") != receipt["ledger_sha256"]
        or sha(root / "audit.sqlite3") != receipt["audit_sha256"]
    ):
        raise ValueError("CLOSURE_RECEIPT_CHANGED")
    if (
        receipt["pending_queue"] != 0
        or ledger["maximum_requests"] != LIMIT - ledger.get("prior_requests_used", 0)
        or not 0 <= ledger["requests_used"] <= LIMIT
        or len(list(root.glob("reservation-*.json"))) != ledger["requests_used"]
        or not receipt["checkpoint"]["verified"]
    ):
        raise ValueError("CLOSURE_BUDGET_DURABILITY")
    for n, h in receipt["evidence_sha256"].items():
        b, _ = read_regular(root, n, 4 * BODY, reject_hardlinks=True)
        if digest(b) != h:
            raise ValueError("CLOSURE_EVIDENCE_CHANGED")
    return {
        "verified": True,
        "read_only": True,
        "requests_used": ledger["requests_used"],
        "audit": verify_attempt_audit(root / "audit.sqlite3", receipt["audit_events"]),
    }


def host_sample():
    psi = Path("/proc/pressure/memory").read_text()
    oom = int(re.search(r"^oom_kill (\d+)", Path("/proc/vmstat").read_text(), re.M)[1])
    available = (
        int(re.search(r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) * 1024
    )
    return {
        "memory_psi": psi,
        "full_avg10": float(re.search(r"^full avg10=([\d.]+)", psi, re.M)[1]),
        "oom": oom,
        "available": available,
    }


def head(url, target, timeout):
    # HEAD receives headers only; size_download must remain exactly zero.
    args = curl_arguments(url)
    args[args.index("--max-filesize") + 1] = str(4 * 1024**3)
    with target.open("xb") as f:
        args += [
            "--head",
            "--output",
            f"/proc/self/fd/{f.fileno()}",
            "--write-out",
            "%{http_code}\n%{url_effective}\n%{size_download}\n%{remote_ip}\n",
        ]
        r = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            pass_fds=(f.fileno(),),
            timeout=timeout,
            check=False,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        )
        f.flush()
        os.fsync(f.fileno())
    fields = r.stdout.decode().splitlines()
    if len(fields) != 4 or fields[2] != "0":
        raise ValueError("CLOSURE_HEAD_BODY_FORBIDDEN")
    return {
        "command": args,
        "exit_code": r.returncode,
        "http_status": fields[0],
        "effective_url": fields[1],
        "stdout": r.stdout.decode(),
        "stderr": r.stderr.decode()[:16384],
        "TLS_verification": "DEFAULT_ENABLED_NO_INSECURE_OR_REDIRECT",
    }


def execute(path, expected, grants, *, get=fetch, get_head=head):
    review = validate(path, expected, grants)
    s = review["scope"]
    root = Path(s["execution_root"])
    no_symlink_ancestors(root)
    root.mkdir(mode=0o700)
    start = time.monotonic()
    initial = host_sample()
    used = events = body = 0
    seen = set()
    failure = None
    secondary = []
    identity = {
        "session_id": s["session_id"],
        "run_id": s["run_id"],
        "review_sha256": expected,
        "operation": OP,
    }
    save(root, "claim.json", identity)
    save(root, "grants.json", grants)
    sink = PersistentAttemptAudit(
        root / "audit.sqlite3", durability_policy=DevTestAuditDurabilityPolicy()
    )

    def event(kind, payload):
        nonlocal events
        begin = time.monotonic()
        result = sink(
            [
                {
                    **identity,
                    "kind": kind,
                    "audit_class": "CRITICAL",
                    "audit_event_id": f"{s['run_id']}:{events}:{kind}",
                    "payload": payload,
                }
            ]
        )
        if result["committed"] != 1 or time.monotonic() - begin >= 5:
            raise ValueError("CLOSURE_AUDIT_FAILURE")
        events += 1

    def request(url, *, method="GET", proof):
        nonlocal used, body
        validate(path, expected, grants)
        sample = host_sample()
        if (
            sample["full_avg10"] > 10
            or sample["available"] < 1024**3
            or sample["oom"] != initial["oom"]
        ):
            raise ValueError("CLOSURE_HOST_PROTECTION")
        if used >= s["maximum_requests"] or time.monotonic() - start >= SECONDS:
            raise ValueError("CLOSURE_BUDGET_EXHAUSTED")
        if (method, url) in seen:
            raise ValueError("CLOSURE_RETRY_FORBIDDEN")
        u = urlsplit(url)
        if u.scheme != "https" or u.query or u.fragment or u.username or u.password or u.port:
            raise ValueError("CLOSURE_REQUEST_URL")
        if method == "GET" and not (
            (
                u.netloc == "pypi.org"
                and (
                    re.fullmatch(r"/pypi/[a-z0-9-]+/(?:[a-zA-Z0-9.+!_-]+/)?json", u.path)
                    or re.fullmatch(r"/rss/project/[a-z0-9-]+/releases\.xml", u.path)
                )
            )
            or (
                u.netloc in CPU_HOSTS
                and (
                    url in s["initial_cpu_indexes"]
                    or (u.path.startswith("/whl/cpu/") and u.path.endswith(".whl.metadata"))
                )
            )
        ):
            raise ValueError("CLOSURE_GET_SCOPE")
        if method == "HEAD" and not (
            u.netloc in CPU_HOSTS and u.path.endswith(".whl") and "/whl/cpu/" in u.path
        ):
            raise ValueError("CLOSURE_HEAD_SCOPE")
        index = used
        used += 1
        seen.add((method, url))
        save(
            root,
            f"reservation-{index}.json",
            {
                "index": index,
                "method": method,
                "url": url,
                "derivation": proof,
                "host_sample": sample,
            },
        )
        event("CONNECT_NETWORK", {"index": index, "method": method, "url": url})
        target = root / f"body-{index}.metadata"
        r = (get_head if method == "HEAD" else get)(
            url,
            target,
            min(
                50,
                SECONDS - (time.monotonic() - start),
                (datetime.fromisoformat(s["expires_at"]) - datetime.now(UTC)).total_seconds(),
            ),
        )
        save(root, f"transport-{index}.json", r)
        if r["exit_code"] != 0 or r["http_status"] != "200" or r["effective_url"] != url:
            raise ValueError("CLOSURE_HTTPS_FAILURE")
        after = host_sample()
        if (
            after["full_avg10"] > 10
            or after["available"] < 1024**3
            or after["oom"] != initial["oom"]
        ):
            raise ValueError("CLOSURE_HOST_PROTECTION")
        data, _ = read_regular(root, target.name, BODY, reject_hardlinks=True)
        body += len(data)
        if (
            body > s["maximum_response_bytes"]
            or time.monotonic() - start >= SECONDS
            or datetime.now(UTC) >= datetime.fromisoformat(s["expires_at"])
        ):
            raise ValueError("CLOSURE_RESPONSE_BUDGET")
        event(
            "INVOKE_TOOL",
            {"index": index, "sha256": digest(data), "response_bytes": len(data), "method": method},
        )
        return data

    selected = {}
    checkpoint = None
    try:
        event("SESSION_OPEN", {"scope_sha256": review["scope_sha256"]})
        base = Path.cwd() / "artifacts/phase20c-real-runtime-20261102"
        previous = json.loads((base / "review-metadata/execution/final-report.json").read_bytes())
        for c in previous["candidates"]:
            if c["name"] not in CPU:
                w = c["wheel_candidates"][0]
                selected[c["name"]] = {
                    **w,
                    "name": c["name"],
                    "version": c["version"],
                    "requires_python": c["requires_python"],
                    "requires_dist": c["requires_dist"],
                    "metadata_sha256": c["metadata_sha256"],
                    "origin": "PUBLISHER_JSON_NOT_WHEEL_CONTENT",
                    "artifact_verified": False,
                }
        local = json.loads(
            (base / "metadata-live-analysis/local-candidate-overlay.json").read_bytes()
        )
        for c in local["items"]:
            if c["record"]["record_valid"]:
                a = c["artifact"]
                local_path = Path.cwd() / c["path"]
                no_symlink_ancestors(local_path)
                if (
                    not local_path.is_relative_to(Path.cwd() / "artifacts")
                    or local_path.stat().st_size != a["size_bytes"]
                    or sha(local_path) != a["sha256"]
                    or local_path.stat().st_uid != os.getuid()
                    or local_path.stat().st_nlink != 1
                    or local_path.stat().st_mode & 0o022
                ):
                    raise ValueError("CLOSURE_LOCAL_ARTIFACT_CHANGED")
                selected[c["name"]] = {
                    **a,
                    "requires_python": c["requires_python"],
                    "requires_dist": c["requires_dist"],
                    "tags": list(map(str, parse_wheel_filename(a["filename"])[3])),
                    "local_path": str(Path.cwd() / c["path"]),
                    "origin": "EXISTING_RECORD_VERIFIED_NOT_NEW_ENVIRONMENT_APPROVAL",
                    "artifact_verified": True,
                }
        recovered = Path(s["recovery_from"]) if s.get("recovery_from") else None
        if recovered:
            for cached in recovered.glob("package-*.json"):
                data = json.loads(cached.read_bytes())
                selected[safe_name(data["name"])] = data
        for n in CPU:
            if recovered:
                cached_cpu = recovered / f"cpu-{n}.json"
                selected[n] = (
                    json.loads(cached_cpu.read_bytes())
                    if cached_cpu.exists()
                    else json.loads((recovered / f"reused-cpu-{n}.json").read_bytes())["candidate"]
                )
                if selected[n]["version"] != CPU[n]:
                    raise ValueError("CLOSURE_RECOVERED_CPU_VERSION")
                save(
                    root,
                    f"reused-cpu-{n}.json",
                    {"from": str(recovered), "candidate": selected[n], "network_requests": 0},
                )
                continue
            index_url = f"https://download.pytorch.org/whl/cpu/{n}/"
            raw = request(index_url, proof="fixed CPU index")
            c = cpu_candidate(raw, n)
            c["index_sha256"] = digest(raw)
            raw = request(
                c["url"] + ".metadata",
                proof={"index_sha256": c["index_sha256"], "wheel_sha256": c["sha256"]},
            )
            if c["metadata_sha256_expected"] and digest(raw) != c["metadata_sha256_expected"]:
                raise ValueError("CLOSURE_CPU_METADATA_HASH")
            m = BytesParser(policy=policy.default).parsebytes(raw)
            if canonicalize_name(m["Name"]) != n or str(Version(m["Version"])) != CPU[n]:
                raise ValueError("CLOSURE_CPU_METADATA_IDENTITY")
            c.update(
                requires_python=m["Requires-Python"],
                requires_dist=requirements(m.get_all("Requires-Dist") or []),
                metadata_sha256=digest(raw),
                origin="OFFICIAL_CPU_INDEX_AND_SIDECAR_NOT_WHEEL_CONTENT",
                artifact_verified=False,
            )
            headers = request(
                c["url"],
                method="HEAD",
                proof={"index_sha256": c["index_sha256"], "wheel_sha256": c["sha256"]},
            ).decode()
            sizes = re.findall(r"^content-length:\s*(\d+)\s*$", headers, re.I | re.M)
            if len(set(sizes)) != 1 or not 0 < int(sizes[0]) <= 4 * 1024**3:
                raise ValueError("CLOSURE_CPU_SIZE_UNKNOWN")
            c["size_bytes"] = int(sizes[0])
            selected[n] = c
            save(root, f"cpu-{n}.json", c)
        hints = json.loads(
            (base / "metadata-live-analysis/remaining-cache-metadata.json").read_bytes()
        )["found"]
        historical = json.loads((base / "manifests/runtime-candidate-evaluation.json").read_bytes())
        for image in historical.get("candidates", []):
            for name, version in image.get("historical_versions", {}).items():
                hints.setdefault(canonicalize_name(name), []).append(
                    {"version": version, "origin": "HISTORICAL_IMAGE_VERSION_ONLY"}
                )
        rejected = set()
        if recovered:
            prior_failure = json.loads((recovered / "final-report.json").read_bytes())[
                "first_failure"
            ]
            if prior_failure["reason"].startswith("CLOSURE_VERSION_CONFLICT:"):
                subject = prior_failure["reason"].split(":", 1)[1]
                current_bounds, _ = frontier(selected, ROOT_NAMES)
                for name in list(selected):
                    if name in ROOT_NAMES:
                        continue
                    row = selected[name]
                    bad = any(
                        canonicalize_name(Requirement(t).name) == subject
                        and not Requirement(t).specifier.contains(selected[subject]["version"])
                        for t in row["requires_dist"] or []
                        if not Requirement(t).marker
                    )
                    if bad:
                        rejected.add((name, row["version"]))
                        del selected[name]
                save(
                    root,
                    "rejected-candidate-versions.json",
                    {
                        "versions": sorted(rejected),
                        "reason": prior_failure,
                        "source_constraints_preserved": True,
                    },
                )
        tries = {}
        while True:
            bounds, active_extras = frontier(selected, ROOT_NAMES)
            if len(bounds) > 96:
                raise ValueError("CLOSURE_PACKAGE_GRAPH_LIMIT")
            invalid = [
                n
                for n, c in selected.items()
                if n in bounds
                and not all(SpecifierSet(v).contains(c["version"]) for v in bounds[n])
            ]
            if invalid:
                raise ValueError("CLOSURE_VERSION_CONFLICT:" + ",".join(sorted(invalid)))
            missing = sorted(set(bounds) - set(selected))
            if not missing:
                break
            n = missing[0]
            tries[n] = tries.get(n, 0) + 1
            if tries[n] > 3:
                raise ValueError("CLOSURE_VERSION_SEARCH_LIMIT")
            versions = sorted(
                {
                    h["version"]
                    for h in hints.get(n, [])
                    if (n, h["version"]) not in rejected
                    and all(SpecifierSet(s).contains(h["version"]) for s in bounds[n])
                },
                key=Version,
                reverse=True,
            )
            if not versions:
                rss = request(
                    f"https://pypi.org/rss/project/{n}/releases.xml",
                    proof={
                        "active_requires_dist_name": n,
                        "bounds": bounds[n],
                        "purpose": "bounded official version discovery; no full release catalogue",
                    },
                )
                versions = [rss_version(rss, n, bounds[n])]
            url = f"https://pypi.org/pypi/{n}/{versions[0]}/json"
            raw = request(url, proof={"active_requires_dist_name": n, "bounds": bounds[n]})
            d = pypi_candidates(raw, n, bounds[n])
            if not d["wheel_candidates"]:
                source = json.loads(raw)
                alternatives = []
                for version, files in source.get("releases", {}).items():
                    try:
                        v = Version(version)
                    except ValueError:
                        continue
                    if v.is_prerelease or not all(SpecifierSet(s).contains(v) for s in bounds[n]):
                        continue
                    for row in files:
                        if row.get("packagetype") != "bdist_wheel" or row.get("yanked"):
                            continue
                        try:
                            _, _, _, tags = parse_wheel_filename(row["filename"])
                        except ValueError:
                            continue
                        if tags.intersection(sys_tags()) and (
                            not row.get("requires_python")
                            or Version("3.12.14") in SpecifierSet(row["requires_python"])
                        ):
                            alternatives.append(v)
                            break
                if not alternatives:
                    raise ValueError("CLOSURE_NO_COMPATIBLE_PUBLISHER_WHEEL:" + n)
                version = str(max(alternatives))
                raw = request(
                    f"https://pypi.org/pypi/{n}/{version}/json",
                    proof={"publisher_release_list_sha256": digest(raw), "bounds": bounds[n]},
                )
                d = pypi_candidates(raw, n, bounds[n])
            if not d["wheel_candidates"]:
                raise ValueError("CLOSURE_NO_CP312_WHEEL:" + n)
            selected[n] = d["wheel_candidates"][0]
            save(root, f"package-{n}.json", selected[n])
        save(
            root,
            "candidate-closure.json",
            {
                "status": "PUBLISHER_CANDIDATE_GRAPH_CLOSED",
                "packages": [selected[n] for n in sorted(bounds)],
                "active_extras": active_extras,
                "wheel_bytes_verified": False,
                "dependency_lock_verified": False,
                "native_runtime_verified": False,
            },
        )
    except Exception as exc:
        failure = {"type": type(exc).__name__, "reason": str(exc)}
    finally:
        try:
            event("TERMINATE_AGENT", {"first_failure": failure, "requests_used": used})
        except Exception as exc:
            secondary.append({"stage": "TERMINATE_AUDIT", "reason": str(exc)})
        try:
            checkpoint = sink.finish_storage()
            verify_attempt_audit(root / "audit.sqlite3", events)
            if not checkpoint["verified"]:
                raise ValueError("CLOSURE_CHECKPOINT")
        except Exception as exc:
            secondary.append({"stage": "AUDIT_FINALIZE", "reason": str(exc)})
        evidence = {
            p.name: sha(p)
            for p in root.iterdir()
            if p.is_file() and p.suffix in {".json", ".metadata"}
        }
        save(
            root,
            "ledger.json",
            {
                **identity,
                "requests_used": used,
                "maximum_requests": s["maximum_requests"],
                "prior_requests_used": s.get("prior_requests_used", 0),
                "prior_response_bytes": s.get("prior_response_bytes", 0),
                "response_bytes": body,
                "first_failure": failure,
                "status": "HALTED" if failure or secondary else "PENDING_INDEPENDENT_RESTORE",
                "secondary_errors": secondary,
                "retries": 0,
            },
        )
        save(
            root,
            "receipt.json",
            {
                **identity,
                "ledger_sha256": sha(root / "ledger.json"),
                "audit_sha256": sha(root / "audit.sqlite3"),
                "audit_events": events,
                "checkpoint": checkpoint,
                "evidence_sha256": evidence,
                "pending_queue": 0,
            },
        )
    restored = None
    try:
        r = subprocess.run(
            [sys.executable, "-m", "scripts.drone_closure_metadata", "restore", str(root)],
            capture_output=True,
            check=True,
            timeout=20,
        )
        restored = {**json.loads(r.stdout), "independent_process": True}
        save(root, "separate-process-restore.json", restored)
    except Exception as exc:
        secondary.append({"stage": "RESTORE", "reason": str(exc)})
    result = {
        "status": "HALTED" if failure or secondary else "COMPLETED_METADATA_ONLY",
        "requests_used": used,
        "response_bytes": body,
        "first_failure": failure,
        "secondary_errors": secondary,
        "restore": restored,
        "selected_packages": len(selected),
        "package_names": sorted(selected),
        "Agent_runs": 0,
        "Wheel_downloads": 0,
    }
    save(root, "final-report.json", result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("prepare", "execute", "restore"))
    p.add_argument("path", type=Path)
    p.add_argument("--review-sha256")
    p.add_argument("--approvals", type=Path)
    p.add_argument("--recover-from", type=Path)
    p.add_argument("--request-new-time", action="store_true")
    a = p.parse_args()
    if a.mode == "prepare":
        r = prepare(
            a.path, recovery=a.recover_from, renew_seconds=SECONDS if a.request_new_time else None
        )
    elif a.mode == "restore":
        r = restore(a.path)
    else:
        if not a.approvals or not a.review_sha256:
            p.error("execute requires an exact review SHA and explicit approvals file")
        g = json.loads(a.approvals.read_bytes())
        if g["review_sha256"] != a.review_sha256:
            raise ValueError("CLOSURE_GRANT_FILE_SHA")
        r = execute(a.path.absolute(), a.review_sha256, g["grants"])
    print(json.dumps(r))
