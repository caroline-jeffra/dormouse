import threading
import time

import pytest

from dormouse.parallel import Failed, iter_isolated, map_isolated


def test_results_keep_input_order_whatever_the_worker_count() -> None:
    def slow_first(n: int) -> int:
        time.sleep(0.05 if n == 0 else 0)
        return n * n

    items = list(range(8))
    expected = [n * n for n in items]
    assert map_isolated(slow_first, items, workers=1) == expected
    assert map_isolated(slow_first, items, workers=4) == expected


def test_one_failure_is_isolated_to_its_item() -> None:
    def work(n: int) -> int:
        if n == 2:
            raise ValueError("boom")
        return n

    out = map_isolated(work, [1, 2, 3], workers=3)
    assert out[0] == 1
    assert out[2] == 3
    assert isinstance(out[1], Failed)
    assert isinstance(out[1].error, ValueError)


def test_sequential_mode_stays_on_the_calling_thread() -> None:
    seen = map_isolated(lambda _: threading.get_ident(), [1, 2, 3], workers=1)
    assert set(seen) == {threading.get_ident()}


def test_concurrency_is_bounded_by_the_worker_count() -> None:
    lock = threading.Lock()
    running = 0
    peak = 0

    def work(_: int) -> None:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.02)
        with lock:
            running -= 1

    map_isolated(work, list(range(12)), workers=3)
    assert 1 < peak <= 3


@pytest.mark.parametrize("workers", [0, -1])
def test_nonpositive_workers_fall_back_to_sequential(workers: int) -> None:
    assert map_isolated(lambda n: n, [1, 2], workers=workers) == [1, 2]


def test_iter_isolated_yields_each_item_as_it_completes() -> None:
    release = threading.Event()

    def work(n: int) -> int:
        if n == 0:
            assert release.wait(timeout=5)
        return n

    results = iter_isolated(work, [0, 1], workers=2)
    assert next(results) == (1, 1)
    release.set()
    assert list(results) == [(0, 0)]


def test_iter_isolated_is_lazy_when_sequential() -> None:
    calls: list[int] = []

    def work(n: int) -> int:
        calls.append(n)
        return n

    results = iter_isolated(work, [1, 2, 3], workers=1)
    assert next(results) == (0, 1)
    assert calls == [1]


def test_stopping_early_does_not_wait_for_queued_items() -> None:
    started: list[int] = []

    def work(n: int) -> int:
        started.append(n)
        time.sleep(0.2)
        return n

    begin = time.monotonic()
    for _ in iter_isolated(work, list(range(20)), workers=2):
        break
    assert time.monotonic() - begin < 1.5
    assert len(started) < 20
