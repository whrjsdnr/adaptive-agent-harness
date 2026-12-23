"""Bounded runtime data only; never shell commands or execution permission."""

from typing import Literal

from pydantic import field_validator

from .base import Contract


class Parallelism(Contract):
    workers: Literal[1, 2, 4]
    mechanism: Literal["PROCESS_POOL_SPAWN"] = "PROCESS_POOL_SPAWN"
    seed: Literal[0] = 0
    work_hashes: Literal[32000] = 32000

    @field_validator("workers", "seed", "work_hashes", mode="before")
    @classmethod
    def integers_only(cls, value):
        if type(value) is not int:
            raise ValueError("PARALLELISM_INTEGER_REQUIRED")
        return value
