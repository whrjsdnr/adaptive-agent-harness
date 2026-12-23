"""Bounded received-image to native AVI file adapter; no Agent/device execution."""

import hashlib
import json
import os
import stat
import struct
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from threading import RLock

from adaptive_agent_harness.contracts.base import EvidenceKind, known
from adaptive_agent_harness.contracts.sensors import SensorProvision
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.harness._utils import no_symlink_ancestors

from .sensors import ImageFrame, SensorAdapter


def _chunk(tag: bytes, data: bytes) -> bytes:
    return tag + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")


def _header(width: int, height: int, fps: int, count: int, movie_bytes: int) -> bytes:
    size = ((width * 3 + 3) // 4 * 4) * height
    avih = struct.pack(
        "<14I", round(1e6 / fps), size * fps, 0, 16, count, 0, 1, size, width, height, 0, 0, 0, 0
    )
    strh = struct.pack(
        "<4s4sIHHIIIIIIIIhhhh",
        b"vids",
        b"DIB ",
        0,
        0,
        0,
        0,
        1,
        fps,
        0,
        count,
        size,
        0xFFFFFFFF,
        0,
        0,
        0,
        width,
        height,
    )
    strf = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, size, 0, 0, 0, 0)
    hdrl = _chunk(
        b"LIST",
        b"hdrl"
        + _chunk(b"avih", avih)
        + _chunk(b"LIST", b"strl" + _chunk(b"strh", strh) + _chunk(b"strf", strf)),
    )
    length = 12 + len(hdrl) + 12 + movie_bytes + 8 + 16 * count
    return (
        b"RIFF"
        + struct.pack("<I", length - 8)
        + b"AVI "
        + hdrl
        + b"LIST"
        + struct.pack("<I", 4 + movie_bytes)
        + b"movi"
    )


