"""Dependency-free real process for a separately approved Manager crash experiment."""

import hashlib
import time

# No network, files, subprocesses or credentials. Allows bounded observation of
# the same process across Manager restart, then naturally exits.
time.sleep(30)
print(hashlib.sha256(b"aah-recovery-fixture-v1").hexdigest(), flush=True)
