"""Camera selection and bounded native-video handoff, distinct from Live proof."""

from typing import Literal

from pydantic import Field, StrictInt, model_validator

from .base import SHA256, Contract
from .campaign import AgentBinding
from .data import DataPath, DataSchema
from .harness import SafeText


class ImageFileResultContract(Contract):
    """One pinned image and native JSON output; no Camera stream or execution grant."""

    binding: AgentBinding
    input_filename: DataPath
    input_sha256: SHA256
    input_bytes: int = Field(gt=0, le=64 * 1024**2, strict=True)
    output_file: DataPath
    document_schema: DataSchema
    records_field: SafeText
    record_schema: DataSchema
    filename_field: SafeText
    array_schemas: dict[SafeText, DataSchema] = Field(default_factory=dict, max_length=16)
    latency_fields: tuple[SafeText, ...] = Field(default=(), max_length=16)
    model_sha256_pointers: dict[DataPath, str] = Field(min_length=1, max_length=32)
    required_values: dict[str, str] = Field(default_factory=dict, max_length=32)
    maximum_result_bytes: int = Field(default=4 * 1024**2, gt=0, le=4 * 1024**2, strict=True)
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def bound_output(self):
        import re

        if "/" in self.input_filename:
            raise ValueError("IMAGE_INPUT_BASENAME_REQUIRED")
        checks = [(self.document_schema, self.records_field, "array")]
        checks += [(self.record_schema, self.filename_field, "string")]
        checks += [(self.record_schema, name, "array") for name in self.array_schemas]
        checks += [(self.record_schema, name, "number") for name in self.latency_fields]
        if any(
            name not in schema.fields
            or schema.fields[name].type != kind
            or not schema.fields[name].required
            or schema.fields[name].nullable
            for schema, name, kind in checks
        ):
            raise ValueError("IMAGE_OUTPUT_SCHEMA_BINDING")
        if set(self.model_sha256_pointers) != set(self.binding.model_files):
            raise ValueError("IMAGE_MODEL_BINDING_REQUIRED")
        if any(
            not re.fullmatch(r"(?:/[A-Za-z0-9_.-]+){1,8}", pointer)
            for pointer in (*self.model_sha256_pointers.values(), *self.required_values)
        ):
            raise ValueError("IMAGE_OUTPUT_POINTER_INVALID")
        return self


