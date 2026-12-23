"""Read-only observation hook, embedded in a hash-bound telemetry-reader overlay.

Importing this file never imports ROS, creates a node, starts a process or writes.
No user Agent, synthetic sensor, bridge installation or conversion is dispatched.
"""

import hashlib
import importlib
import math
import subprocess
import time
from pathlib import Path


class SensorDiscovery:
    TYPES = {
        "sensor_msgs/msg/Image": "Image",
        "sensor_msgs/msg/CompressedImage": "CompressedImage",
        "sensor_msgs/msg/CameraInfo": "CameraInfo",
    }

    def __init__(self, node, *, clock=time.monotonic_ns, image_sink=None):
        self.node, self.clock = node, clock
        self.image_sink = image_sink
        self.topics, self.subscriptions = {}, []
        self.last_scan = None
        self.closed = False
        self.skipped = 0

    def discover(self):
        now = self.clock()
        if self.last_scan is not None and now - self.last_scan < 250_000_000:
            return
        self.last_scan = now
        graph = self.node.get_topic_names_and_types()
        if len(graph) > 128:
            raise ValueError("SENSOR_GRAPH_TOPIC_LIMIT")
        for topic, types in graph:
            if len(topic) > 256 or len(types) > 8:
                raise ValueError("SENSOR_GRAPH_METADATA_LIMIT")
            row = self.topics.setdefault(
                topic,
                {
                    "types": sorted(types),
                    "publishers": [],
                    "received": 0,
                    "frame_ids": [],
                    "stamps_ns": [],
                    "first_received_ns": None,
                    "last_received_ns": None,
                    "encoding": None,
                    "width": None,
                    "height": None,
                    "subscription": "NOT_SUPPORTED",
                    "adapter_execution": "NOT_RUN",
                },
            )
            if row["types"] != sorted(types):
                raise ValueError("SENSOR_TOPIC_TYPE_CHANGED")
            providers = self.node.get_publishers_info_by_topic(topic)
            if len(providers) > 16:
                raise ValueError("SENSOR_GRAPH_PUBLISHER_LIMIT")
            row["publishers"] = [
                {
                    "node": str(p.node_name)[:256],
                    "namespace": str(p.node_namespace)[:256],
                    "qos": {
                        "reliability": getattr(
                            p.qos_profile.reliability, "name", str(p.qos_profile.reliability)
                        ),
                        "durability": getattr(
                            p.qos_profile.durability, "name", str(p.qos_profile.durability)
                        ),
                        "history": str(p.qos_profile.history),
                        "depth": int(p.qos_profile.depth),
                    },
                }
                for p in providers
            ]
            if (
                len(types) != 1
                or types[0] not in self.TYPES
                or not providers
                or row["subscription"] != "NOT_SUPPORTED"
            ):
                continue
            if len(self.subscriptions) >= 4:
                row["subscription"] = "NOT_SUBSCRIBED_CAPACITY_LIMIT"
                continue
            try:
                cls = getattr(importlib.import_module("sensor_msgs.msg"), self.TYPES[types[0]])
                import copy

                qos = copy.copy(importlib.import_module("rclpy.qos").qos_profile_sensor_data)
                qos.depth = 1
            except (ImportError, AttributeError) as error:
                row["subscription"] = "TYPE_SUPPORT_UNAVAILABLE:" + type(error).__name__
                continue

            def callback(message, topic=topic):
                self.receive(topic, message)

            self.subscriptions.append(self.node.create_subscription(cls, topic, callback, qos))
            row["subscription"] = "READ_ONLY_BEST_EFFORT_VOLATILE_DEPTH_1"

    def receive(self, topic, message):
        row = self.topics[topic]
        if row["received"] >= 128:
            self.skipped += 1
            return
        stamp = message.header.stamp
        if (
            type(stamp.sec) is not int
            or type(stamp.nanosec) is not int
            or stamp.sec < 0
            or not 0 <= stamp.nanosec < 10**9
        ):
            raise ValueError("SENSOR_INVALID_HEADER_TIME")
        frame = message.header.frame_id
        if not isinstance(frame, str) or len(frame) > 256:
            raise ValueError("SENSOR_INVALID_FRAME_ID")
        if frame not in row["frame_ids"]:
            if len(row["frame_ids"]) >= 8:
                raise ValueError("SENSOR_FRAME_ID_CHANGED_REPEATEDLY")
            row["frame_ids"].append(frame)
        kind = row["types"][0]
        metadata = {}
        if kind in ("sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage"):
            if len(message.data) > 16 * 1024**2:
                raise ValueError("SENSOR_MESSAGE_MEMORY_LIMIT")
            metadata["payload_sha256"] = hashlib.sha256(bytes(message.data)).hexdigest()
            metadata["payload_bytes"] = len(message.data)
        if kind == "sensor_msgs/msg/Image":
            if (
                type(message.width) is not int
                or type(message.height) is not int
                or not 0 < message.width <= 8192
                or not 0 < message.height <= 8192
                or type(message.step) is not int
                or message.step <= 0
                or len(message.data) != message.step * message.height
            ):
                raise ValueError("SENSOR_INVALID_IMAGE_LAYOUT")
            metadata.update(
                encoding=str(message.encoding)[:128],
                width=message.width,
                height=message.height,
                step=message.step,
            )
        elif kind == "sensor_msgs/msg/CompressedImage":
            metadata.update(
                encoding=str(message.format)[:128], codec_validated=False, width=None, height=None
            )
        elif kind == "sensor_msgs/msg/CameraInfo":
            calibration = (
                len(message.k) == 9
                and message.k[0] > 0
                and message.k[4] > 0
                and message.k[8] == 1
                and len(message.d) <= 64
                and all(math.isfinite(x) for x in (*message.k, *message.d))
            )
            metadata.update(
                width=int(message.width), height=int(message.height), calibration_valid=calibration
            )
        if row["received"] and any(
            row[k] != metadata.get(k) for k in ("encoding", "width", "height")
        ):
            raise ValueError("SENSOR_STREAM_FORMAT_CHANGED")
        if kind == "sensor_msgs/msg/Image" and self.image_sink is not None:
            try:
                queued = self.image_sink(topic, message)
                if type(queued) is not bool:
                    raise ValueError("SENSOR_IMAGE_SINK_RESULT_INVALID")
                row["adapter_execution"] = (
                    "INPUT_QUEUED_NOT_AGENT_ACCEPTED" if queued else "INPUT_NOT_QUEUED"
                )
            except Exception:
                row["adapter_execution"] = "FAILED"
                raise
        row.update(metadata)
        now = self.clock()
        row["first_received_ns"] = (
            row["first_received_ns"] if row["first_received_ns"] is not None else now
        )
        row["last_received_ns"] = now
        row["received"] += 1
        if len(row["stamps_ns"]) < 8:
            row["stamps_ns"].append(stamp.sec * 10**9 + stamp.nanosec)

    def close(self):
        failures = []
        for subscription in self.subscriptions:
            try:
                if self.node.destroy_subscription(subscription) is False:
                    failures.append("DESTROY_FALSE")
            except Exception as error:
                failures.append(type(error).__name__)
        self.closed = True
        if failures:
            raise ValueError("SENSOR_SUBSCRIPTION_CLEANUP_FAILED:" + ",".join(failures))

    def snapshot(self):
        rows = {}
        for topic, row in self.topics.items():
            item = dict(row)
            first, last = row["first_received_ns"], row["last_received_ns"]
            item["receive_rate_hz"] = (
                (row["received"] - 1) * 1e9 / (last - first)
                if first is not None and last > first
                else None
            )
            item["rate_scope"] = (
                "Local receive interarrival over bounded observation; not guaranteed publisher rate"
            )
            item["absolute_latency"] = None
            item["packet_loss"] = None
            item["timestamp_source"] = "ROS_HEADER" if row["received"] else None
            item["clock_synchronization"] = "UNKNOWN"
            rows[topic] = item
        paths = [
            "/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge",
            "/opt/ros/jazzy/share/ros_gz_bridge",
        ]
        return {
            "ros_topics": rows,
            "queue": "4 streams maximum; middleware depth1; synchronous spin; 128 samples/topic then counted skips",
            "skipped_after_limit": self.skipped,
            "subscriptions_closed": self.closed,
            "bridge_locations": {p: Path(p).exists() for p in paths},
            "bridge_running": "UNKNOWN",
            "gazebo": gazebo_snapshot(),
            "agent_executed": False,
            "sensor_adapter_live": "NOT_RUN",
        }


def gazebo_snapshot():
    result = subprocess.run(
        ["/opt/harness/gz", "topic", "-l"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=3,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError("GAZEBO_SENSOR_QUERY_FAILED:" + str(result.returncode))
    if len(result.stdout) > 65536 or len(result.stderr) > 65536:
        raise ValueError("GAZEBO_SENSOR_QUERY_OUTPUT_LIMIT")
    topics = result.stdout.decode("utf-8").splitlines()
    if len(topics) > 256:
        raise ValueError("GAZEBO_SENSOR_TOPIC_LIMIT")
    return {
        "topics": topics,
        "types": None,
        "publishers": None,
        "query_count": 1,
        "type_query": "UNSUPPORTED_BY_VERIFIED_LOCAL_CLI; no guessed -i command",
    }