class VisionFileInputAdapter:
    """Caller-driven bounded queue; only a sealed file may be handed to a Harness.

    Stores uncompressed BGR AVI to avoid unverified codec dependencies. CFR timing
    is accepted only within the explicit jitter bound; no repeated/interpolated
    frames. Original ROS stamps remain in the sidecar. This is capture-then-run,
    not a concurrent camera stream or a claim of Agent acceptance.
    """

    def __init__(
        self,
        root: Path,
        sensor: SensorAdapter,
        policy: VisionFilePolicy,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.policy = VisionFilePolicy.model_validate_json(policy.model_dump_json())
        req = sensor.requirement
        if (
            req.encoding.value != "bgr8"
            or req.message_type.value != "sensor_msgs/msg/Image"
            or req.rate_hz.value != self.policy.fps
            or not req.width.value
            or not req.height.value
        ):
            raise ValueError("VISION_BGR_CFR_CONTRACT_REQUIRED")
        if len(req.frame_id.value or "") > 256 or len(req.topic.value or "") > 1024:
            raise ValueError("VISION_HEADER_LIMIT")
        self.width, self.height = req.width.value, req.height.value
        self.target_requirement = sensor.requirement
        self.sensor, self.root = sensor, root.absolute()
        self.source_origin_ns = self.last_source_stamp_ns = None
        self.resample_discarded = self.tail_discarded = 0
        if self.policy.sampling == "NEAREST_SOURCE":
            # Explicit conversion-only stage, at the observed source rate. The
            # existing engine still validates RGB/BGR/size/schema. The bounded
            # file sampler below implements the separately declared30FPS selection.
            conversion = sensor.requirement.model_copy(update={"rate_hz": sensor.source.rate_hz})
            self.sensor = SensorAdapter(conversion, sensor.source)
        self.clock = clock
        self.deadline = clock() + self.policy.capture_seconds
        no_symlink_ancestors(self.root)
        self.root.mkdir(mode=0o700)  # Fresh private directory; never adopt another output.
        self.identity = self.root.stat().st_ino, self.root.stat().st_dev
        self.lock = RLock()
        self.queue, self.rows, self.owned = deque(), [], {}
        self.queue_bytes = self.received = self.dropped = self.throttled = 0
        self.movie_bytes = 0
        self.failure = None
        self.state = "CAPTURING"
        self.stream = None
        try:
            self.stream = self._open("input.part.avi")
            self.stream.write(_header(self.width, self.height, self.policy.fps, 0, 0))
        except BaseException:
            self.cleanup()
            raise

    def _check(self) -> None:
        no_symlink_ancestors(self.root)
        st = self.root.stat()
        if (
            (st.st_ino, st.st_dev) != self.identity
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o700
        ):
            raise ValueError("VISION_DIRECTORY_CHANGED")
        for name, identity in self.owned.items():
            st = (self.root / name).lstat()
            if (
                (st.st_ino, st.st_dev) != identity
                or not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1
            ):
                raise ValueError("VISION_FILE_CHANGED")

    def _open(self, name: str):
        self._check()
        fd = os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        st = os.fstat(fd)
        self.owned[name] = st.st_ino, st.st_dev
        return os.fdopen(fd, "wb")

    def _fail(self, error: Exception) -> None:
        self.failure = self.failure or str(error)
        self.state = "FAILED"

    def offer(self, frame: ImageFrame) -> bool:
        with self.lock:
            if self.state != "CAPTURING":
                raise ValueError("VISION_CAPTURE_NOT_OPEN")
            try:
                if self.clock() >= self.deadline:
                    raise TimeoutError("VISION_CAPTURE_TIMEOUT")
                self._check()
                out = self.sensor.adapt(frame)
                self.received += 1
                if self.policy.sampling == "NEAREST_SOURCE" and out is not None:
                    if (
                        self.last_source_stamp_ns is not None
                        and out.stamp_ns - self.last_source_stamp_ns
                        > self.policy.maximum_source_interval_ns
                    ):
                        raise ValueError("VISION_SOURCE_FRAME_GAP")
                    self.last_source_stamp_ns = out.stamp_ns
                if out is None:
                    self.throttled += 1
                    return False
                if not isinstance(out, ImageFrame) or not 0 <= out.stamp_ns < 2**63:
                    raise ValueError("VISION_IMAGE_REQUIRED")
                if len(self.rows) >= self.policy.max_frames or (
                    self.policy.sampling == "DIRECT"
                    and len(self.rows) + len(self.queue) >= self.policy.max_frames
                ):
                    raise ValueError("VISION_FRAME_LIMIT")
                if (
                    len(self.queue) >= self.policy.max_queue_frames
                    or self.queue_bytes + len(out.data) > self.policy.max_queue_bytes
                ):
                    if self.policy.overflow == "FAIL":
                        raise ValueError("VISION_BACKPRESSURE")
                    self.dropped += 1
                    return False
                self.queue.append(out)
                self.queue_bytes += len(out.data)
                return True
            except Exception as error:
                self._fail(error)
                raise

    def offer_ros(self, topic: str, message: object) -> bool:
        """Use the same validated ImageFrame path, without importing/subscribing ROS."""
        try:
            stamp = message.header.stamp
            if (
                type(stamp.sec) is not int
                or type(stamp.nanosec) is not int
                or not 0 <= stamp.nanosec < 10**9
                or len(message.data) > 16 * 1024**2
            ):
                raise ValueError("VISION_ROS_HEADER_OR_MEMORY_INVALID")
            frame = ImageFrame(
                topic,
                message.header.frame_id,
                stamp.sec * 10**9 + stamp.nanosec,
                message.width,
                message.height,
                message.encoding,
                message.step,
                bytes(message.data),
            )
            return self.offer(frame)
        except Exception as error:
            with self.lock:
                self._fail(error)
            raise

    def drain_one(self) -> bool:
        with self.lock:
            if self.state != "CAPTURING":
                raise ValueError("VISION_CAPTURE_NOT_OPEN")
            try:
                if self.clock() >= self.deadline:
                    raise TimeoutError("VISION_CAPTURE_TIMEOUT")
                self._check()
                if not self.queue:
                    return False
                if self.policy.sampling == "NEAREST_SOURCE":
                    if len(self.rows) >= self.policy.max_frames:
                        self.tail_discarded += len(self.queue)
                        self.queue.clear()
                        self.queue_bytes = 0
                        return False
                    if self.source_origin_ns is None:
                        self.source_origin_ns = self.queue[0].stamp_ns
                    target = self.source_origin_ns + round(len(self.rows) * 1e9 / self.policy.fps)
                    # Retain only the closest preceding candidate; never retain
                    # more than the existing two converted-frame queue slots.
                    while len(self.queue) > 1 and self.queue[1].stamp_ns < target:
                        discarded = self.queue.popleft()
                        self.queue_bytes -= len(discarded.data)
                        self.resample_discarded += 1
                    if self.queue[-1].stamp_ns < target:
                        return False  # Wait for one future source sample.
                    if len(self.queue) > 1 and abs(self.queue[1].stamp_ns - target) < abs(
                        self.queue[0].stamp_ns - target
                    ):
                        discarded = self.queue.popleft()
                        self.queue_bytes -= len(discarded.data)
                        self.resample_discarded += 1
                frame = self.queue.popleft()
                self.queue_bytes -= len(frame.data)
                if self.rows:
                    expected = self.rows[0]["stamp_ns"] + round(
                        len(self.rows) * 1e9 / self.policy.fps
                    )
                    if abs(frame.stamp_ns - expected) > self.policy.maximum_cfr_jitter_ns:
                        raise ValueError("VISION_CFR_TIMING_NOT_VERIFIED")
                stride = (self.width * 3 + 3) // 4 * 4
                size = stride * self.height
                # Reserve bounded sidecar/header/index space before any frame write.
                if (
                    self.stream.tell() + 8 + size + 4096 + self.policy.max_frames * 1024
                    > self.policy.max_storage_bytes
                ):
                    raise ValueError("VISION_STORAGE_LIMIT")
                self.stream.write(b"00db" + struct.pack("<I", size))
                for y in reversed(range(self.height)):
                    self.stream.write(frame.data[y * frame.step : y * frame.step + self.width * 3])
                    self.stream.write(b"\0" * (stride - self.width * 3))
                self.rows.append(
                    {
                        "stamp_ns": frame.stamp_ns,
                        "sha256": hashlib.sha256(frame.data).hexdigest(),
                        "offset": 4 + self.movie_bytes,
                        "bytes": size,
                    }
                )
                if self.policy.sampling == "NEAREST_SOURCE":
                    self.rows[-1].update(
                        cfr_target_ns=target, source_jitter_ns=frame.stamp_ns - target
                    )
                self.movie_bytes += 8 + size
                return True
            except Exception as error:
                self._fail(error)
                raise

    def seal(self) -> dict:
        with self.lock:
            if self.state != "CAPTURING":
                raise ValueError("VISION_CAPTURE_NOT_OPEN")
            try:
                while self.drain_one():
                    pass
                if self.policy.sampling == "NEAREST_SOURCE" and (
                    len(self.rows) != self.policy.max_frames or self.queue
                ):
                    raise ValueError("VISION_NEAREST_CAPTURE_INCOMPLETE")
                if len(self.rows) < 2:
                    raise ValueError("VISION_INSUFFICIENT_FRAMES")
                index = b"".join(
                    struct.pack("<4sIII", b"00db", 16, row["offset"], row["bytes"])
                    for row in self.rows
                )
                self.stream.write(_chunk(b"idx1", index))
                self.stream.seek(0)
                self.stream.write(
                    _header(
                        self.width, self.height, self.policy.fps, len(self.rows), self.movie_bytes
                    )
                )
                self.stream.flush()
                os.fsync(self.stream.fileno())
                self.stream.close()
                self._check()
                h = hashlib.sha256()
                with (self.root / "input.part.avi").open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        h.update(block)
                receipt = {
                    "status": "OFFLINE_FILE_SEALED_AGENT_NOT_RUN",
                    "video_sha256": h.hexdigest(),
                    "encoding": "bgr8",
                    "width": self.width,
                    "height": self.height,
                    "fps": self.policy.fps,
                    "frame_id": self.sensor.requirement.frame_id.value,
                    "topic": self.sensor.requirement.topic.value,
                    "frames": self.rows,
                    "received": self.received,
                    "dropped": self.dropped,
                    "throttled": self.throttled,
                    "queue_pending": 0,
                    "source_time": "ROS_HEADER_PRESERVED_IN_SIDECAR",
                    "video_time": "CFR_INDEX_OVER_FPS_WITH_EXPLICIT_JITTER_BOUND",
                    "absolute_latency": None,
                    "agent_input_accepted": False,
                    "agent_output_verified": False,
                }
                if self.policy.sampling == "NEAREST_SOURCE":
                    receipt.update(
                        sampling=self.policy.sampling,
                        maximum_cfr_jitter_ns=self.policy.maximum_cfr_jitter_ns,
                        maximum_source_interval_ns=self.policy.maximum_source_interval_ns,
                        source_original_stamps_preserved=True,
                        frames_duplicated=0,
                        resample_discarded=self.resample_discarded,
                        tail_discarded=self.tail_discarded,
                        conversion_requirement=self.sensor.requirement.model_dump(mode="json"),
                        target_requirement=self.target_requirement.model_dump(mode="json"),
                    )
                raw = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
                if (
                    len(raw) + (self.root / "input.part.avi").stat().st_size
                    > self.policy.max_storage_bytes
                ):
                    raise ValueError("VISION_STORAGE_LIMIT")
                with self._open("input.json") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Exclusive publication: never replace a pre-existing input.avi.
                os.link(self.root / "input.part.avi", self.root / "input.avi")
                self.owned["input.avi"] = self.owned.pop("input.part.avi")
                (self.root / "input.part.avi").unlink()
                fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                self.state = "SEALED"
                self.video_sha256 = h.hexdigest()
                return receipt
            except Exception as error:
                self._fail(error)
                raise

    def native_file_provision(self) -> SensorProvision:
        """Expose a real local file to the existing DATA_FIT engine, not a Live sensor."""
        with self.lock:
            if self.state != "SEALED":
                raise ValueError("VISION_SEALED_FILE_REQUIRED")
            self._check()
            digest = hashlib.sha256()
            with (self.root / "input.avi").open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            self._check()
            if digest.hexdigest() != self.video_sha256:
                raise ValueError("VISION_SEALED_FILE_CHANGED")
            source = "Local sealed file only; not camera/Agent Live proof: " + self.video_sha256

            def fact(value):
                return known(value, source, EvidenceKind.MEASURED)

            return SensorProvision(
                name="native-video",
                kind="IMAGE",
                transport=fact("FILE_VIDEO"),
                message_type=fact("VIDEO_FILE"),
                encoding=fact("bgr8"),
                width=fact(self.width),
                height=fact(self.height),
                rate_hz=fact(float(self.policy.fps)),
                timestamp_source=fact("CFR_MEDIA"),
                available=fact(True),
            )

    def cleanup(self) -> None:
        """Delete only this adapter's files; replacement/foreign files fail closed."""
        with self.lock:
            if self.state == "CLOSED":
                return
            if self.stream is not None and not self.stream.closed:
                self.stream.close()
            self._check()
            for name in list(self.owned):
                (self.root / name).unlink()
                del self.owned[name]
            self.queue.clear()
            self.queue_bytes = 0
            self.root.rmdir()  # Unexpected files preserve the directory and raise.
            self.state = "CLOSED"