class CameraFileAgent(Contract):
    """Explicit FILE_CLI handoff over the existing camera/lifecycle, never authority."""

    protocol: Literal["CAMERA_FILE_CLI_JSON_V1"] = "CAMERA_FILE_CLI_JSON_V1"
    binding: AgentBinding
    guest_uid: int = Field(gt=0, le=2**31 - 1, strict=True)
    guest_gid: int = Field(gt=0, le=2**31 - 1, strict=True)
    payload_plan_sha256: SHA256
    runtime_manifest_sha256: SHA256
    distribution_versions: dict[str, str] = Field(min_length=1, max_length=64)
    module_versions: dict[str, str] = Field(min_length=1, max_length=16)
    input_schema: DataSchema
    output_file: DataPath
    document_schema: DataSchema
    records_field: SafeText
    record_schema: DataSchema
    record_array_schemas: dict[SafeText, DataSchema] = Field(
        default_factory=dict, max_length=16, exclude_if=lambda value: not value
    )
    frame_index_field: SafeText
    frame_sha256_field: SafeText
    latency_ms_field: SafeText | None = None
    sample_indices: tuple[StrictInt, ...] = Field(min_length=1, max_length=120)
    identity_fields: tuple[SafeText, ...] = Field(default=(), max_length=8)
    expected_identities: tuple[tuple[str | int, ...], ...] = Field(default=(), max_length=64)
    model_sha256_pointers: dict[DataPath, str] = Field(default_factory=dict, max_length=32)
    maximum_result_bytes: int = Field(default=4 * 1024**2, gt=0, le=4 * 1024**2, strict=True)
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def explicit_handoff(self):
        import re

        from packaging.version import Version

        from .harness import relative_source_path

        for name in self.binding.source_files:
            relative_source_path(name)

        argv = self.binding.argv
        if (
            len(argv) < 3
            or argv[:2] != ("/usr/bin/python3", "-B")
            or not argv[2].startswith("/opt/agent/")
            or argv[2][len("/opt/agent/") :] not in self.binding.source_files
            or "/work/input/input.avi" not in argv
            or "/work/results" not in argv
        ):
            raise ValueError("CAMERA_AGENT_EXPLICIT_FILE_CLI_REQUIRED")
        if any(type(i) is not int or not 0 <= i < 120 for i in self.sample_indices) or len(
            set(self.sample_indices)
        ) != len(self.sample_indices):
            raise ValueError("CAMERA_AGENT_SAMPLE_INDICES")
        if (
            bool(self.identity_fields) != bool(self.expected_identities)
            or len(set(self.identity_fields)) != len(self.identity_fields)
            or len(set(self.expected_identities)) != len(self.expected_identities)
            or any(len(row) != len(self.identity_fields) for row in self.expected_identities)
        ):
            raise ValueError("CAMERA_AGENT_RECORD_IDENTITIES")
        required = {self.frame_index_field, self.frame_sha256_field, *self.identity_fields}
        if any(
            name not in self.record_schema.fields
            or self.record_schema.fields[name].type != "array"
            or not self.record_schema.fields[name].required
            or self.record_schema.fields[name].nullable
            for name in self.record_array_schemas
        ):
            raise ValueError("CAMERA_AGENT_NESTED_ARRAY_SCHEMA_BINDING")
        header_types = {
            "format": "string",
            "encoding": "string",
            "width": "integer",
            "height": "integer",
            "fps": "integer",
            "frame_count": "integer",
        }
        if any(
            name not in self.input_schema.fields
            or self.input_schema.fields[name].type != kind
            or not self.input_schema.fields[name].required
            for name, kind in header_types.items()
        ):
            raise ValueError("CAMERA_AGENT_INPUT_SCHEMA_BINDING")
        if not required <= self.record_schema.fields.keys() or any(
            not self.record_schema.fields[name].required for name in required
        ):
            raise ValueError("CAMERA_AGENT_RECORD_SCHEMA_BINDING")
        if (
            self.record_schema.fields[self.frame_index_field].type != "integer"
            or self.record_schema.fields[self.frame_sha256_field].type != "string"
        ):
            raise ValueError("CAMERA_AGENT_FRAME_SCHEMA_TYPES")
        if self.latency_ms_field is not None and (
            self.latency_ms_field not in self.record_schema.fields
            or self.record_schema.fields[self.latency_ms_field].type != "number"
            or not self.record_schema.fields[self.latency_ms_field].required
        ):
            raise ValueError("CAMERA_AGENT_LATENCY_SCHEMA")
        if self.document_schema.fields.get(self.records_field) is None or (
            self.document_schema.fields[self.records_field].type != "array"
            or not self.document_schema.fields[self.records_field].required
        ):
            raise ValueError("CAMERA_AGENT_DOCUMENT_SCHEMA_BINDING")
        if set(self.model_sha256_pointers) != set(self.binding.model_files) or any(
            not re.fullmatch(r"(?:/[A-Za-z0-9_.-]+){1,8}", pointer)
            for pointer in self.model_sha256_pointers.values()
        ):
            raise ValueError("CAMERA_AGENT_MODEL_OUTPUT_BINDING")
        for name, version in self.distribution_versions.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
                raise ValueError("CAMERA_AGENT_DISTRIBUTION_NAME")
            Version(version)
        for name, version in self.module_versions.items():
            if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", name):
                raise ValueError("CAMERA_AGENT_MODULE_NAME")
            Version(version)
        return self


def camera_file_agent(value: dict) -> CameraFileAgent | None:
    """Omission preserves the original MOG2 contract; malformed opt-in never falls back."""
    if "file_agent" not in value:
        return None
    return CameraFileAgent.model_validate(value["file_agent"])


