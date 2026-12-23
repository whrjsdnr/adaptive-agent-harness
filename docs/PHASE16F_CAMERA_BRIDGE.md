# Phase 16-F: camera declarations and ROS 2 bridge review

AAH inspects existing models and prepares sensor bindings. It does not create an
Agent, camera, map or calibration. Research experiments remain halted. Phase 6A
remains BLOCKED / INCONCLUSIVE.

## Existing evidence and model candidates

Phase 16-E permission-recovery Live received 770 PX4 telemetry messages, discovered
38 Gazebo names and 66 ROS topics, with 28 topics having publishers. It received
no Image, CompressedImage or CameraInfo. Its completed one-run authority cannot
authorize Phase 16-F. Its standard-path probes did not find parameter_bridge or
the ros_gz_bridge share directory; these are not an exhaustive package inventory.

The pinned Runtime includes x500_mono_cam and x500_mono_cam_down (mono_cam,
1280x960, 30 Hz declaration), x500_depth (OakD-Lite RGB 1920x1080 and depth
640x480, both 30 Hz declarations), and x500_gimbal (1280x720, 30 Hz declaration).
None of these declarations proves publication. Default x500 has no camera in
its selected include closure. Bare local include names are joined only against
the pinned inventory; paths, Fuel URLs and absent resources remain unresolved.

The mono and OakD RGB declarations omit format; actual encoding remains UNKNOWN.
OakD depth declares R_FLOAT32 and is not an RGB/BGR input. The gimbal image repeats
the format element; the inspector retains both entries and leaves encoding
unknown pending SDF validation. Frame declarations say camera_link; this does not
establish an optical frame or a valid calibration. Missing explicit image and
CameraInfo topics are not replaced with guessed Gazebo defaults.

## Bridge contract

The official [Jazzy source](https://github.com/gazebosim/ros_gz/tree/jazzy) supports
Harmonic. Its [bridge types and examples](https://github.com/gazebosim/ros_gz/blob/jazzy/ros_gz_bridge/README.md)
include gz.msgs.Image / sensor_msgs/msg/Image and gz.msgs.CameraInfo /
sensor_msgs/msg/CameraInfo. Source compatibility is distinct from the installed
binary's ABI and dependency closure.

`SimulatorAdapter.plan_camera_bridge` reuses SimulationTopicBinding and the world
planning boundary. It accepts explicit, bounded Image/CameraInfo bindings, rejects
duplicate and unsafe topic names, and renders YAML with GZ_TO_ROS only,
SENSOR_DATA QoS, depth one queues and non-lazy subscriptions. No control/service
bridge is generated. It proposes an argv list for parameter_bridge, preserves
simulation timestamps and does not override frame_id. It grants no execution
authority or DATA_FIT PASS. Config hash and mappings can be reviewed/persisted
through existing artifact paths. The configuration is offline-tested, not tested
against an installed ros_gz_bridge parser or executable.

The package candidate is ros-jazzy-ros-gz-bridge from the official ROS repository.
ros-jazzy-ros-gz-image is an alternative image_transport path, not automatically
an additional required package. Exact Debian version, amd64 SHA, repository
signature, transitive closure and ELF resolution remain unverified. Nothing is
installed or downloaded. A source package.xml version is not a binary lock.

## Remaining integration gates

1. Verify the selected image's full bridge inventory and dependencies in an
   approved read-only probe. If absent, prepare an exact signed-package lock and
   isolated image change for separate review; preserve the qualified image.
2. Replace the fixed x500-only spawn contract with a hash-bound existing camera
   model selection. Validate its unchanged include/resource closure and headless
   Ogre2 renderer. No silent modification of old approved support artifacts.
3. Observe actual Gazebo image type/publisher/payload and bind the discovered
   topic names. The qualified custom gz helper currently supports name listing,
   not arbitrary stock gz topic flags.
4. Run Gazebo, bridge and Reader within the same network-none namespace, loopback,
   GZ_PARTITION and ROS_DOMAIN_ID; verify actual QoS and message delivery. Preserve
   timestamps and frames; synchronization and absolute latency remain UNKNOWN.
5. Feed received samples through observed_data_profile, CompatibilityEngine and
   existing SensorAdapter. Do not equate Graph presence with availability. Resize,
   RGB/BGR conversion and throttling retain the existing calibration/time guards;
   depth-to-color invention is prohibited.
6. The registered CPU MOG2 Agent consumes video files/camera indices, not ROS 2.
   A bounded native-video delivery and result collector still need qualification.
   Its fixed-camera zone semantics are not qualified for a moving drone. Do not
   modify its source or treat a bridge plan as Harness/Agent E2E evidence.

No Phase 16-F Live session is active. No new VERIFIED Live verdict is issued.
New exact approval is meaningful after the missing runtime and launch contracts
are concretely reviewable. Existing images, user maps, source, Receipt/Audit/Ledger
and exhausted sessions remain preserved.
