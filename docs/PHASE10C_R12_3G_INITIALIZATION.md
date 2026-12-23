# Personal initialization 3GiB review

User requested raising the observational memory threshold to3GiB and trying again after R11
stopped at2,163,015,680 bytes. This preparation does not load the model. Existing R11 receipt,
audit, approval and marker remain immutable. Its successful safetensors.load_file wrapper
END is not evidence that strict weight copying, initialization or Ready finished.

Only PersonalLayaInitializationPlan with the explicit PERSONAL_INITIALIZATION_3G_V1 marker
and the V2 initialization time budget may request3GiB. Generic Personal reasoning,
PERSONAL_ENFORCED and Managed defaults remain2GiB. Legacy initialization JSON remains
parseable with no new field. Missing marker, incompatible budget and values above3GiB fail.
The local receipt must report the exact requested threshold; a mismatching successful
backend report is blocked. A memory observation alone grants no execution authority.

The existing1GiB reserve remains: start requires MemAvailable>=4GiB. Observe process-tree
RSS+Swap every50ms and terminate above3GiB; no kernel memory-limit guarantee. Time budgets
remain preflight30/model verification20/staging30/spawn5/child verification5/initialization60/
Host90/cleanup5/overall165 seconds. Single CPU worker, no retries, no inference, offline
library flags, no credentials passed, no sudo/systemd/cgroup/API/download operation.

A fresh review binds model5/environment/lock/implementation/policy/request hashes, a new
request UUID, approval UUID, paths, expiry and max1 initialization/0 inference. The old2GiB
approval is consumed and cannot authorize the new request. AGENTS.md requires an exact
separate approval for a Personal Trial; the existing IntegrationApproval requires a matching
subject digest and review SHA. Only REQUESTED is prepared here. User confirmation of the
new review SHA is required before creating APPROVED and invoking the reviewed argv once.
No existing partial environment or consumed marker is deleted or reused.

Actual memory needed to reach Ready remains UNKNOWN;3GiB is a user-selected trial budget,
not verified sufficient. No automatic increase beyond it. Phase6A BLOCKED / INCONCLUSIVE.
