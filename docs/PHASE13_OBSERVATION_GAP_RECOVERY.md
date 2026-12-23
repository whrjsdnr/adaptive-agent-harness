# Phase 13 observation gap recovery

The previous Live attempt is preserved as BLOCKED. It recorded a maximum gap
of 2.6266 seconds against the unchanged one-second limit, then cancelled its
owned build and confirmed termination/cleanup. Resource readings were within
their pressure limits. No image was accepted. The old run did not separately
time proc/statvfs reads, SQLite commit, Python scheduling and transport work;
its exact root cause remains UNKNOWN.

The confirmed structural defect was synchronous Audit persistence inside the
observation/control loop. A slow read could also prevent that loop from noticing
its own stale samples until the read returned. The repair removes both couplings
without increasing resource thresholds or ignoring missing observations.

## Responsibilities

```mermaid
flowchart LR
    O[Host observer] -->|nonblocking submission| Q[Bounded Audit queue]
    Q --> W[SQLite writer]
    C[Build controller] -->|memory-only heartbeat check| O
    C -->|owned build ID start or cancel| B[Engine request thread]
    R[Result collector] -->|memory-only safety check| O
    R -->|stop and verify durable drain| W
```

`BuildObservation` schedules independent 250ms reads. The observer performs
required proc/PSI/statvfs reads and resource decisions; it never executes a
Docker command or commits SQLite. The controller polls the latest completed
sample independently, so a blocked sampler can trigger cancellation before its
read finishes. Source reads and Python scheduling are still observational:
this does not provide real-time scheduling or kernel isolation, and whole-process
GIL/OS stalls remain possible.

`QueuedBuildAudit` uses `put_nowait` with 32 slots and a 64KiB record limit.
SQLite runs only on the writer path. The prepared sink opens its connection in
that thread and uses BEGIN IMMEDIATE for atomic chain append; it does not share
a main-thread SQLite connection. Queue overflow, writer exceptions, five-second
writer stalls, failed drain, and rejected records are explicit blockers.
No accepted image may omit enqueued Audit records.

The result collector checks only in-memory safety state while saving and
verifying the image. It publishes image qualification only after the observer
stops, every queued record commits, and resource ownership/cleanup checks pass.
Receipt errors retain their original build failure and create fallback evidence
when storage allows. A final RECEIPT_STORED Audit entry binds the Receipt hash.
Readiness requires the successful runner outcome and complete Audit evidence,
not a partial qualification file alone.

## Unchanged safety and cancellation

The policy retains 250ms observation, maximum gap 1s, minimum MemAvailable
4GiB, memory PSI some/full avg10 limits 10%/5%, CPU PSI some avg10 80%, disk
free minimum 8GiB at both roots, maximum Swap growth 256MiB, build 300s,
cancellation 5s, cleanup 5s, overall 900s and zero tolerated observation errors.
Queue size and writer-stall bounds are additional explicit persistence policy;
they do not relax any resource limit.

The same owned build-ID cancellation protocol is reused. Cancel response alone
is insufficient: the original Engine response must be terminal and its local
thread must stop. Unknown daemon termination stays BLOCKED. Observer shutdown,
writer drain and final ownership inspection share the remaining cleanup budget.
No daemon or unrelated process/build is signalled. BuildKit CPU/RAM/PID hard
caps remain NOT ENFORCED. All CPU/memory/disk samples are host-wide rather than
individual build measurements.

## Timing evidence

All timings use monotonic clocks. Samples carry independent proc identity,
meminfo, memory/CPU PSI, CPU stat, diskstats and per-root statvfs durations.
The observer records target/actual start, sample completion and wait excess.
The writer records enqueue time, queue wait and sink/commit start/end. Engine
transport records connect, request upload, response wait/read and JSON work.
The prepared collector records Docker status queries, file hashes, context and
bundle verification, archive validation, artifact writes and Receipt storage.
If a read has not returned when its heartbeat becomes stale, the failure also
retains its pending I/O label/start and completed read timings. A non-returning
read therefore does not erase the known boundary; a boundary without sufficient
evidence remains UNKNOWN.

A model-free local Fixture injects one 2.627s SQLite sink delay into the frozen
old implementation and the repaired path. The measured old maximum sample gap
was 2.635s and BLOCKED; the repaired path completed with a maximum gap of 0.250s
and every record persisted. A private Unix-socket synthetic Engine response
delayed 1.3s also completed with a 0.250s gap. These are controlled real-thread,
real-SQLite/local-socket results, not proof that SQLite caused the historical
Live gap, and not Docker image generation success.

A second in-flight case delays the fourth SQLite write, after the mock build
has started. It recorded 2.886s before repair versus 0.250s after repair. Both
local SQLite chains were verified. The repaired controller also cancelled a
private Unix-socket synthetic request on injected memory pressure, received its
terminal cancellation response, and drained its Audit records. No Docker daemon
was involved in these fixtures.

Additional unit faults cover saturated queues, writer exceptions/stalls,
delayed proc reads, delayed observer scheduling, cancellation failure, timeout,
receipt storage failure and duplicate execution. A slow proc Fixture confirms
the controller can initiate cancellation while the read is still blocked.

## New execution boundary

The fresh workspace is
`artifacts/phase13-observation-gap-recovery-20261022/`. Its unapproved review
binds the new implementation, policy, runner, command, unique ID/tag/output and
unchanged COPY context/bundle/base. `--validate-only` rechecks the original
5,895 files and 89 links without Docker dispatch or grants. The consumed previous
approval/marker/Receipt is never reused or modified.

After new exact approval, only one COPY-only build and its owned cancellation,
image verification, Audit and cleanup are permitted. Qualified images are
retained; owned partial images remain quarantined. No global prune or foreign
resource deletion is performed. APT, PX4/plugin/type regeneration, downloads,
SITL/Gazebo/DDS and host changes remain prohibited. Existing Core, Managed
Runtime, user maps, models, environments and locks are preserved.

RUNTIME_OCI_IMAGE_VERIFIED remains pending a new approved Live run. Phase 6A
remains BLOCKED / INCONCLUSIVE.
