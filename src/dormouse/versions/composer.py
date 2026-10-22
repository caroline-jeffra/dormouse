"""Composer versions: composer/semver's normalisation, ordered as PHP's ``version_compare``."""

import re
from dataclasses import dataclass
from typing import ClassVar

from dormouse.contract.snapshot import ECOSYSTEM_PACKAGIST
from dormouse.versions.base import Version
from dormouse.versions.ranges import Bound, Interval, IntervalRange, intersect_unions

MAX_LENGTH = 256

_MODIFIER = r"[._-]?(?:(stable|beta|b|RC|alpha|a|patch|pl|p)((?:[.-]?\d+)*+)?)?([.-]?dev)?"
_STABILITIES = r"stable|RC|beta|alpha|dev"

_ALIAS = re.compile(r"^([^,\s]++) ++as ++([^,\s]++)$")
_STABILITY_FLAG = re.compile(rf"@(?:{_STABILITIES})$", re.IGNORECASE)
_BUILD = re.compile(r"^([^,\s+]++)\+\S++$")
_CLASSICAL = re.compile(rf"^v?(\d{{1,5}}+)(\.\d++)?(\.\d++)?(\.\d++)?{_MODIFIER}$", re.IGNORECASE)
_DATE = re.compile(
    rf"^v?(\d{{4}}(?:[.:-]?\d{{2}}){{1,6}}(?:[.:-]?\d{{1,3}}){{0,2}}){_MODIFIER}$", re.IGNORECASE
)
_DEV_SUFFIX = re.compile(r"^(.*?)[.-]?dev$", re.IGNORECASE | re.DOTALL)
_BRANCH = re.compile(r"^v?(\d++)(\.(?:\d++|[xX*]))?(\.(?:\d++|[xX*]))?(\.(?:\d++|[xX*]))?$")
_NORMALIZED = re.compile(r"(\d+(?:\.\d+)*)(?:-(alpha|beta|RC|patch)((?:[.-]?\d+)*))?(-dev)?")

_EXPANDED = {"a": "alpha", "b": "beta", "p": "patch", "pl": "patch", "rc": "RC"}

# PHP version_compare's special-form order; a number ranks between RC and patch.
_DEV, _NUMBER = 0, 4
_SPECIAL = {"alpha": 1, "beta": 2, "RC": 3, "patch": 5}
_END = (_NUMBER, -1)  # a version that has run out of parts

type Token = tuple[int, int]


@dataclass(frozen=True, eq=False)
class ComposerVersion(Version):
    ecosystem: ClassVar[str] = ECOSYSTEM_PACKAGIST
    zero_minor_is_major: ClassVar[bool] = True

    normalized: str = ""
    tokens: tuple[Token, ...] = ()

    def _key(self) -> tuple[Token, ...]:
        return self.tokens

    def _numbers(self) -> list[int]:
        return [int(n) for n in self.normalized.split("-", 1)[0].split(".")]

    def _release(self) -> "ComposerVersion":
        return _from_numbers(self._numbers())

    def _successor(self) -> "ComposerVersion":
        numbers = self._numbers()
        numbers[-1] += 1
        return _from_numbers(numbers)


def _from_numbers(numbers: list[int]) -> ComposerVersion:
    normalized = ".".join(str(n) for n in numbers)
    major, minor, patch = (*numbers, 0, 0)[:3]
    return ComposerVersion(
        text=normalized,
        major=major,
        minor=minor,
        patch=patch,
        is_prerelease=False,
        normalized=normalized,
        tokens=(*((_NUMBER, n) for n in numbers), _END),
    )


def _normalize_branch(name: str) -> str:
    m = _BRANCH.match(name.strip())
    if m is None:
        return "dev-" + name
    parts = [g.replace("*", "x").replace("X", "x") if g else ".x" for g in m.groups()]
    return "".join(parts).replace("x", "9999999") + "-dev"


def _with_modifier(version: str, stability: str | None, number: str | None, dev: str | None) -> str:
    if stability:
        if stability == "stable":
            return version
        version += "-" + _EXPANDED.get(stability.lower(), stability.lower())
        version += (number or "").lstrip(".-")
    return version + "-dev" if dev else version


