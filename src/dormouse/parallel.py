"""Bounded fan-out for per-item work that must never touch the database."""

from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass


@dataclass(frozen=True)
class Failed:
    """The outcome of one item whose work raised; the others are unaffected."""

    error: Exception


def iter_isolated[T, R](
    work: Callable[[T], R], items: Sequence[T], *, workers: int
) -> Iterator[tuple[int, R | Failed]]:
    """Run ``work`` over ``items`` on at most ``workers`` threads, yielding as each finishes.

    Yields ``(index, outcome)`` pairs in completion order, so callers can persist each result
    as soon as it exists. ``workers <= 1`` runs lazily on the calling thread. An exception from
    one item becomes a ``Failed`` for that item only. Closing the iterator early (a ``break``,
    an exception in the caller, Ctrl-C) cancels the items not yet started instead of waiting
    for them. ``work`` must not use shared mutable state such as a database session.
    """

    def guarded(item: T) -> R | Failed:
        try:
            return work(item)
        except Exception as exc:
            return Failed(exc)

    if workers <= 1 or len(items) <= 1:
        for index, item in enumerate(items):
            yield index, guarded(item)
        return
    pool = ThreadPoolExecutor(max_workers=min(workers, len(items)))
    try:
        pending: dict[Future[R | Failed], int] = {
            pool.submit(guarded, item): index for index, item in enumerate(items)
        }
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in sorted(done, key=pending.__getitem__):
                yield pending.pop(future), future.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def map_isolated[T, R](
    work: Callable[[T], R], items: Sequence[T], *, workers: int
) -> list[R | Failed]:
    """Like ``iter_isolated`` but waits for everything and returns results in input order."""
    results: list[R | Failed] = [Failed(RuntimeError("not run"))] * len(items)
    for index, outcome in iter_isolated(work, items, workers=workers):
        results[index] = outcome
    return results
