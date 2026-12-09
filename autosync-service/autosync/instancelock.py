"""Single instance lock of the service and the launcher (data/service.lock).

Kept apart from server.py, so that the launcher takes the lock without
importing the web framework first (startup time).
"""

from __future__ import annotations

import os
from pathlib import Path

# Byte locked in the lock file, away from the PID written at its start (on
# Windows a locked byte cannot be read by another process).
_LOCK_OFFSET = 1 << 20


def acquire_instance_lock(path: Path):
    """Exclusive lock on `path`, held as long as the returned file stays open.

    Returns (file, None), or (None, pid of the holder as written in the file)
    when another instance holds it. The lock goes with the process, so a crash
    never leaves a stale one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT), "r+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(_LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.seek(0)
        holder = handle.read(32).decode("ascii", "replace").split("\n")[0].strip()
        handle.close()
        return None, holder or "?"
    handle.seek(0)
    handle.write(f"{os.getpid()}\n".encode("ascii").ljust(32))
    handle.flush()
    return handle, None
