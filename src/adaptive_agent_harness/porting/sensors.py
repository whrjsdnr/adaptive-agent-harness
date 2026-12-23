"""Bounded read-only sensor conversion port; no ROS process, device access or file synthesis."""

import math
from dataclasses import dataclass, replace

from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
from adaptive_agent_harness.contracts.sensors import (
    DroneDataProfile,
    SensorProvision,
    SensorRequirement,
)


@dataclass(frozen=True)
class ImageFrame:
    topic: str
    frame_id: str
    stamp_ns: int
    width: int
    height: int
    encoding: str
    step: int
    data: bytes
    message_type: str = "sensor_msgs/msg/Image"


@dataclass(frozen=True)
class CameraInfoFrame:
    topic: str
    frame_id: str
    stamp_ns: int
    width: int
    height: int
    k: tuple[float, ...]
    distortion: tuple[float, ...] = ()
    message_type: str = "sensor_msgs/msg/CameraInfo"

    def validate(self) -> None:
        if (
            type(self.width) is not int
            or type(self.height) is not int
            or not 0 < self.width <= 8192
            or not 0 < self.height <= 8192
            or len(self.distortion) > 64
            or len(self.k) != 9
            or self.k[0] <= 0
            or self.k[4] <= 0
            or self.k[8] != 1
            or not all(math.isfinite(v) for v in (*self.k, *self.distortion))
        ):
            raise ValueError("INVALID_CAMERA_CALIBRATION")


@dataclass(frozen=True)
class Vector3Frame:
    topic: str
    frame_id: str
    stamp_ns: int
    xyz: tuple[float, float, float]
    message_type: str = "geometry_msgs/msg/Vector3Stamped"


