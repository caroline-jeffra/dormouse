"""PEP 440 versions and specifiers, thin wrappers over ``packaging``."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import ClassVar

from packaging.specifiers import SpecifierSet
from packaging.version import Version as PackagingVersion

from dormouse.contract.snapshot import ECOSYSTEM_PYPI
from dormouse.versions.base import Version
from dormouse.versions.ranges import Range, expand

MAX_RANGE_LENGTH = 2048


@dataclass(frozen=True, eq=False)
class Pep440Version(Version):
    ecosystem: ClassVar[str] = ECOSYSTEM_PYPI
    zero_minor_is_major: ClassVar[bool] = False

    parsed: PackagingVersion = field(default=PackagingVersion("0"), repr=False)

    def _key(self) -> PackagingVersion:
        return self.parsed

    def _release(self) -> "Pep440Version":
        return _from_release(self.parsed.epoch, self.parsed.release)

    def _successor(self) -> "Pep440Version":
        release = (*self.parsed.release, 0, 0)[: max(3, len(self.parsed.release))]
        return _from_release(self.parsed.epoch, (*release[:-1], release[-1] + 1))


def _from_release(epoch: int, release: tuple[int, ...]) -> Pep440Version:
    text = (f"{epoch}!" if epoch else "") + ".".join(str(n) for n in release)
    return wrap(text, PackagingVersion(text))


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


ZEROS = (_from_release(0, (0, 0, 0)), wrap("0.dev0", PackagingVersion("0.dev0")))


@dataclass(frozen=True)
class SpecifierRange(Range):
    """A PEP 440 specifier set, matched exactly by ``packaging``.

    Prereleases match only when a specifier names one (``>=1.0rc1``), whatever the
    installed ``packaging`` defaults to.
    """

    specifiers: SpecifierSet = field(default_factory=SpecifierSet)

    def contains(self, v: Version) -> bool:
        if not isinstance(v, Pep440Version):
            return False
        prereleases = bool(self.specifiers.prereleases)
        return self.specifiers.contains(v.parsed, prereleases=prereleases)

    def _candidates(self) -> Iterator[Version]:
        yield from ZEROS
        for spec in self.specifiers:
            v = parse(spec.version.removesuffix(".*"))
            if v is not None:
                yield from expand(v)
                yield from expand(v._successor())


def parse_range(text: str) -> SpecifierRange | None:
    """Parse a PEP 440 specifier set (``~= == != <= >= < > ===``); the empty string is any."""
    if len(text) > MAX_RANGE_LENGTH:
        return None
    try:
        specifiers = SpecifierSet(text)
    except ValueError:  # InvalidSpecifier
        return None
    return SpecifierRange(ECOSYSTEM_PYPI, text, specifiers=specifiers)