def _normalize(text: str) -> tuple[str, bool] | None:
    """composer/semver's ``VersionParser::normalize``: (normalised, is_branch), or None."""
    version = text.strip()
    if m := _ALIAS.match(version):
        version = m.group(1)
    if m := _STABILITY_FLAG.search(version):
        version = version[: m.start()]
    if version in ("master", "trunk", "default"):
        version = "dev-" + version
    if version[:4].lower() == "dev-":
        return "dev-" + version[4:], True
    if m := _BUILD.match(version):
        version = version[: len(m.group(1))]

    if m := _CLASSICAL.match(version):
        groups = m.groups()
        version = groups[0] + "".join(g or ".0" for g in groups[1:4])
        modifier = groups[4:]
    elif m := _DATE.match(version):
        version = re.sub(r"\D", ".", m.group(1))
        modifier = m.groups()[1:]
    else:
        modifier = None
    if modifier is not None:
        return _with_modifier(version, *modifier), False

    if m := _DEV_SUFFIX.match(version):
        branch = _normalize_branch(m.group(1))
        if not branch.startswith("dev-"):
            return branch, True
    return None


def normalize(text: str) -> str | None:
    """Normalise like composer/semver (branches as ``dev-*``/``…9999999-dev``); None if invalid."""
    if len(text) > MAX_LENGTH:
        return None
    result = _normalize(text)
    return None if result is None else result[0]


def from_normalized(text: str, normalized: str) -> ComposerVersion | None:
    """Build a version from a normalised, non-branch string such as ``1.0.0.0-beta2-dev``."""
    m = _NORMALIZED.fullmatch(normalized)
    if m is None:
        return None
    numbers, stability, stability_numbers, dev = m.groups()
    release = [int(n) for n in numbers.split(".")]
    tokens = [(_NUMBER, n) for n in release]
    if stability:
        tokens.append((_SPECIAL[stability], 0))
        tokens.extend((_NUMBER, int(n)) for n in re.split(r"[.-]", stability_numbers) if n)
    if dev:
        tokens.append((_DEV, 0))
    tokens.append(_END)
    major, minor, patch = (*release, 0, 0)[:3]
    return ComposerVersion(
        text=text,
        major=major,
        minor=minor,
        patch=patch,
        is_prerelease=bool(dev) or stability in ("alpha", "beta", "RC"),
        normalized=normalized,
        tokens=tuple(tokens),
    )


def parse(text: str) -> ComposerVersion | None:
    """Parse a Composer version; branches (``dev-*``, ``1.0.x-dev``) and invalid input give None."""
    if len(text) > MAX_LENGTH:
        return None
    result = _normalize(text)
    if result is None or result[1]:
        return None
    return from_normalized(text, result[0])


# --- Constraints: a port of composer/semver's ``VersionParser::parseConstraints``. ---
#
# Two deliberate departures, both so a constraint names versions we can order:
# - ``x as y`` means ``y`` (upstream keeps ``x``), so ``dev-main as 1.0.x-dev`` is usable;
# - an exact numeric branch (``1.0.x-dev``) means its whole line, ``>=1.0.0.0-dev <1.1.0.0-dev``,
#   rather than the single pseudo-version ``1.0.9999999.9999999-dev``.
# A constraint on a named branch (``dev-main``) gives no range at all.

MAX_RANGE_LENGTH = 2048

