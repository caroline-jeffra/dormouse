"""Bounded fan-out for per-repo work that touches git and the filesystem, never the database."""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


@dataclass(frozen=True)
class Failed:
    """The outcome of one item whose work raised; the others are unaffected."""

    error: Exception


def map_isolated[T, R](
    work: Callable[[T], R], items: Sequence[T], *, workers: int
) -> list[R | Failed]:
    """Run ``work`` over ``items`` on at most ``workers`` threads, results in input order.

    ``workers <= 1`` runs sequentially on the calling thread. An exception from one item
    becomes a ``Failed`` for that item only. ``work`` must not use shared mutable state such
    as a database session: callers persist the results on their own thread afterwards.
    """

    def guarded(item: T) -> R | Failed:
        try:
            return work(item)
        except Exception as exc:
            return Failed(exc)

    if workers <= 1 or len(items) <= 1:
        return [guarded(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
        return list(pool.map(guarded, items))
