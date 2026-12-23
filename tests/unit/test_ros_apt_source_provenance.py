"""Official-source discovery is inert and cannot manufacture repository trust."""

import base64
import hashlib

import pytest

from adaptive_agent_harness.porting.apt_repository import (
    inspect_ros_source_blob,
    plan_ros_apt_source_blobs,
)

API = "https://api.github.com/repos/ros-infrastructure/ros-apt-source/git/"


def blob(path="ros2/ros2.sources", raw=b"Types: deb\nSuites: noble\n"):
    digest = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    item = dict(
        path=path,
        mode="100644",
        type="blob",
        sha=digest,
        size=len(raw),
        url=API + "blobs/" + digest,
    )
    response = dict(
        encoding="base64",
        sha=digest,
        size=len(raw),
        url=item["url"],
        content=base64.b64encode(raw).decode(),
    )
    return item, response


def tree(items):
    return dict(sha="a" * 40, url=API + "trees/" + "a" * 40, truncated=False, tree=items)


def test_source_key_and_build_inputs_are_bounded_not_trusted():
    source, response = blob()
    key, _ = blob("keys/ros.asc", b"public key fixture")
    build, _ = blob("Earthfile", b"inert build instructions")
    plan = plan_ros_apt_source_blobs(tree([build, key, source]))
    assert [x["path"] for x in plan["selected"]] == [source["path"], key["path"], "Earthfile"]
    raw, result = inspect_ros_source_blob(response, plan["selected"][0])
    assert raw == b"Types: deb\nSuites: noble\n"
    assert result["git_blob_verified"]
    assert not result["source_or_key_trust_verified"] and not result["execution_authority"]


@pytest.mark.parametrize(
    "change",
    ["truncated", "origin", "duplicate", "path", "symlink", "submodule", "size", "blob_origin"],
)
def test_unbounded_changed_or_linked_tree_is_rejected(change):
    item, _ = blob()
    value = tree([item])
    if change == "truncated":
        value["truncated"] = True
    elif change == "origin":
        value["url"] = value["url"].replace("ros-infrastructure", "untrusted")
    elif change == "duplicate":
        value["tree"].append(dict(item))
    elif change == "path":
        item["path"] = "../ros2.sources"
    elif change == "symlink":
        item["mode"] = "120000"
    elif change == "submodule":
        item["type"] = "commit"
        item["mode"] = "160000"
    elif change == "size":
        item["size"] = 1024**2 + 1
    elif change == "blob_origin":
        item["url"] = "https://elsewhere.invalid/blob"
    with pytest.raises(ValueError):
        plan_ros_apt_source_blobs(value)


@pytest.mark.parametrize("change", ["bytes", "sha", "size", "url", "encoding", "base64"])
def test_blob_replacement_does_not_become_trust(change):
    item, response = blob()
    planned = plan_ros_apt_source_blobs(tree([item]))["selected"][0]
    if change == "bytes":
        response["content"] = base64.b64encode(b"different").decode()
    elif change == "sha":
        response["sha"] = "b" * 40
    elif change == "size":
        response["size"] += 1
    elif change == "url":
        response["url"] = "https://elsewhere.invalid/blob"
    elif change == "encoding":
        response["encoding"] = "raw"
    elif change == "base64":
        response["content"] = "!!invalid!!"
    with pytest.raises(ValueError):
        inspect_ros_source_blob(response, planned)


def test_large_candidate_set_is_deferred_without_expanding_budget():
    items = [blob(f"keys/{i}.asc", f"key{i}".encode())[0] for i in range(10)]
    plan = plan_ros_apt_source_blobs(tree(items))
    assert len(plan["selected"]) == 8 and len(plan["deferred"]) == 2
    assert not plan["coverage_complete"] and not plan["execution_authority"]


def test_identical_source_paths_share_one_immutable_fetch():
    first, _ = blob("a.sources")
    second, _ = blob("b.sources")
    plan = plan_ros_apt_source_blobs(tree([first, second]))
    assert len(plan["selected"]) == 1
