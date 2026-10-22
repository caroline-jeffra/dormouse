"""npm SemVer 2.0 versions, ordered as node-semver orders them."""

import re
from dataclasses import dataclass
from typing import ClassVar

from dormouse.contract.snapshot import ECOSYSTEM_NPM
from dormouse.versions.base import Version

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


def make(text: str, major: int, minor: int, patch: int, pre: tuple[PreId, ...] = ()) -> NpmVersion:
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
    return make(text, nums[0], nums[1], nums[2], pre)
