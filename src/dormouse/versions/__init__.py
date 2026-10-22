"""Version parsing, ordering and bump levels for npm, Packagist and PyPI.

Pure and offline. Every ``parse_*`` function returns ``None`` on input it does not
understand and never raises.
"""

from typing import Literal

from dormouse.contract.snapshot import ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI
from dormouse.versions import composer, pep440, semver
from dormouse.versions.base import Version
from dormouse.versions.ranges import Range

__all__ = [
    "BumpLevel",
    "Range",
    "Version",
    "bump_level",
    "is_stable",
    "parse_range",
    "parse_version",
]

type BumpLevel = Literal["major", "minor", "patch"]


def parse_version(ecosystem: str, text: str) -> Version | None:
    """Parse ``text`` as an ``ecosystem`` version; ``None`` if invalid or ecosystem unknown."""
    if ecosystem == ECOSYSTEM_NPM:
        return semver.parse(text)
    if ecosystem == ECOSYSTEM_PACKAGIST:
        return composer.parse(text)
    if ecosystem == ECOSYSTEM_PYPI:
        return pep440.parse(text)
    return None


def parse_range(ecosystem: str, text: str) -> Range | None:
    """Parse a declared constraint of ``ecosystem``; ``None`` if not a range we understand."""
    if ecosystem == ECOSYSTEM_NPM:
        return semver.parse_range(text)
    if ecosystem == ECOSYSTEM_PACKAGIST:
        return composer.parse_range(text)
    if ecosystem == ECOSYSTEM_PYPI:
        return pep440.parse_range(text)
    return None


def is_stable(v: Version) -> bool:
    """Not a prerelease (Composer: stability ``stable``; PyPI: neither pre nor dev release)."""
    return not v.is_prerelease


def bump_level(a: Version, b: Version) -> BumpLevel | None:
    """How big a move from ``a`` up to ``b`` is; ``None`` when ``b <= a`` or they don't compare.

    For npm and Composer a 0.x minor change counts as ``"major"``, matching caret semantics
    (``^0.2`` excludes ``0.3``). A move within one major.minor.patch (``1.0.0-beta`` to
    ``1.0.0``, a post release, a fourth Composer part) is ``"patch"``.
    """
    if type(a) is not type(b) or b <= a:
        return None
    if a.major != b.major:
        return "major"
    if a.minor != b.minor:
        return "major" if a.major == 0 and a.zero_minor_is_major else "minor"
    return "patch"