_VR = (
    r"v?(\d++)(?:\.(\d++))?(?:\.(\d++))?(?:\.(\d++))?"
    rf"(?:{_MODIFIER}|\.([xX*][.-]?dev))(?:\+[^\s]+)?"
)
_FLAG = re.compile(rf"^([^,\s]*?)@({_STABILITIES})$", re.IGNORECASE)
_FLAG_STABILITY = {"rc": "RC", "beta": "beta", "alpha": "alpha", "dev": "dev"}
_REF = re.compile(r"^(dev-[^,\s@]+?|[^,\s@]+?\.x-dev)#.+$", re.IGNORECASE)
_MATCH_ALL = re.compile(r"^(v)?[xX*](\.[xX*])*$", re.IGNORECASE)
_TILDE = re.compile(rf"^~>?{_VR}$", re.IGNORECASE)
_CARET = re.compile(rf"^\^{_VR}$", re.IGNORECASE)
_XRANGE = re.compile(r"^v?(\d++)(?:\.(\d++))?(?:\.(\d++))?(?:\.[xX*])++$")
_HYPHEN = re.compile(rf"^({_VR}) +- +({_VR})$", re.IGNORECASE)
_BASIC = re.compile(r"(<>|!=|>=?|<=?|==?)?\s*(.*)", re.DOTALL)
_HAS_MODIFIER = re.compile(rf"-{_MODIFIER}$", re.IGNORECASE)
_OR = re.compile(r"\s*\|\|?\s*")
_AND = re.compile(r"(?<!^)(?<!as)(?<![=>< ,]) *(?<!-)[, ](?!-) *(?!,|as|$)")


class _InvalidConstraintError(Exception):
    pass


def _version(normalized: str) -> ComposerVersion:
    v = from_normalized(normalized, normalized)
    if v is None:
        raise _InvalidConstraintError
    return v


ZEROS = (_from_numbers([0, 0, 0, 0]), _version("0.0.0.0-dev"))


def _normalized(text: str) -> str:
    """``normalize`` for an operand: numeric branches allowed, named branches refused."""
    result = _normalize(text)
    if result is None or result[0].startswith("dev-"):
        raise _InvalidConstraintError
    return result[0]


def _manipulate(parts: list[str | None], position: int, increment: int = 0) -> str:
    """composer/semver's ``manipulateVersionString``: zero below ``position``, bump at it."""
    numbers = [int(p or 0) for p in parts[:4]]
    numbers += [0] * (4 - len(numbers))
    for i in range(4):
        if i + 1 > position:
            numbers[i] = 0
        elif i + 1 == position:
            numbers[i] += increment
    return ".".join(str(n) for n in numbers)


def _between(low: ComposerVersion | None, high: ComposerVersion) -> tuple[Interval, ...]:
    interval = Interval(None if low is None else Bound(low, True), Bound(high, False))
    return () if interval.intersect(Interval()) is None else (interval,)


def _op(op: str, v: ComposerVersion) -> tuple[Interval, ...]:
    if op in ("=", "=="):
        return (Interval(Bound(v, True), Bound(v, True)),)
    if op in ("!=", "<>"):
        return (Interval(upper=Bound(v, False)), Interval(lower=Bound(v, False)))
    if op in (">", ">="):
        return (Interval(lower=Bound(v, op == ">=")),)
    return (Interval(upper=Bound(v, op == "<=")),)


def _numbers_of(m: re.Match[str], first: int) -> list[str | None]:
    return [m.group(first + i) for i in range(4)]


def _tilde(constraint: str, m: re.Match[str]) -> tuple[Interval, ...]:
    if constraint.startswith("~>"):
        raise _InvalidConstraintError
    position = next((i for i in (4, 3, 2) if m.group(i)), 1)
    if m.group(8):  # 2.x-dev, 3.0.x-dev
        position += 1
    suffix = "" if m.group(5) or m.group(7) or m.group(8) else "-dev"
    low = _version(_normalized(constraint[1:] + suffix))
    high = _manipulate(_numbers_of(m, 1), max(1, position - 1), 1)
    return _between(low, _version(high + "-dev"))


def _caret(constraint: str, m: re.Match[str]) -> tuple[Interval, ...]:
    # The left-most non-zero part may not change.
    if m.group(1) != "0" or not m.group(2):
        position = 1
    elif m.group(2) != "0" or not m.group(3):
        position = 2
    else:
        position = 3
    suffix = "" if m.group(5) or m.group(7) or m.group(8) else "-dev"
    low = _version(_normalized(constraint[1:] + suffix))
    high = _manipulate(_numbers_of(m, 1), position, 1)
    return _between(low, _version(high + "-dev"))


def _wildcard(parts: list[str | None], position: int) -> tuple[Interval, ...]:
    low = _manipulate(parts, position) + "-dev"
    high = _version(_manipulate(parts, position, 1) + "-dev")
    return _between(None if low == "0.0.0.0-dev" else _version(low), high)


