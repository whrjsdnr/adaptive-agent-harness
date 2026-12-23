# Phase 16-L: observed Gazebo Camera to original Vision Agent

Phase16K's completed Standalone session is preserved. Its immutable image,
2599-file read-only runtime projection (including396 pandas runtime files),
Generated Harness, original MOG2 source, strict pins and Helper are reused.
The original image Config remains unaccepted. There is no Export, Load, rebuild,
installation, download, model/map edit or inference of camera success from the
synthetic Standalone input.

`prepare_camera_live_review.py` exclusively creates an offline review. The existing
`run_vision_integrated_review.py` supplies Docker ownership checks, resource
observation, reservations, Audit barriers, bounded Collector, SQLite receipt
checkpoint, independent process restore and cleanup. Camera adds a reservation
adapter over the same append-only authority; it cannot reactivate a completed or
HALTED session. Managed policies are unchanged.

The proposed session is30minutes, at most3 integrated attempts, one at a time.
Each attempt has240seconds including the original Supervisor, with220seconds
for simulation and10seconds for its cleanup; the original Agent has60seconds.
Limits are2CPU,3GiB,128PIDs, zero memory swap, read-only RootFS, private IPC,
64MiB noexec work tmpfs and64MiB private shared memory (charged to the same
memory cgroup). Existing host PSI/RAM/Swap/OOM and Audit protection apply.
A failed dispatched attempt consumes budget. Protection failures halt rather
than become ordinary retryable failures.

All components run in one `network=none` container. Gazebo Transport discovery,
DDS and XRCE use only its own loopback; GZ partition is bound to the fresh
session, ROS domain42 and localhost discovery. No host ports, Docker socket,
host network, external download or writable project mount are supplied. This
transport design still requires Live evidence; no claim of multicast delivery
is made offline.

The existing x500_mono_cam/mono_cam SDF declares1280x960 at30Hz. Source/model
hashes and actual image copies are checked; SDF is never rewritten. The pinned
Helper is mounted read-only, including a byte-identical gz alias. The original
PX4 startup selects existing airframe4010. No arming, motor or flight-control
command is issued. Headless rendering under these limits remains UNKNOWN.

The reader queries installed Gazebo Transport Python bindings, requires exactly
one observed Image/CameraInfo pair scoped to the selected model and verifies
publishers/types. Unknown binding API shapes fail. It receives original GZ
messages before constructing the GZ-to-ROS-only bridge arguments and remaps to
AAH's two ROS topics. Original message timestamps, encoding, dimensions, native
CameraInfo, publisher/subscriber types and QoS are retained. At least one native
and ROS image must correlate by timestamp, dimensions and payload SHA256.
A declared/hardcoded topic is never substituted for a missing observation.

The existing Compatibility Engine and SensorAdapter bind the received schema.
RGB/BGR conversion and resize to384x288 are explicit. The capture policy is30FPS,
120frames, queue2/16MiB, overflow FAIL, CFR header-time jitter1ms and20seconds
capture timeout. Slow/missing frames are not fabricated, interpolated or
relabeled30FPS. Header-based frequency and wall-clock receive timing remain
separate. Native CameraInfo intrinsics are not relabeled as resized calibration;
physical zone meaning and detection quality remain UNKNOWN.

The temporary uncompressed BGR AVI requires39,813,120 pixel bytes; the existing
header/sidecar/output/runtime reserves total56,720,192bytes, within64MiB. Actual
AVI bytes are decoded via FFmpeg and every adapted frame hash is checked before
unchanged src/main.py runs in writable /work with --duration0 --mode baseline.
Strict dependency checks stay active. The original source, generated Agent tree
and zone file are verified. Events0 remains an actual possible result, not a
reason to synthesize an event.

Per-stage commands, exits, timing and evidence hashes accompany discovery,
receipt, adapter and real Agent results. Failure snapshots and bounded original
logs survive a later failure; every owned finalizer is attempted. Input SHA,
original/converted frames, timestamps, drops, topics, endpoints and output hashes
are included in the receipt stored by existing SQLite APIs. Final success waits
for host Collector, owned cleanup, COMMIT counters, queue0, checkpoint and
independent receipt/Ledger/result restoration. Old schema-only Collector flags
remain narrower than the final execution verdict.

The REQUESTED review requires four exact grants (SESSION_OPEN, INVOKE_TOOL,
EXECUTE_AGENT, TERMINATE_AGENT), explicit reuse of the sealed payload and an
11-finding Pydantic content approval bound to this environment hash. Preparing a
review or setting the guest execution plan does not grant authority. After the
user approves the exact SHA, the local authorization JSON is supplied through
AAH_CAMERA_AUTHORIZATION; AAH_CAMERA_REVIEW_PATH and AAH_CAMERA_REVIEW_SHA256
select this review on the existing dispatcher. No authorization is generated by
the offline preparer. Prior approvals do not carry into this new environment.