class SensorAdapter:
    """One bounded stream. Conversion permission comes from rechecked typed contracts.

    CompressedImage is opaque passthrough/remapping only: decoding, resize and color
    conversion require a separately verified codec. PX4 parsing remains in porting.px4.
    """

    def __init__(self, requirement: SensorRequirement, source: SensorProvision):
        # Revalidate even if callers used model_copy(update=...), and never trust a supplied plan.
        self.requirement = SensorRequirement.model_validate_json(requirement.model_dump_json())
        self.source = SensorProvision.model_validate_json(source.model_dump_json())
        report = CompatibilityEngine().assess_data(
            "0" * 64,
            (self.requirement,),
            DroneDataProfile(sources=(self.source,)),
            {requirement.name: source.name},
        )
        binding = report.bindings[0]
        if binding.verdict not in {"DIRECT", "ADAPTABLE"}:
            raise ValueError("SENSOR_ADAPTER_CONTRACT_NOT_READY")
        self.transforms = binding.transforms
        self.last_seen_ns = self.last_emitted_ns = None
        self.received = self.emitted = self.throttled = 0

    def adapt(
        self,
        message: ImageFrame | CameraInfoFrame | Vector3Frame,
        calibration: CameraInfoFrame | None = None,
    ) -> ImageFrame | CameraInfoFrame | Vector3Frame | None:
        src, req = self.source, self.requirement
        if not isinstance(message, (ImageFrame, CameraInfoFrame, Vector3Frame)):
            raise ValueError("USE_EXISTING_PX4_TELEMETRY_ADAPTER")
        if (
            message.topic != src.topic.value
            or message.frame_id != src.frame_id.value
            or message.message_type != src.message_type.value
            or type(message.stamp_ns) is not int
            or message.stamp_ns < 0
        ):
            raise ValueError("SENSOR_MESSAGE_METADATA_MISMATCH")
        if self.last_seen_ns is not None and message.stamp_ns <= self.last_seen_ns:
            raise ValueError("SENSOR_TIMESTAMP_NOT_INCREASING")
        if isinstance(message, ImageFrame):
            if (
                req.kind != "IMAGE"
                or not isinstance(message.data, bytes)
                or type(message.width) is not int
                or type(message.height) is not int
                or type(message.step) is not int
                or not 0 < message.width <= 8192
                or not 0 < message.height <= 8192
                or len(message.data) > 16 * 1024**2
                or message.width != src.width.value
                or message.height != src.height.value
                or message.encoding != src.encoding.value
            ):
                raise ValueError("INVALID_SENSOR_IMAGE")
            if req.calibration_required:
                if calibration is None:
                    raise ValueError("CAMERA_CALIBRATION_REQUIRED")
                calibration.validate()
                if (
                    calibration.frame_id != message.frame_id
                    or calibration.stamp_ns != message.stamp_ns
                    or (calibration.width, calibration.height) != (message.width, message.height)
                ):
                    raise ValueError("CAMERA_CALIBRATION_BINDING_MISMATCH")
            if message.message_type == "sensor_msgs/msg/CompressedImage":
                if any(t in self.transforms for t in ("RGB_BGR", "RESIZE_NEAREST")):
                    raise ValueError("COMPRESSED_CODEC_NOT_VERIFIED")
                if not message.data:
                    raise ValueError("EMPTY_COMPRESSED_IMAGE")
                result = message
            elif message.message_type == "sensor_msgs/msg/Image":
                if (
                    message.encoding not in {"rgb8", "bgr8", "mono8"}
                    or message.step < message.width * (1 if message.encoding == "mono8" else 3)
                    or len(message.data) != message.step * message.height
                ):
                    raise ValueError("INVALID_SENSOR_IMAGE_LAYOUT")
                result = self._image(message)
            else:
                raise ValueError("UNSUPPORTED_IMAGE_MESSAGE")
        elif isinstance(message, CameraInfoFrame):
            if req.kind != "CAMERA_INFO":
                raise ValueError("SENSOR_KIND_MISMATCH")
            message.validate()
            if message.width != src.width.value or message.height != src.height.value:
                raise ValueError("CAMERA_CALIBRATION_DIMENSION_MISMATCH")
            result = message
        elif isinstance(message, Vector3Frame):
            if (
                req.kind != "VECTOR3"
                or len(message.xyz) != 3
                or not all(math.isfinite(v) for v in message.xyz)
            ):
                raise ValueError("INVALID_SENSOR_VECTOR")
            x, y, z = message.xyz
            result = (
                replace(message, xyz=(y, x, -z))
                if "NED_ENU_VECTOR3" in self.transforms
                else message
            )
        else:
            raise ValueError("USE_EXISTING_PX4_TELEMETRY_ADAPTER")
        self.received += 1
        self.last_seen_ns = message.stamp_ns
        if "FPS_THROTTLE" in self.transforms and self.last_emitted_ns is not None:
            if message.stamp_ns - self.last_emitted_ns < math.ceil(1e9 / req.rate_hz.value):
                self.throttled += 1
                return None
        self.last_emitted_ns = message.stamp_ns
        self.emitted += 1
        return replace(result, topic=req.topic.value, frame_id=req.frame_id.value)

    def adapt_ros_message(self, topic: str, message: object) -> tuple[str, object] | None:
        """Consume ROS2 message-shaped objects, preserving all untouched fields.

        No rclpy import/subscription occurs here. Compressed dimensions remain
        out-of-band contract metadata; opaque forwarding does not validate a codec.
        Return (destination Topic, message), or None for intentional throttling.
        """
        import copy

        try:
            stamp = message.header.stamp
            if (
                type(stamp.sec) is not int
                or type(stamp.nanosec) is not int
                or not 0 <= stamp.nanosec < 10**9
            ):
                raise ValueError("INVALID_ROS_HEADER_TIMESTAMP")
            ns = stamp.sec * 10**9 + stamp.nanosec
            common = dict(topic=topic, frame_id=message.header.frame_id, stamp_ns=ns)
            kind = self.source.message_type.value
            if kind in {"sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage"}:
                if len(message.data) > 16 * 1024**2:
                    raise ValueError("SENSOR_MESSAGE_MEMORY_LIMIT")
                if kind == "sensor_msgs/msg/Image":
                    packet = ImageFrame(
                        **common,
                        width=message.width,
                        height=message.height,
                        encoding=message.encoding,
                        step=message.step,
                        data=bytes(message.data),
                    )
                else:
                    packet = ImageFrame(
                        **common,
                        width=self.source.width.value,
                        height=self.source.height.value,
                        encoding=message.format,
                        step=0,
                        data=bytes(message.data),
                        message_type=kind,
                    )
            elif kind == "sensor_msgs/msg/CameraInfo":
                packet = CameraInfoFrame(
                    **common,
                    width=message.width,
                    height=message.height,
                    k=tuple(message.k),
                    distortion=tuple(message.d),
                )
            elif kind == "geometry_msgs/msg/Vector3Stamped":
                packet = Vector3Frame(
                    **common, xyz=(message.vector.x, message.vector.y, message.vector.z)
                )
            else:
                raise ValueError("USE_EXISTING_PX4_TELEMETRY_ADAPTER")
            out = self.adapt(packet)
            if out is None:
                return None
            result = copy.deepcopy(message)
            result.header.frame_id = out.frame_id
            if kind == "sensor_msgs/msg/Image":
                result.width, result.height, result.encoding, result.step = (
                    out.width,
                    out.height,
                    out.encoding,
                    out.step,
                )
                result.data = out.data
            elif kind == "geometry_msgs/msg/Vector3Stamped":
                result.vector.x, result.vector.y, result.vector.z = out.xyz
            return out.topic, result
        except (AttributeError, TypeError, OverflowError) as error:
            raise ValueError("INVALID_ROS_SENSOR_MESSAGE") from error

    def _image(self, frame: ImageFrame) -> ImageFrame:
        channels = 1 if frame.encoding == "mono8" else 3
        width, height = self.requirement.width.value, self.requirement.height.value
        if width * height * channels > 16 * 1024**2:
            raise ValueError("SENSOR_OUTPUT_MEMORY_LIMIT")
        data = bytearray(width * height * channels)
        for y in range(height):
            for x in range(width):
                start = (y * frame.height // height) * frame.step + (
                    x * frame.width // width
                ) * channels
                pixel = frame.data[start : start + channels]
                if "RGB_BGR" in self.transforms:
                    pixel = pixel[::-1]
                offset = (y * width + x) * channels
                data[offset : offset + channels] = pixel
        return replace(
            frame,
            width=width,
            height=height,
            step=width * channels,
            encoding=self.requirement.encoding.value,
            data=bytes(data),
        )