def _xrange(_constraint: str, m: re.Match[str]) -> tuple[Interval, ...]:
    parts: list[str | None] = [m.group(1), m.group(2), m.group(3), None]
    position = next((i for i in (3, 2) if parts[i - 1]), 1)
    return _wildcard(parts, position)


def _hyphen(_constraint: str, m: re.Match[str]) -> tuple[Interval, ...]:
    def present(g: int) -> bool:
        return m.group(g) is not None and m.group(g) != ""

    low_suffix = "" if m.group(6) or m.group(8) or m.group(9) else "-dev"
    low = _version(_normalized(m.group(1)) + low_suffix)
    high_text = _normalized(m.group(10))
    if (present(12) and present(13)) or m.group(15) or m.group(17) or m.group(18):
        upper = Bound(_version(high_text), True)
    else:
        high = _manipulate(_numbers_of(m, 11), 2 if present(12) else 1, 1)
        upper = Bound(_version(high + "-dev"), False)
    interval = Interval(Bound(low, True), upper)
    return () if interval.intersect(Interval()) is None else (interval,)


def _basic(constraint: str, modifier: str | None) -> tuple[Interval, ...]:
    m = _BASIC.fullmatch(constraint)
    if m is None:
        raise _InvalidConstraintError
    op, operand = m.group(1) or "=", m.group(2)
    result = _normalize(operand)
    if result is None or result[0].startswith("dev-"):
        raise _InvalidConstraintError  # invalid, or a named branch such as foobar-dev
    normalized, is_branch = result
    if is_branch and op in ("=", "=="):
        parts: list[str | None] = list(normalized.removesuffix("-dev").split("."))
        return _wildcard(parts, parts.index("9999999") if "9999999" in parts else len(parts))
    if op not in ("=", "==") and modifier and not _version(normalized).is_prerelease:
        normalized += "-" + modifier
    elif op in ("<", ">=") and not _HAS_MODIFIER.search(operand):
        normalized += "-dev"
    return _op(op, _version(normalized))


def _strip_decorations(constraint: str) -> tuple[str, str | None]:
    """Resolve an alias, drop an ``@stability`` flag (returned) and a ``#ref``."""
    if m := _ALIAS.match(constraint):
        constraint = m.group(2)
    modifier = None
    if m := _FLAG.match(constraint):
        constraint = m.group(1) or "*"
        if m.group(2).lower() != "stable":
            modifier = _FLAG_STABILITY[m.group(2).lower()]
    if m := _REF.match(constraint):
        constraint = m.group(1)
    return constraint, modifier


_FORMS = ((_TILDE, _tilde), (_CARET, _caret), (_XRANGE, _xrange), (_HYPHEN, _hyphen))


def _constraint(text: str) -> tuple[Interval, ...]:
    constraint, modifier = _strip_decorations(text)
    if m := _MATCH_ALL.match(constraint):
        return _op(">=", ZEROS[1]) if m.group(1) or m.group(2) else (Interval(),)
    for pattern, form in _FORMS:
        if m := pattern.match(constraint):
            return form(constraint, m)
    return _basic(constraint, modifier)


def parse_range(text: str) -> IntervalRange | None:
    """Parse a Composer constraint (``^ ~ * , | || -`` and ``@stability``); None if invalid.

    Matching follows composer/semver's ``Constraint``: ``^7.4`` is ``>=7.4.0.0-dev
    <8.0.0.0-dev``, so ``8.0.0-alpha1`` is out. Which stabilities a project accepts
    (``minimum-stability``) is not the range's concern.
    """
    if len(text) > MAX_RANGE_LENGTH:
        return None
    union: list[Interval] = []
    try:
        for alternative in _OR.split(text.strip()):
            intervals: tuple[Interval, ...] = (Interval(),)
            for constraint in _AND.split(alternative):
                intervals = intersect_unions(intervals, _constraint(constraint))
            union.extend(intervals)
    except _InvalidConstraintError:
        return None
    return IntervalRange(ECOSYSTEM_PACKAGIST, text, intervals=tuple(union), zeros=ZEROS)