Phase6A remains BLOCKED / INCONCLUSIVE. GPU/NPU, real camera hardware, power,
thermal performance and physical detection quality remain outside verification.

The shared work storage guard never follows symlinks when counting file bytes.
Standalone retains its no-symlink rule. Camera permits only references below the
original launcher's /work/px4, resolving into the immutable /opt/aah-runtime with
an actually read-only filesystem. Other links and hardlinks are rejected. This
avoids charging immutable image files as writable temporary video storage;
it does not establish that any particular link was observed in a Live run.


## First Live: fixed PX4 /tmp contract

The exact review aa84a7b6... dispatched one integrated container. Gazebo world
startup and the new OCI dependency/native/schema preflight passed. PX4 exited255
because its compiled fixed /tmp/px4_lock-0 was on the read-only RootFS; its daemon
socket is also compiled as /tmp/px4-sock-0. The pinned source has no CLI/TMPDIR
redirect for either path. No Camera/Agent success follows from world startup.
The old command had only /work tmpfs; earlier successful sensor sessions had a
separate1MiB /tmp tmpfs. This is a missing execution Mount contract, not an OOM,
ABI, Audit or Cleanup failure. No second dispatch occurred.

The first attempt's receipt/Audit23/23 remain unchanged. A separately audited
scope-boundary finalizer appends HALT with1used/2unused to the same new authority;
it never clears budget or reactivates another session. Its supplementary receipt
and independent SQLite/chain restoration preserve the original attempt evidence.
The prior driver's agent=1 label counted an integrated container; the actual MOG2
process count was0. Future labels distinguish integrated attempts from proven
Agent executions and keep missing process evidence UNKNOWN.

`--px4-tmpfs` on the offline preparer proposes exactly one additional private
/tmp tmpfs:1,048,576bytes, uid/gid65532,0700,rw,noexec,nosuid,nodev. It preserves
/work noexec/64MiB, read-only RootFS and all immutable image/model/Agent/Payload
bytes. The1MiB is separate control lock/socket storage, charged to the same3GiB
cgroup; it does not expand AVI storage. Actual Docker tmpfs options, kernel
mountinfo, DAC and statvfs size must pass before Gazebo/PX4 start. This additional
mount and its new Pydantic environment binding require a new exact SHA approval;
the old authorization does not cover them. No new Live is implied by offline
regression or preparation of the recovery review.

## FPS recovery diagnostics (offline; new approval required)

The PX4-tmpfs recovery session consumed all3 attempts and remains HALTED. Its
original receipts, audit chains and ledger are immutable. The last attempt
received69native Gazebo Images,70CameraInfos and31ROS Images;8ROS CameraInfo
samples were retained, with total count UNKNOWN. Thirty-one image payloads
correlate by exact header time, dimensions and SHA256. No AVI/Agent capture ran.

The native header rate was30.5206Hz and its wall delivery rate10.5441Hz. ROS
header rate was14.2045Hz and wall delivery rate5.5984Hz. These are each stream's
own intervals, not interchangeable clocks. Within their common header window,
65unique native images correspond to31ROS images and34native-only identities.
This is an observation gap, not a proven DDS drop counter or Bridge-only loss.
No historical Bridge callback/executor/queue timing was captured. World-clock
RTF, actual CameraInfo period and Gazebo sensor-thread utilization are UNKNOWN;
header-progress/wall-time ratios are only proxies, not measured world RTF.

The reader previously hashed/copy-converted each3.69MB payload in its ROS
callback and synchronously called the resize/color/AVI adapter during capture.
The latter cannot explain the historical failure: capture had not started.
Recovery separates the ROS callback from hashing/Adapter work using one owned
consumer thread. Pending capacity includes the active message and is limited
to2frames/16MiB, overflow FAIL, no silent application drop. Pixels are referenced
until consumption, hashed through the buffer protocol and original timestamps
are preserved. The existing Adapter queue and64MiB video budget remain intact.
No NumPy/OpenCV dependency is added to the core domain. This changes scheduling,
not the binary Bridge, image/model, ROS QoS or Managed policy. Its throughput
benefit remains Live-unverified; Python GIL/serialization may still dominate.

