"""Composer versions: composer/semver's normalisation, ordered as PHP's ``version_compare``."""

import re
from dataclasses import dataclass
from typing import ClassVar

from dormouse.contract.snapshot import ECOSYSTEM_PACKAGIST
from dormouse.versions.base import Version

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
