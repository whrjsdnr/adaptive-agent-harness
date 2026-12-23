"""Seal a sensor-discovery hook into a copy of the existing verified Fixture reader."""


def discovery_reader_overlay(reader: bytes, hook: bytes) -> bytes:
    replacements = {
        "        while not failure and not stopped and time.monotonic() < end:\n            rclpy.spin_once": "        while not failure and not stopped and time.monotonic() < end:\n            sensor_probe.discover()\n            rclpy.spin_once",
        "    start = time.monotonic_ns()\n": "    sensor_probe = SensorDiscovery(node)\n    start = time.monotonic_ns()\n",
        "            available = dict(node.get_topic_names_and_types())\n": "            sensor_probe.discover()\n            available = dict(node.get_topic_names_and_types())\n",
        "        for subscription in subscriptions:\n": "        sensor_probe.discover()\n        sensor_probe.close()\n        for subscription in subscriptions:\n",
        '        "events": records,\n': '        "events": records,\n        "sensor_discovery": sensor_probe.snapshot(),\n',
    }
    text = reader.decode("utf-8")
    for old, new in replacements.items():
        if text.count(old) != 1:
            raise ValueError("SENSOR_READER_HOOK_CONTRACT_CHANGED")
        text = text.replace(old, new, 1)
    result = hook + b"\n\n" + text.encode()
    compile(result, "sealed_sensor_discovery_reader", "exec")
    return result


def observed_data_profile(snapshot: dict, *, run_id: str, receipt_sha256: str):
    """Build measured facts only from received messages, never from graph declarations.

    Availability means during the captured observation window, not current liveness.
    Receive rate is an observation, not a guaranteed sensor minimum or DDS loss rate.
    """
    from adaptive_agent_harness.contracts.base import EvidenceKind, Fact, known
    from adaptive_agent_harness.contracts.sensors import DroneDataProfile, SensorProvision

    context = "Captured observation " + run_id + "; receipt=" + receipt_sha256

    def measured(value):
        return Fact() if value is None else known(value, context, EvidenceKind.MEASURED)

    sources = []
    for topic, row in snapshot["ros_topics"].items():
        if row["received"] <= 0:
            continue
        types = row["types"]
        if len(types) != 1 or types[0] not in {
            "sensor_msgs/msg/Image",
            "sensor_msgs/msg/CompressedImage",
            "sensor_msgs/msg/CameraInfo",
        }:
            raise ValueError("SENSOR_RECEIVED_TYPE_INVALID")
        qos = [p["qos"] for p in row["publishers"]]

        def policy(field, allowed, qos=qos):
            values = {q[field] for q in qos}
            return (
                measured(next(iter(values)))
                if len(values) == 1 and values.issubset(allowed)
                else Fact()
            )

        frames = row["frame_ids"]
        sources.append(
            SensorProvision(
                name=topic,
                kind="CAMERA_INFO" if types[0].endswith("/CameraInfo") else "IMAGE",
                transport=measured("ROS2_READ_ONLY"),
                message_type=measured(types[0]),
                topic=measured(topic),
                encoding=measured(row["encoding"]),
                width=measured(row["width"]),
                height=measured(row["height"]),
                rate_hz=measured(row["receive_rate_hz"]),
                reliability=policy("reliability", {"BEST_EFFORT", "RELIABLE"}),
                durability=policy("durability", {"VOLATILE", "TRANSIENT_LOCAL"}),
                frame_id=measured(frames[0]) if len(frames) == 1 and frames[0] else Fact(),
                timestamp_source=measured("ROS_HEADER"),
                synchronized=Fact(),
                calibration=measured(row.get("calibration_valid")),
                available=measured(True),
                observation_run_id=run_id,
            )
        )
    return DroneDataProfile(sources=tuple(sources))


def discovery_supervisor_overlay(supervisor: bytes) -> bytes:
    """Keep new observation evidence outside the unchanged strict telemetry schema."""
    anchors = {
        "    report, failure = None, None\n": "    report, failure = None, None\n    sensor_report = None\n",
        '                report = json.loads((work / "ros.output").read_bytes())\n': '                report = json.loads((work / "ros.output").read_bytes())\n                sensor_report = report.pop("sensor_discovery", None)\n',
        "        telemetry=report,\n": "        telemetry=report,\n        sensor_discovery=sensor_report,\n",
    }
    text = supervisor.decode("utf-8")
    for old, new in anchors.items():
        if text.count(old) != 1:
            raise ValueError("SENSOR_SUPERVISOR_HOOK_CONTRACT_CHANGED")
        text = text.replace(old, new, 1)
    compile(text, "sealed_sensor_discovery_supervisor", "exec")
    return text.encode()
