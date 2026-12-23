"""Historical canonical bytes and mutation-sensitive approval hashing stay exact."""

import hashlib
import json
import random
from concurrent.futures import ThreadPoolExecutor

import pytest

from adaptive_agent_harness.contracts import base


def reference(value):
    def semantic(item):
        if isinstance(item, dict):
            metadata = isinstance(item.get("schema_version"), str)
            return {k: semantic(v) for k, v in item.items() if k != "created_at" or not metadata}
        if isinstance(item, (tuple, list)):
            return [semantic(v) for v in item]
        return item

    raw = (
        json.dumps(semantic(value), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        + "\n"
    )
    return hashlib.sha256(raw.encode()).hexdigest()


@pytest.mark.parametrize(
    "value",
    [
        {},
        [],
        None,
        True,
        0,
        -0.0,
        '한글 🌍 "\\\n',
        {2: "two", 10: "ten", 1: "one"},
        {"schema_version": "1.0", "created_at": "ignored", "business": {"created_at": "retained"}},
        {"a": (1, 2.5, -0.0, False, None), "b": [{"schema_version": 1, "created_at": "business"}]},
    ],
)
def test_cached_hash_is_exact_historical_hash(value):
    assert base.content_hash(value) == reference(value)
    assert base.content_hash(value) == reference(value)


def test_current_mutable_content_cannot_hit_old_approval_hash():
    value = {
        "scope": {"ram": 3, "argv": ["reader"]},
        "schema_version": "1.0",
        "created_at": "first",
    }
    original = base.content_hash(value)
    value["created_at"] = "new metadata"
    assert base.content_hash(value) == original
    value["scope"]["ram"] = 2
    assert base.content_hash(value) != original
    value["scope"]["argv"].append("--changed")
    assert base.content_hash(value) == reference(value)


def test_randomized_nested_values_and_aliases_match_reference():
    rng = random.Random(31)
    for i in range(400):
        child = {"value": rng.uniform(-100, 100), "text": "한글" + str(i), "created_at": str(i)}
        value = {
            "schema_version": "1.0",
            "created_at": str(rng.random()),
            "nested": [child, child, {"schema_version": "x", "created_at": "omit", "data": child}],
        }
        assert base.content_hash(value) == reference(value)


def test_bounded_cache_and_oversized_entry_bypass():
    for i in range(260):
        value = {"index": i, "payload": "x" * 32000}
        assert base.content_hash(value) == reference(value)
    with base._HASH_CACHE_LOCK:
        assert len(base._HASH_CACHE) <= 128
        assert base._HASH_CACHE_BYTES <= base._HASH_CACHE_MAX_BYTES
    huge = {"payload": "y" * 80000}
    assert base.content_hash(huge) == reference(huge)
    huge["payload"] += "changed"
    assert base.content_hash(huge) == reference(huge)


def test_threaded_hashing_has_no_cross_scope_results():
    values = [
        {"scope": n % 17, "argv": ["app", str(n % 23)], "source": "a" * 64} for n in range(500)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(base.content_hash, values)) == list(map(reference, values))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {1: "a", "2": "b"}, object()])
def test_invalid_input_stays_invalid(value):
    with pytest.raises((TypeError, ValueError)):
        reference(value)
    with pytest.raises((TypeError, ValueError)):
        base.content_hash(value)
