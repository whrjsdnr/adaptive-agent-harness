"""Versioned, immutable boundary data with explicit uncertainty and provenance."""

import hashlib
import json
import sys
from collections import OrderedDict
from datetime import UTC, datetime
from enum import StrEnum
from threading import Lock
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Text = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
SHA256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$", strict=True)]
PositiveInteger = Annotated[int, Field(gt=0, strict=True)]

# Content keyed, never object-identity keyed: every call re-normalizes and
# serializes current bytes. Approval/input mutation must always change its hash.
_HASH_CACHE: OrderedDict[str, tuple[str, int]] = OrderedDict()
_HASH_CACHE_LOCK = Lock()
_HASH_CACHE_BYTES = 0
_HASH_CACHE_MAX_BYTES = 4 * 1024**2
_HASH_CACHE_MAX_ENTRY = 64 * 1024


def content_hash(value: object) -> str:
    """Semantic contract hash, retaining business fields named created_at."""

    def semantic(item: object) -> object:
        if isinstance(item, dict):
            metadata = isinstance(item.get("schema_version"), str)
            return {k: semantic(v) for k, v in item.items() if k != "created_at" or not metadata}
        if isinstance(item, (tuple, list)):
            return [semantic(v) for v in item]
        return item

    normalized = semantic(value)
    # Compact serialization uses the C encoder. Repeated immutable contract
    # values avoid Python's expensive indented encoder; the digest remains over
    # exactly the historical indented representation, including its newline.
    key = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    size = sys.getsizeof(key) + 256
    if size <= _HASH_CACHE_MAX_ENTRY:
        with _HASH_CACHE_LOCK:
            cached = _HASH_CACHE.get(key)
            if cached is not None:
                _HASH_CACHE.move_to_end(key)
                return cached[0]
    raw = (
        json.dumps(normalized, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()
    digest = hashlib.sha256(raw).hexdigest()
    if size <= _HASH_CACHE_MAX_ENTRY:
        global _HASH_CACHE_BYTES
        with _HASH_CACHE_LOCK:
            if key not in _HASH_CACHE:
                _HASH_CACHE[key] = (digest, size)
                _HASH_CACHE_BYTES += size
                while len(_HASH_CACHE) > 128 or _HASH_CACHE_BYTES > _HASH_CACHE_MAX_BYTES:
                    _, (_, removed_size) = _HASH_CACHE.popitem(last=False)
                    _HASH_CACHE_BYTES -= removed_size
    return digest


class EvidenceKind(StrEnum):
    MEASURED = "MEASURED"
    STATIC = "STATIC"
    DECLARED = "DECLARED"
    SIMULATED = "SIMULATED"
    ESTIMATED = "ESTIMATED"
    UNVERIFIED = "UNVERIFIED"


class Knowledge(StrEnum):
    KNOWN = "KNOWN"
    UNKNOWN = "UNKNOWN"


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )

    schema_version: Literal["1.0"] = "1.0"
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("created_at")
    @classmethod
    def utc_time(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class Fact[T](Contract):
    status: Knowledge = Knowledge.UNKNOWN
    value: T | None = None
    source: Text = "Not observed"
    evidence: EvidenceKind = EvidenceKind.UNVERIFIED

    @model_validator(mode="after")
    def consistent_observation(self) -> Self:
        if self.status == Knowledge.UNKNOWN:
            if self.value is not None or self.evidence != EvidenceKind.UNVERIFIED:
                raise ValueError("UNKNOWN requires a null value and UNVERIFIED evidence")
        elif self.value is None or self.evidence == EvidenceKind.UNVERIFIED:
            raise ValueError("KNOWN requires a value and identified evidence")
        return self


def known[T](value: T, source: str, evidence: EvidenceKind = EvidenceKind.DECLARED) -> Fact[T]:
    return Fact(status=Knowledge.KNOWN, value=value, source=source, evidence=evidence)
