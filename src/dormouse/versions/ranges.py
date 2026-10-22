"""Ranges: what a declared constraint allows, as a union of version intervals."""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field

from dormouse.versions.base import Version


@dataclass(frozen=True)
class Bound:
    version: Version
    inclusive: bool


@dataclass(frozen=True)
class Interval:
    """Versions between two optional bounds, optionally narrowed by an ecosystem predicate.

    ``admit`` carries per-ecosystem prerelease rules, such as npm's: a prerelease matches
    only when a comparator of the same set names a prerelease of the same major.minor.patch.
    """

    lower: Bound | None = None
    upper: Bound | None = None
    admit: Callable[[Version], bool] | None = field(default=None, compare=False)

    def contains(self, v: Version) -> bool:
        if self.lower is not None and not (
            v > self.lower.version or (self.lower.inclusive and v == self.lower.version)
        ):
            return False
        if self.upper is not None and not (
            v < self.upper.version or (self.upper.inclusive and v == self.upper.version)
        ):
            return False
        return self.admit is None or self.admit(v)

    def intersect(self, other: "Interval") -> "Interval | None":
        """The overlap of two intervals (dropping ``admit``), or None when empty."""
        lower = _tighter(self.lower, other.lower, prefer_greater=True)
        upper = _tighter(self.upper, other.upper, prefer_greater=False)
        if lower is not None and upper is not None:
            if lower.version > upper.version:
                return None
            if lower.version == upper.version and not (lower.inclusive and upper.inclusive):
                return None
        return Interval(lower, upper)


def _tighter(a: Bound | None, b: Bound | None, *, prefer_greater: bool) -> Bound | None:
    if a is None or b is None:
        return a if b is None else b
    if a.version == b.version:
        return Bound(a.version, a.inclusive and b.inclusive)
    return a if (a.version > b.version) == prefer_greater else b


def intersect_all(intervals: Iterable[Interval]) -> Interval | None:
    result: Interval | None = Interval()
    for interval in intervals:
        if result is None:
            return None
        result = result.intersect(interval)
    return result


def intersect_unions(a: Sequence[Interval], b: Sequence[Interval]) -> tuple[Interval, ...]:
    """The intersection of two unions of intervals, as a union."""
    pieces = (x.intersect(y) for x in a for y in b)
    return tuple(p for p in pieces if p is not None)


@dataclass(frozen=True)
class Range:
    """The set of versions a constraint allows, for one ecosystem."""

    ecosystem: str
    text: str

    def contains(self, v: Version) -> bool:
        raise NotImplementedError

    def _candidates(self) -> Iterator[Version]:
        """Versions that include the range's minimum whenever it has one."""
        raise NotImplementedError

    def minimum(self) -> Version | None:
        """The lowest version the range allows, or None when it allows none.

        A stable version is preferred: ``^1.2.3-beta`` gives ``1.2.3`` and Composer's
        ``>=7.4.0.0-dev`` gives ``7.4.0``. A prerelease is returned only when no stable
        candidate is in range. ``*`` gives the zero version ``0.0.0``.
        """
        allowed = sorted({c for c in self._candidates() if self.contains(c)})
        stable = [c for c in allowed if not c.is_prerelease]
        if stable:
            return stable[0]
        return allowed[0] if allowed else None


def expand(v: Version) -> Iterator[Version]:
    """``v`` and the release it is a prerelease of."""
    yield v
    if v.is_prerelease:
        yield v._release()


@dataclass(frozen=True)
class IntervalRange(Range):
    """A range that is exactly a union of intervals (npm, Composer).

    ``zeros`` are the lowest versions of the ecosystem, candidates for an unbounded interval.
    """

    intervals: tuple[Interval, ...] = ()
    zeros: tuple[Version, ...] = ()

    def contains(self, v: Version) -> bool:
        return (
            bool(self.zeros)
            and type(v) is type(self.zeros[0])
            and any(i.contains(v) for i in self.intervals)
        )

    def _candidates(self) -> Iterator[Version]:
        for interval in self.intervals:
            lower = interval.lower
            if lower is None:
                yield from self.zeros
            elif lower.inclusive:
                yield from expand(lower.version)
            else:
                yield from expand(lower.version._successor())
