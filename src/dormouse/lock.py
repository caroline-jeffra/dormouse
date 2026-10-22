"""One check or digest run at a time, across the CLI and the server's scheduler."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class LockHeldError(RuntimeError):
    """Another check or digest run holds the lock; try again later."""


@contextmanager
def run_lock(data_dir: Path) -> Iterator[None]:
    """Hold ``<data_dir>/run.lock`` for the duration, or raise ``LockHeldError`` at once.

    ``flock`` locks belong to the open file, so a fresh descriptor per acquisition makes this
    exclusive between threads as well as processes; the kernel drops it if the process dies.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(data_dir / "run.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockHeldError("another check or digest run is in progress") from exc
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
