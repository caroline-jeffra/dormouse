"""npm SemVer 2.0 versions and ranges, matching node-semver's strict mode."""

import re
from dataclasses import dataclass, replace
from functools import partial
from typing import ClassVar

from dormouse.contract.snapshot import ECOSYSTEM_NPM
from dormouse.versions.base import Version
from dormouse.versions.ranges import Bound, Interval, IntervalRange, intersect_all

# node-semver's limits: longer strings and unsafe integers are rejected outright.
MAX_LENGTH = 256
MAX_SAFE_INTEGER = 2**53 - 1

_NUM = r"0|[1-9]\d*"
_PRE_ID = r"(?:0|[1-9]\d*|\d*[a-zA-Z-][a-zA-Z0-9-]*)"
_BUILD_ID = r"[0-9A-Za-z-]+"
_VERSION = re.compile(
    rf"[v=\s]*({_NUM})\.({_NUM})\.({_NUM})"
    rf"(?:-({_PRE_ID}(?:\.{_PRE_ID})*))?"
    rf"(?:\+({_BUILD_ID}(?:\.{_BUILD_ID})*))?",
    re.ASCII,
)

type PreId = int | str


@dataclass(frozen=True, eq=False)
class NpmVersion(Version):
    ecosystem: ClassVar[str] = ECOSYSTEM_NPM
    zero_minor_is_major: ClassVar[bool] = True

    prerelease: tuple[PreId, ...] = ()

    def _key(self) -> tuple[int, int, int, int, tuple[tuple[int, int, str], ...]]:
        # A release sorts after all its prereleases; numeric identifiers sort before
        # alphanumeric ones; build metadata is ignored.
        pre = tuple((0, i, "") if isinstance(i, int) else (1, 0, i) for i in self.prerelease)
        return (self.major, self.minor, self.patch, 0 if self.prerelease else 1, pre)

    def _release(self) -> "NpmVersion":
        return make(self.major, self.minor, self.patch)

    def _successor(self) -> "NpmVersion":
        # As node-semver's minVersion: 1.2.3 -> 1.2.4, 1.2.3-beta -> 1.2.3-beta.0.
        if self.prerelease:
            return make(self.major, self.minor, self.patch, (*self.prerelease, 0))
        return make(self.major, self.minor, self.patch + 1)


def make(
    major: int, minor: int, patch: int, pre: tuple[PreId, ...] = (), text: str | None = None
) -> NpmVersion:
    """A version; ``text`` defaults to the canonical form (no build metadata)."""
    if text is None:
        text = f"{major}.{minor}.{patch}"
        if pre:
            text += "-" + ".".join(str(i) for i in pre)
    return NpmVersion(
        text=text, major=major, minor=minor, patch=patch, is_prerelease=bool(pre), prerelease=pre
    )


def _pre_ids(raw: str | None) -> tuple[PreId, ...] | None:
    if not raw:
        return ()
    ids: list[PreId] = []
    for part in raw.split("."):
        if part.isdigit():
            n = int(part)
            if n > MAX_SAFE_INTEGER:
                return None
            ids.append(n)
        else:
            ids.append(part)
    return tuple(ids)


def parse(text: str) -> NpmVersion | None:
    """Parse a strict SemVer 2.0 version, tolerating a leading ``v``/``=`` and whitespace."""
    if len(text) > MAX_LENGTH:
        return None
    m = _VERSION.fullmatch(text.strip())
    if m is None:
        return None
    nums = [int(g) for g in m.group(1, 2, 3)]
    if any(n > MAX_SAFE_INTEGER for n in nums):
        return None
    pre = _pre_ids(m.group(4))
    if pre is None:
        return None
    return make(nums[0], nums[1], nums[2], pre, text)


# --- Ranges: a port of node-semver's strict (non-loose, no includePrerelease) grammar. ---

MAX_RANGE_LENGTH = 2048

