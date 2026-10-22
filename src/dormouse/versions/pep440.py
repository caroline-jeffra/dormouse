"""PEP 440 versions, thin wrappers over ``packaging``."""

from dataclasses import dataclass, field
from typing import ClassVar

from packaging.version import Version as PackagingVersion

from dormouse.contract.snapshot import ECOSYSTEM_PYPI
from dormouse.versions.base import Version


@dataclass(frozen=True, eq=False)
class Pep440Version(Version):
    ecosystem: ClassVar[str] = ECOSYSTEM_PYPI
    zero_minor_is_major: ClassVar[bool] = False

    parsed: PackagingVersion = field(default=PackagingVersion("0"), repr=False)

    def _key(self) -> PackagingVersion:
        return self.parsed


def wrap(text: str, parsed: PackagingVersion) -> Pep440Version:
    release = (*parsed.release, 0, 0)
    return Pep440Version(
        text=text,
        major=release[0],
        minor=release[1],
        patch=release[2],
        is_prerelease=parsed.is_prerelease,
        parsed=parsed,
    )


def parse(text: str) -> Pep440Version | None:
    """Parse a PEP 440 version; legacy or invalid strings give ``None``."""
    try:
        return wrap(text, PackagingVersion(text))
    except ValueError:  # InvalidVersion, or an integer too long to convert
        return None