A new review explicitly binds this reader contract, unchanged BEST_EFFORT /
VOLATILE / depth5,31-image warmup and20second warmup deadline. Stage evidence
retains native decode/callback timing, ROS callback entry/duration, queue wait,
hash time, Adapter time, observed endpoint QoS, queue peaks/rejections/failures,
CameraInfo totals and lifecycle order. Sensor compatibility gates still execute
before capture; failed gates preserve observations. Thread shutdown/drain is an
owned finalizer before Adapter cleanup, and a join failure is a cleanup failure.

The source SDF remains30Hz/1280x960 with a4ms world physics step. Native header
intervals were mainly32/36ms. This can also conflict with the unchanged1ms CFR
jitter policy, independently of ROS receipt throughput. The recovery neither
rounds a14.2Hz supply up to30Hz nor relaxes CFR timing, duplicates frames, edits
SDF or declares simulation time equal to wall time. A future run may diagnose
this gate without reaching Agent execution. Any separate quantization policy
proposal needs explicit review; no such exception is applied here.

New preparation uses the existing offline preparer with --px4-tmpfs. The pre-PX4
lock probe is now part of the packaged source rather than an in-memory revision.
The new exact SHA, payload/content environment binding and fresh DEV_TEST session
are required before any further Docker/Gazebo/ROS/Agent execution. Preparation
opens no session, changes no old budget and grants no execution authority.

The approved FPS recovery review e74b5118... dispatched one container and was
HALTED by host memory full PSI10.02% exceeding the unchanged10% limit. Two unused
attempts do not authorize reactivation. No guest journal reached the host before
cleanup, so new FPS, Queue results, AVI and Agent execution status are UNKNOWN.
A started container without a collected outcome still consumes one reservation.
Future summaries distinguish started attempts, cumulative reservations and
completed outcomes; the old report's camera=0 described collected outcomes.

The original failed receipt also reports AUDIT_DRAIN_FAILED because the driver
incorrectly combined overall resource verification with Audit completion.
Independent read-only checks found62/62COMMITted events, pending0, verified
checkpoint/chain and SQLite restoration. The offline classifier now checks those
actual Writer facts separately. Host pressure remains a protection failure and
still HALTs the session. No old receipt/Audit/Ledger is rewritten, and this change
provides no authority to rerun the protected session.

## Camera-only DEV_TEST memory window proposal

`prepare_camera_live_review.py --camera-memory` proposes a fresh exact Camera
review with CameraMemoryPolicy. This reuses BuildPressureGuard's existing
Load-duration logic under a separate PERSONAL_CAMERA_MEMORY_WINDOW_V1 mode;
it grants no Load operations. Only the personal Camera dispatcher supplies and
activates this policy. Managed/base watchdogs reject it, old policies keep their
immediate full-PSI gate and old HALTED records are never reclassified or resumed.

The initial host preflight remains strict: full PSI must be at most10%, RAM at
least2GiB and all existing identity/Swap/OOM/CPU/disk checks must pass. During
the newly approved observer window, memory full PSI avg10 above10% is an audited
warning. It HALTs after3seconds of consecutive valid warning samples, with at
least3samples. A recovered sample clears that interval; it cannot clear a latched
failure. Full PSI avg10 at least20% is immediate HALT. Valid observations must be
monotonic and no more than1.5seconds apart. The existing observer lifetime,
scheduling/Audit protections remain active; missing observations are not recovery.

Some PSI above20%, OOM increases or missing/reset OOM evidence, RAM below1GiB,
Swap growth above512MiB, CPU/disk/identity violations remain immediate. Available
RAM below2GiB for3seconds retains its existing HALT. Container memory3GiB,
zero swap, PID128, CPU2 hard limits and cgroup/OOM checks are unchanged. The
Docker daemon is not claimed to have a new hard memory cap. All thresholds concern
host-global signals; lower Camera RSS does not waive a host protection failure.

The failed record has only one full-PSI-above10% sample followed by cancellation;
its continued duration is right-censored. PSI avg10 itself is a rolling signal,
not a claim of a10second continuously stalled execution. Offline replay may
compare policies only up to that final observed sample and cannot predict safety
or success after it. Source attribution remains UNKNOWN despite normal MemAvailable.

The existing read-only daemon sampler is reused for future dockerd/containerd RSS,
Swap and cgroup anon/file/dirty/writeback values. The new diagnostics also retain
selected host meminfo cache/writeback fields and raw PSI totals; missing or
inaccessible fields remain UNKNOWN. These bounded diagnostics accompany HOST_SAMPLE
Audit events and share its timing/gap budget. Guest component leader measurements
remain the existing Supervisor's responsibility and are not process-tree totals.

No Reader/FPS optimization is added by this memory proposal. Its exact2frame/16MiB
consumer, source/Agent, 30FPS/120frames/384x288/64MiB and1msCFR gates remain unchanged.
The candidate is offline-ready only; Camera Live safety, throughput and E2E still
require a new exact approval and a fresh session.

