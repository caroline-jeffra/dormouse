import threading
from pathlib import Path

import pytest

from dormouse.lock import LockHeldError, run_lock


def test_the_lock_is_exclusive_across_threads_and_released_after(tmp_path: Path) -> None:
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with run_lock(tmp_path):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    assert held.wait(5)
    with pytest.raises(LockHeldError), run_lock(tmp_path):
        pass
    release.set()
    thread.join(5)
    with run_lock(tmp_path):
        pass


def test_the_lock_is_released_when_the_body_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="boom"), run_lock(tmp_path):
        raise ValueError("boom")
    with run_lock(tmp_path):
        pass