_XID = r"0|[1-9]\d*|[xX*]"
_XPLAIN = (
    rf"([v=\s]*)({_XID})(?:\.({_XID})(?:\.({_XID})(?:-({_PRE_ID}(?:\.{_PRE_ID})*))?)?)?"
    rf"(?:\+{_BUILD_ID}(?:\.{_BUILD_ID})*)?"
)
_HYPHEN = re.compile(rf"\s*{_XPLAIN}\s+-\s+{_XPLAIN}\s*", re.ASCII)
_COMPARATOR = re.compile(rf"(<=|>=|<|>|=)?{_XPLAIN}", re.ASCII)
_TILDE = re.compile(rf"~>?{_XPLAIN}", re.ASCII)
_CARET = re.compile(rf"\^{_XPLAIN}", re.ASCII)
# `>= 1.2.3` means `>=1.2.3`; only when a version follows, so `> = 1` stays invalid.
_OPERATOR_SPACE = re.compile(r"(<=|>=|~>|[<>=~^])\s+(?=[0-9vxX*])")
_OR = re.compile(r"\s*\|\|\s*")

ZEROS = (make(0, 0, 0), make(0, 0, 0, (0,)))

type Primitive = tuple[str, NpmVersion]

_ANY: list[Primitive] = []
_NOTHING: list[Primitive] = [("<", make(0, 0, 0, (0,)))]


class _InvalidRangeError(Exception):
    pass


@dataclass(frozen=True)
class _Partial:
    """An x-range operand such as ``1.2.x``: None stands for a wildcard or missing part."""

    major: int | None
    minor: int | None
    patch: int | None
    pre: tuple[PreId, ...]
    prefix: str


def _bound(major: int, minor: int, patch: int, pre: tuple[PreId, ...] = ()) -> NpmVersion:
    if max(major, minor, patch) > MAX_SAFE_INTEGER:
        raise _InvalidRangeError
    return make(major, minor, patch, pre)


def _partial(m: re.Match[str], start: int) -> _Partial:
    prefix, major, minor, patch, pre = m.group(start, start + 1, start + 2, start + 3, start + 4)
    values: list[int | None] = []
    for part in (major, minor, patch):
        if part is None or part in ("x", "X", "*"):
            values.append(None)
        elif values and values[-1] is None:
            raise _InvalidRangeError  # 1.x.5
        else:
            values.append(int(part))
    pre_ids = _pre_ids(pre)
    if pre_ids is None or "=" in prefix:  # `== 1`
        raise _InvalidRangeError
    return _Partial(values[0], values[1], values[2], pre_ids, prefix)


def _caret(x: _Partial) -> list[Primitive]:
    major, minor, patch = x.major, x.minor, x.patch
    if major is None:
        return _ANY
    if minor is None:
        return [(">=", _bound(major, 0, 0)), ("<", _bound(major + 1, 0, 0, (0,)))]
    if patch is None:
        upper = _bound(0, minor + 1, 0, (0,)) if major == 0 else _bound(major + 1, 0, 0, (0,))
        return [(">=", _bound(major, minor, 0)), ("<", upper)]
    if major == 0 and minor == 0:
        upper = _bound(0, 0, patch + 1, (0,))
    elif major == 0:
        upper = _bound(0, minor + 1, 0, (0,))
    else:
        upper = _bound(major + 1, 0, 0, (0,))
    return [(">=", _bound(major, minor, patch, x.pre)), ("<", upper)]


def _tilde(x: _Partial) -> list[Primitive]:
    major, minor, patch = x.major, x.minor, x.patch
    if major is None:
        return _ANY
    if minor is None:
        return [(">=", _bound(major, 0, 0)), ("<", _bound(major + 1, 0, 0, (0,)))]
    lower = _bound(major, minor, 0) if patch is None else _bound(major, minor, patch, x.pre)
    return [(">=", lower), ("<", _bound(major, minor + 1, 0, (0,)))]


