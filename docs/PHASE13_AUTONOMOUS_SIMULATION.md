# Personal autonomous simulation DEV_TEST

The explicit user instruction authorizes one bounded development session, including
code/configuration corrections and new exact attempt grants without repeated user
approval. This authority does not apply to Managed Runtime or physical hardware.

`SimulationDevelopmentPolicy` binds the accepted image and canonical project root.
The append-only SQLite authority binds the original policy, each exact attempt
scope, implementation hash, correction rationale, three integration grants and
result Receipt hash. Reserve commits before dispatch; failures consume a slot.
An unfinished reservation blocks another attempt after a crash or restart.
Opening an existing authority never resets usage, expiry or safety stops.

Ceilings: 10 attempts, 90 minutes from activation, one pending simulation,
180 seconds/container, CPU quota 2, RAM 3GiB, PID 128, network none, no download,
no paid API, no hardware control. Existing single-use scopes use the tighter
150-second container/215-second total/5-second cleanup budgets and Balanced
host/guest watchdogs. Existing exact-review receipts and ledgers remain immutable.

OOM, pressure, resource-policy violations, foreign-resource interference,
unconfirmed cleanup, integrity/Audit/Receipt failures, outside-scope operations
and expiry halt the session. Known CLI/startup/Discovery/DDS/ROS/Adapter errors
may be corrected only with a new rationale and exact attempt scope. A nonzero
Gazebo graph CLI query fails immediately; a successful empty graph remains a
bounded readiness observation. CLI registration errors are distinct from server
readiness. No successful E2E claim without four typed live topics, Adapter,
SQLite restoration in another process, and verified cleanup and Audit.

The native runtime lacks the optional `gz-transport13-cli` frontend. Personal
code tests may build the small `gazebo_cli.cc` adapter in the bounded isolated
container, using installed headers/libraries only. This does not rebuild PX4,
plugins or images. The ELF is exported through bounded captured output, hashed,
and mounted read-only for later attempts; `/work` remains noexec. The adapter
supports graph queries and the existing x500 simulation creation request only.
Unsupported service requests fail. A private 1MiB `/tmp` tmpfs supports PX4's
hard-coded lock/socket paths; kernel evidence, ownership and exact mount flags
are required, and the 3GiB total cgroup RAM cap is unchanged.

Successful completion appends COMPLETE and disables all remaining slots.

Phase 6A remains BLOCKED / INCONCLUSIVE. Absolute latency/loss are UNKNOWN
without synchronized clocks and publisher sequence evidence.
