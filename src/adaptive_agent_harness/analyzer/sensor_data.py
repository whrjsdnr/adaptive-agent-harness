"""DATA_FIT checks used by CompatibilityEngine; never execute or invent sensor data."""

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.sensors import (
    DataCompatibilityReport,
    DroneDataProfile,
    SensorBinding,
    SensorCheck,
    SensorRequirement,
)


def assess_data(
    source_hash: str,
    requirements: tuple[SensorRequirement, ...],
    profile: DroneDataProfile,
    bindings: dict[str, str],
) -> DataCompatibilityReport:
    requirements = tuple(
        SensorRequirement.model_validate_json(r.model_dump_json()) for r in requirements
    )
    profile = DroneDataProfile.model_validate_json(profile.model_dump_json())
    names = [r.name for r in requirements]
    if len(set(names)) != len(names) or set(bindings) - set(names):
        raise ValueError("INVALID_SENSOR_BINDING_REQUIREMENTS")
    offered = {s.name: s for s in profile.sources}
    if set(bindings.values()) - set(offered):
        raise ValueError("SENSOR_BINDING_SOURCE_NOT_FOUND")
    results = []
    for req in requirements:
        src = offered.get(bindings.get(req.name))
        checks, transforms = [], []

        def check(field, verdict, reason, checks=checks):
            checks.append(SensorCheck(field=field, verdict=verdict, reason=reason))

        if src is None:
            check(
                "source",
                "INCOMPATIBLE" if profile.inventory_complete.value is True else "UNKNOWN",
                "Required sensor/Topic not bound; complete inventory"
                if profile.inventory_complete.value is True
                else "Sensor/Topic inventory incomplete; absence not established",
            )
        else:
            if src.available.value is not True:
                check(
                    "availability",
                    "INCOMPATIBLE" if src.available.value is False else "UNKNOWN",
                    "Data unavailable"
                    if src.available.value is False
                    else "Actual data availability unknown",
                )
            if req.kind != src.kind:
                check(
                    "kind", "INCOMPATIBLE", "Sensor semantics differ; no synthetic data conversion"
                )
            fields = ["transport", "message_type", "timestamp_source", "synchronized"]
            if req.transport.value == "ROS2_READ_ONLY":
                fields += ["topic", "reliability", "durability", "frame_id"]
            if req.kind == "IMAGE":
                fields += ["encoding", "width", "height", "rate_hz"]
            elif req.kind == "CAMERA_INFO":
                fields += ["width", "height"]
            if req.kind in {"TELEMETRY", "VECTOR3"}:
                fields += ["coordinate_system", "units", "rate_hz"]
            for field in ("coordinate_system", "units"):
                if field not in fields and getattr(req, field).value is not None:
                    fields.append(field)
            for field in fields:
                wanted, actual = getattr(req, field).value, getattr(src, field).value
                if field == "synchronized" and wanted is False:
                    check(
                        field,
                        "DIRECT",
                        "Cross-stream synchronization not required; source synchronization remains unverified",
                    )
                elif wanted is None or actual is None:
                    check(field, "UNKNOWN", "Requirement or provision lacks evidence")
                elif field == "rate_hz":
                    if actual < wanted:
                        check(field, "INCOMPATIBLE", "Provided FPS/rate is below required minimum")
                    elif actual > wanted and req.allow_throttle:
                        transforms.append("FPS_THROTTLE")
                        check(
                            field, "ADAPTABLE", "Timestamp-based throttling; no frames synthesized"
                        )
                    else:
                        check(field, "DIRECT", "Rate meets minimum; no target rate imposed")
                elif wanted == actual:
                    check(field, "DIRECT", "Contract values match; not proof of reception")
                elif (
                    field == "frame_id"
                    and req.kind == "VECTOR3"
                    and req.allow_ned_enu
                    and req.message_type.value == "geometry_msgs/msg/Vector3Stamped"
                    and {req.coordinate_system.value, src.coordinate_system.value} == {"NED", "ENU"}
                ):
                    transforms.append("VECTOR_FRAME_REBIND")
                    check(
                        field,
                        "ADAPTABLE",
                        "Explicit free-vector basis/frame change; no origin or pose conversion",
                    )
                elif field == "topic":
                    transforms.append("TOPIC_REMAP")
                    check(
                        field, "ADAPTABLE", "Read-only Topic remap with preserved message semantics"
                    )
                elif (
                    field == "encoding"
                    and src.message_type.value == "sensor_msgs/msg/Image"
                    and {wanted, actual} == {"rgb8", "bgr8"}
                ):
                    transforms.append("RGB_BGR")
                    check(field, "ADAPTABLE", "Lossless channel permutation")
                elif (
                    field in {"width", "height"}
                    and req.allow_resize
                    and req.kind == "IMAGE"
                    and src.message_type.value == "sensor_msgs/msg/Image"
                ):
                    if req.calibration_required:
                        check(
                            field,
                            "INCOMPATIBLE",
                            "Calibrated resize requires CameraInfo matrix/ROI update; unsupported",
                        )
                    else:
                        transforms.append("RESIZE_NEAREST")
                        check(
                            field,
                            "ADAPTABLE",
                            "Explicitly permitted uncalibrated nearest-neighbor resize",
                        )
                elif field == "reliability" and actual == "RELIABLE" and wanted == "BEST_EFFORT":
                    check(field, "DIRECT", "Reliable publisher satisfies best-effort subscriber")
                elif field == "durability" and actual == "TRANSIENT_LOCAL" and wanted == "VOLATILE":
                    check(field, "DIRECT", "Transient publisher satisfies volatile subscriber")
                elif (
                    field == "coordinate_system"
                    and req.kind == "VECTOR3"
                    and req.allow_ned_enu
                    and src.message_type.value == "geometry_msgs/msg/Vector3Stamped"
                    and {wanted, actual} == {"NED", "ENU"}
                ):
                    transforms.append("NED_ENU_VECTOR3")
                    check(
                        field,
                        "ADAPTABLE",
                        "Explicit vector basis transform; no attitude/geodetic inference",
                    )
                else:
                    check(
                        field,
                        "INCOMPATIBLE",
                        "No verified meaning-preserving conversion for mismatch",
                    )
            if req.calibration_required:
                check(
                    "calibration",
                    "DIRECT"
                    if src.calibration.value is True
                    else "INCOMPATIBLE"
                    if src.calibration.value is False
                    else "UNKNOWN",
                    "Valid source-bound calibration required; no calibration fabricated",
                )
        verdict = aggregate(c.verdict for c in checks)
        results.append(
            SensorBinding(
                requirement=req.name,
                source=src.name if src else None,
                required=req.required,
                verdict=verdict,
                checks=tuple(checks),
                transforms=tuple(dict.fromkeys(transforms)),
            )
        )
    return DataCompatibilityReport(
        agent_source_sha256=source_hash,
        requirements_sha256=content_hash([r.model_dump(mode="json") for r in requirements]),
        profile_sha256=content_hash(profile.model_dump(mode="json")),
        verdict=aggregate(r.verdict for r in results if r.required),
        bindings=tuple(results),
    )


def aggregate(verdicts):
    values = tuple(verdicts)
    for verdict in ("INCOMPATIBLE", "UNKNOWN", "ADAPTABLE"):
        if verdict in values:
            return verdict
    return "DIRECT" if values else "UNKNOWN"