def _xrange(op: str, x: _Partial) -> list[Primitive]:
    major, minor, patch = x.major, x.minor, x.patch
    if major is not None and minor is not None and patch is not None:
        if x.prefix not in ("", "v"):
            raise _InvalidRangeError  # `vv1.2.3` is not a version, though `vv1` is a range
        return [(op or "=", _bound(major, minor, patch, x.pre))]
    if op == "=":
        op = ""
    if major is None:
        return _NOTHING if op in (">", "<") else _ANY
    if op:
        if op in (">", "<="):
            # `>1.2` is `>=1.3.0`; `<=1.2` is `<1.3.0-0`.
            op = ">=" if op == ">" else "<"
            major, minor = (major + 1, 0) if minor is None else (major, minor + 1)
        return [(op, _bound(major, minor or 0, 0, (0,) if op == "<" else ()))]
    if minor is None:
        return [(">=", _bound(major, 0, 0)), ("<", _bound(major + 1, 0, 0, (0,)))]
    return [(">=", _bound(major, minor, 0)), ("<", _bound(major, minor + 1, 0, (0,)))]


def _hyphen(a: _Partial, b: _Partial) -> list[Primitive]:
    out: list[Primitive] = []
    if a.major is not None:
        pre = a.pre if a.patch is not None else ()
        out.append((">=", _bound(a.major, a.minor or 0, a.patch or 0, pre)))
    if b.major is None:
        pass
    elif b.minor is None:
        out.append(("<", _bound(b.major + 1, 0, 0, (0,))))
    elif b.patch is None:
        out.append(("<", _bound(b.major, b.minor + 1, 0, (0,))))
    else:
        out.append(("<=", _bound(b.major, b.minor, b.patch, b.pre)))
    return out


def _comparator(token: str) -> list[Primitive]:
    if m := _CARET.fullmatch(token):
        return _caret(_partial(m, 1))
    if m := _TILDE.fullmatch(token):
        return _tilde(_partial(m, 1))
    if m := _COMPARATOR.fullmatch(token):
        return _xrange(m.group(1) or "", _partial(m, 2))
    raise _InvalidRangeError


def _comparator_set(text: str) -> list[Primitive]:
    if m := _HYPHEN.fullmatch(text):
        return _hyphen(_partial(m, 1), _partial(m, 6))
    return [p for token in _OPERATOR_SPACE.sub(r"\1", text).split() for p in _comparator(token)]


def _admit(prerelease_tuples: frozenset[tuple[int, int, int]], v: Version) -> bool:
    return not v.is_prerelease or (v.major, v.minor, v.patch) in prerelease_tuples


def _piece(op: str, v: NpmVersion) -> Interval:
    if op in (">=", ">"):
        return Interval(lower=Bound(v, op == ">="))
    if op in ("<=", "<"):
        return Interval(upper=Bound(v, op == "<="))
    return Interval(Bound(v, True), Bound(v, True))


def _interval(primitives: list[Primitive]) -> Interval | None:
    interval = intersect_all(_piece(op, v) for op, v in primitives)
    if interval is None:
        return None
    tuples = frozenset((v.major, v.minor, v.patch) for _, v in primitives if v.prerelease)
    return replace(interval, admit=partial(_admit, tuples))


def parse_range(text: str) -> IntervalRange | None:
    """Parse an npm range; None for anything else (dist-tags, ``npm:``/``file:``/git specs).

    An empty string is ``*``, as in node-semver.
    """
    if len(text) > MAX_RANGE_LENGTH or ":" in text or "/" in text:
        return None
    try:
        sets = [_comparator_set(part) for part in _OR.split(text.strip())]
    except _InvalidRangeError:
        return None
    intervals = tuple(i for i in map(_interval, sets) if i is not None)
    return IntervalRange(ECOSYSTEM_NPM, text, intervals=intervals, zeros=ZEROS)