def camera_guest_ids(value: dict) -> tuple[int, int]:
    agent = camera_file_agent(value)
    return (agent.guest_uid, agent.guest_gid) if agent else (65532, 65532)


class CameraRuntimeBinding(Contract):
    model: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    resource_root: str
    runtime_manifest_path: str
    runtime_manifest_sha256: SHA256
    files_sha256: dict[str, SHA256] = Field(min_length=3, max_length=256)
    helper_sha256: SHA256

    @model_validator(mode="after")
    def paths(self):
        from pathlib import PurePosixPath

        for value in (self.resource_root, self.runtime_manifest_path):
            root = PurePosixPath(value)
            if (
                not root.is_absolute()
                or ".." in root.parts
                or any(c in value for c in ("\n", "\r", ","))
            ):
                raise ValueError("CAMERA_RESOURCE_ROOT_INVALID")
        for name in self.files_sha256:
            p = PurePosixPath(name)
            if p.is_absolute() or ".." in p.parts or p.as_posix() != name:
                raise ValueError("CAMERA_RESOURCE_PATH_INVALID")
        if not {f"models/{self.model}/model.sdf", "worlds/default.sdf", "server.config"} <= set(
            self.files_sha256
        ):
            raise ValueError("CAMERA_RESOURCE_BINDING_INCOMPLETE")
        return self


class VisionFilePolicy(Contract):
    capture_seconds: float = Field(default=20.0, gt=0, le=120, allow_inf_nan=False)
    fps: int = Field(default=30, ge=1, le=120, strict=True)
    max_frames: int = Field(default=120, ge=2, le=1800, strict=True)
    max_storage_bytes: int = Field(default=64 * 1024**2, ge=8192, le=512 * 1024**2, strict=True)
    max_queue_frames: int = Field(default=2, ge=1, le=8, strict=True)
    max_queue_bytes: int = Field(default=16 * 1024**2, ge=1, le=64 * 1024**2, strict=True)
    maximum_cfr_jitter_ns: int = Field(default=1_000_000, ge=0, le=20_000_000, strict=True)
    overflow: Literal["FAIL", "DROP_NEWEST"] = "FAIL"
    sampling: Literal["DIRECT", "NEAREST_SOURCE"] = "DIRECT"
    maximum_source_interval_ns: int | None = Field(default=None, gt=0, le=40_000_000, strict=True)

    @model_validator(mode="after")
    def source_clock_policy(self):
        if self.sampling == "DIRECT":
            if (
                self.maximum_cfr_jitter_ns > 10_000_000
                or self.maximum_source_interval_ns is not None
            ):
                raise ValueError("VISION_LEGACY_CFR_POLICY_CHANGED")
        elif (
            self.fps != 30
            or self.maximum_source_interval_ns is None
            or self.maximum_cfr_jitter_ns * 2 > self.maximum_source_interval_ns
            or self.overflow != "FAIL"
        ):
            raise ValueError("VISION_NEAREST_SOURCE_POLICY_INVALID")
        return self


class VisionInputEvidence(Contract):
    """Separate hash references; declarations never fill later observation stages."""

    agent_source_sha256: SHA256
    sensor_declared: SHA256 | None = None
    gazebo_topic_observed: SHA256 | None = None
    ros_topic_observed: SHA256 | None = None
    image_received: SHA256 | None = None
    agent_input_accepted: SHA256 | None = None
    agent_output_verified: SHA256 | None = None
    scope: Literal["OFFLINE", "LIVE"]
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def ordered_evidence(self):
        if self.agent_output_verified and not self.agent_input_accepted:
            raise ValueError("VISION_OUTPUT_REQUIRES_INPUT_EVIDENCE")
        if self.agent_input_accepted and not self.image_received:
            raise ValueError("VISION_INPUT_REQUIRES_IMAGE_EVIDENCE")
        return self