## Overnight goal review (proposal, not activation)

`--overnight --camera-memory --px4-tmpfs` prepares a new exact
CAMERA_E2E_6H_15_V1 goal scope:21600seconds,15integrated attempts, one active
reservation. CameraGoalSessionPolicy reuses CameraLiveAuthority and the same
SQLite OPEN/RESERVE/RESULT/HALT chain. Ordinary failed attempts consume budget;
restarting cannot clear pending, expiry, used count, HALT or the policy fingerprint.
The original30minute/3attempt policy remains unchanged. Only the exact6hour/15
pair with its delegation tag selects the new policy; mixed/arbitrary budgets fail.
All per-attempt240second, CPU2/RAM3GiB/PID128/network none/Mount/content boundaries
remain fixed. Independent restoration selects the policy bound to the same review.

Goal-based development may analyze an ordinary error, apply a minimal implementation
revision, run related regressions/Preflight and dispatch again from the same fresh
active session. It must stop at goal verification, expiry,15used attempts, any
protection failure or any needed scope expansion. A protected HALT never grants
another fresh session automatically. Changes to Mount/content/image/resource
scope require a new approval. Existing command-revision proofs record ordinary
in-scope runtime code revisions; they do not extend authority or reset time.

Preparing the6hour review issues no grants and starts no session. Its exact SHA
requires SESSION_OPEN/INVOKE_TOOL/EXECUTE_AGENT/TERMINATE_AGENT, explicit sealed
Payload reuse and the exact11finding Pydantic approval in the new environment.
Until then development remains offline: no Docker, Gazebo, ROS or Agent execution.

## Observed reliable transfer and timestamp-preserving CFR selection proposal

The approved overnight session ran2attempts. BEST_EFFORT/depth5 received31images
with15.9236HeaderHz and27native-only identities in a common window. The ordinary
QoS revision used RELIABLE/VOLATILE/KEEP_LAST/depth2 and retained the same Docker
prefix, image, resources, Mounts/content and2frame/16MiB work queue. Its common
window had34native/34ROS images with matching original stamps/dimensions/SHA256,
no observed correspondence gap, zero queue rejects and one queue processing failure
at the later CFR gate. This is a bounded observed improvement, not an instrumented
DDS drop count or proof of all-time loss-free transfer. Publisher/subscriber
reliability was observed RELIABLE. The tested QoS setting is now the proposed
Reader default; discovery reports depth0 as supplied by RMW, separately from
explicit requested depth2.

The actual source stamps were all on a4ms grid. The original1msCFR gate cannot
fit even the next30FPS target: the nearest grid offset to33.333333ms is32ms,
1.333333ms away. The existing minimum-gap FPS throttle also skips that32ms
candidate, so the next64ms emission fails CFR. Replaying actual stamps through
the unchanged adapter reproduces this failure. No timestamp is corrected and
no old failure is changed. The session was HALTED for scope change after2/15;
the user's subsequent scope-change permission does not reactivate that authority.

The new explicitly proposed NEAREST_SOURCE file policy keeps the original
SensorAdapter for schema/color/resize validation at an explicitly recorded
conversion-only source rate. A second, bounded selection stage chooses unique
actual frames nearest the30FPS AVI targets. Original stamps remain in every
sidecar row, alongside separate cfr_target_ns and source_jitter_ns. No source
stamp/pixel is invented, repeated or interpolated. Only actual source frames
are discarded, with separate selection/tail counters; queue overflow remains
FAIL and an original source interval exceeding40ms fails. The maximum accepted
source-vs-CFR selection error is20ms (half that maximum source interval), a new
explicit policy replacing the old1ms source-clock acceptance only in this mode.
The Agent still receives a decoded384x288/30FPS/120frame AVI. The existing
2converted-frame/16MiB queue provides the preceding/following candidates.
A capture cannot seal with fewer than120selected frames or pending samples.
DIRECT/default policy retains1ms and its prior10ms upper-bound semantics;
Managed/default behavior is not changed. This mode remains opt-in, requires
new exact review approval and is not yet Camera-Live verified.

`--nearest-source --continue-from <scope-halted-review>` binds the prior2attempt
Ledger/Receipt hashes in a fresh review, limits new reservations to13 and caps
approval/session expiry at the original6hour deadline. It neither restores the
old13unused reservations nor grants another6hours/15attempts. The continuation
policy accepts only the explicit13+2budget and the original deadline tag.
Preparing it creates no grants or live session. Actual frame decode, unchanged
MOG2, Collector, Audit/SQLite restoration and Cleanup are still required.
