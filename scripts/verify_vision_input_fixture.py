"""Explicit offline synthetic AVI/decoder check; never starts a user Agent or Docker."""

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.sensors import ImageFrame, SensorAdapter
from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter
from adaptive_agent_harness.storage.baseline import publish_private_json


def verify(output: Path) -> dict:
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ValueError("OFFLINE_DECODER_UNAVAILABLE")
    output = output.absolute()
    no_symlink_ancestors(output)
    output.mkdir(mode=0o700)

    def fact(value):
        return known(value, "SYNTHETIC_FORMAT_FIXTURE_NOT_CAMERA")

    common = dict(
        kind="IMAGE",
        transport=fact("ROS2_READ_ONLY"),
        message_type=fact("sensor_msgs/msg/Image"),
        topic=fact("/fixture/image"),
        width=fact(2),
        height=fact(2),
        rate_hz=fact(30.0),
        reliability=fact("BEST_EFFORT"),
        durability=fact("VOLATILE"),
        frame_id=fact("fixture_camera"),
        timestamp_source=fact("ROS_HEADER"),
        synchronized=fact(False),
    )
    req = SensorRequirement(name="fixture", encoding=fact("bgr8"), **common)
    src = SensorProvision(name="fixture", encoding=fact("rgb8"), available=fact(True), **common)
    adapter = VisionFileInputAdapter(
        output / "capture", SensorAdapter(req, src), VisionFilePolicy(max_frames=3)
    )
    rgb = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 1, 2, 3])
    bgr = bytes([0, 0, 255, 0, 255, 0, 255, 0, 0, 3, 2, 1])
    try:
        for n in range(3):
            adapter.offer(
                ImageFrame(
                    "/fixture/image", "fixture_camera", round(n * 1e9 / 30), 2, 2, "rgb8", 6, rgb
                )
            )
            adapter.drain_one()
        sealed = adapter.seal()
        video = str(adapter.root / "input.avi")
        probe = subprocess.run(
            [ffprobe, "-v", "error", "-show_streams", "-of", "json", video],
            capture_output=True,
            check=True,
            timeout=10,
        )
        streams = json.loads(probe.stdout)["streams"]
        if len(streams) != 1 or (
            streams[0]["width"],
            streams[0]["height"],
            streams[0]["r_frame_rate"],
            streams[0]["nb_frames"],
        ) != (2, 2, "30/1", "3"):
            raise ValueError("FIXTURE_VIDEO_SCHEMA_MISMATCH")
        decoded = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                video,
                "-frames:v",
                "3",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=10,
        )
        if decoded.stdout != bgr * 3:
            raise ValueError("FIXTURE_DECODED_PIXELS_MISMATCH")
        result = {
            "scope": "SYNTHETIC_OFFLINE_HOST_DECODER_ONLY",
            "passed": True,
            "receipt": sealed,
            "stream": streams[0],
            "decoded_sha256": hashlib.sha256(decoded.stdout).hexdigest(),
            "decoded_bytes": len(decoded.stdout),
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
            "agent_executions": 0,
            "gazebo_executions": 0,
            "oci_decoder_verified": False,
        }
    finally:
        adapter.cleanup()
    result["cleanup"] = not (output / "capture").exists()
    publish_private_json(output / "result.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    result = verify(parser.parse_args().output)
    print(
        json.dumps(
            {"passed": result["passed"], "cleanup": result["cleanup"], "scope": result["scope"]}
        )
    )
