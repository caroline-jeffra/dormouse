import pytest

from dormouse.contract.snapshot import ECOSYSTEM_PACKAGIST
from dormouse.versions import Range, Version, parse_range, parse_version
from dormouse.versions.composer import ComposerVersion
from dormouse.versions.ranges import IntervalRange


def _range(text: str) -> Range:
    r = parse_range(ECOSYSTEM_PACKAGIST, text)
    assert r is not None, text
    return r


def _v(text: str) -> Version:
    v = parse_version(ECOSYSTEM_PACKAGIST, text)
    assert v is not None, text
    return v


def _text(v: Version) -> str:
    assert isinstance(v, ComposerVersion)
    return v.normalized


def _render(r: Range) -> str:
    """Each interval as composer/semver would print its constraints, joined by ``||``."""
    assert isinstance(r, IntervalRange)
    sets = []
    for i in r.intervals:
        lo, hi = i.lower, i.upper
        if lo is not None and hi is not None and lo.version == hi.version:
            sets.append("== " + _text(lo.version))
            continue
        parts = []
        if lo is not None:
            parts.append((">= " if lo.inclusive else "> ") + _text(lo.version))
        if hi is not None:
            parts.append(("<= " if hi.inclusive else "< ") + _text(hi.version))
        sets.append(" ".join(parts) or "*")
    return " || ".join(sets) if sets else "(empty)"


# Adapted from composer/semver tests/VersionParserTest.php (MIT): simpleConstraints,
# wildcardConstraints, tildeConstraints, caretConstraints, hyphenConstraints and
# constraintProvider. `!=`/`<>` render as the two intervals they denote.
PARSE = [
    ("*", "*"),
    ("v*", ">= 0.0.0.0-dev"),
    ("*.*", ">= 0.0.0.0-dev"),
    ("x.X.x.*", ">= 0.0.0.0-dev"),
    ("<>1.0.0", "< 1.0.0.0 || > 1.0.0.0"),
    ("!=1.0.0", "< 1.0.0.0 || > 1.0.0.0"),
    (">1.0.0", "> 1.0.0.0"),
    ("<1.2.3.4", "< 1.2.3.4-dev"),
    ("<=1.2.3", "<= 1.2.3.0"),
    (">=1.2.3", ">= 1.2.3.0-dev"),
    ("=1.2.3", "== 1.2.3.0"),
    ("==1.2.3", "== 1.2.3.0"),
    ("1.2.3", "== 1.2.3.0"),
    ("=1.0", "== 1.0.0.0"),
    ("1.2.3b5", "== 1.2.3.0-beta5"),
    ("1.2.3a1", "== 1.2.3.0-alpha1"),
    ("1.2.3p1234", "== 1.2.3.0-patch1234"),
    ("1.2.3pl1234", "== 1.2.3.0-patch1234"),
    (">= 1.2.3", ">= 1.2.3.0-dev"),
    ("< 1.2.3", "< 1.2.3.0-dev"),
    ("> 1.2.3", "> 1.2.3.0"),
    ("<1.2.3.4-stable", "< 1.2.3.4"),
    (">=1.2.3.4-stable", ">= 1.2.3.4"),
    ("<1.2.3-beta1", "< 1.2.3.0-beta1"),
    (">=1.2.3-alpha1", ">= 1.2.3.0-alpha1"),
    (">=1.2.3-rc1", ">= 1.2.3.0-RC1"),
    ("v2.*", ">= 2.0.0.0-dev < 3.0.0.0-dev"),
    ("2.*.*", ">= 2.0.0.0-dev < 3.0.0.0-dev"),
    ("20.*", ">= 20.0.0.0-dev < 21.0.0.0-dev"),
    ("2.0.*", ">= 2.0.0.0-dev < 2.1.0.0-dev"),
    ("2.x", ">= 2.0.0.0-dev < 3.0.0.0-dev"),
    ("2.2.x", ">= 2.2.0.0-dev < 2.3.0.0-dev"),
    ("2.10.X", ">= 2.10.0.0-dev < 2.11.0.0-dev"),
    ("2.1.3.*", ">= 2.1.3.0-dev < 2.1.4.0-dev"),
    ("0.*", "< 1.0.0.0-dev"),
    ("0.x.x", "< 1.0.0.0-dev"),
    ("~v1", ">= 1.0.0.0-dev < 2.0.0.0-dev"),
    ("~1.0", ">= 1.0.0.0-dev < 2.0.0.0-dev"),
    ("~1.0.0", ">= 1.0.0.0-dev < 1.1.0.0-dev"),
    ("~1.2.3", ">= 1.2.3.0-dev < 1.3.0.0-dev"),
    ("~1.2.3.4", ">= 1.2.3.4-dev < 1.2.4.0-dev"),
    ("~1.2-beta", ">= 1.2.0.0-beta < 2.0.0.0-dev"),
    ("~1.2-b2", ">= 1.2.0.0-beta2 < 2.0.0.0-dev"),
    ("~1.2-BETA2", ">= 1.2.0.0-beta2 < 2.0.0.0-dev"),
    ("~1.2.2-dev", ">= 1.2.2.0-dev < 1.3.0.0-dev"),
    ("~1.2.2-stable", ">= 1.2.2.0 < 1.3.0.0-dev"),
    ("~201903.0", ">= 201903.0-dev < 201904.0.0.0-dev"),
    ("~2.x-dev", ">= 2.9999999.9999999.9999999-dev < 3.0.0.0-dev"),
    ("~2.0.x-dev", ">= 2.0.9999999.9999999-dev < 2.1.0.0-dev"),
    ("^v1", ">= 1.0.0.0-dev < 2.0.0.0-dev"),
    ("^0", ">= 0.0.0.0-dev < 1.0.0.0-dev"),
    ("^0.0", ">= 0.0.0.0-dev < 0.1.0.0-dev"),
    ("^1.2", ">= 1.2.0.0-dev < 2.0.0.0-dev"),
    ("^1.2.3-beta.2", ">= 1.2.3.0-beta2 < 2.0.0.0-dev"),
    ("^1.2.3.4", ">= 1.2.3.4-dev < 2.0.0.0-dev"),
    ("^1.2.3", ">= 1.2.3.0-dev < 2.0.0.0-dev"),
    ("^0.2.3", ">= 0.2.3.0-dev < 0.3.0.0-dev"),
    ("^0.2", ">= 0.2.0.0-dev < 0.3.0.0-dev"),
    ("^0.0.3", ">= 0.0.3.0-dev < 0.0.4.0-dev"),
    ("^0.0.3-alpha", ">= 0.0.3.0-alpha < 0.0.4.0-dev"),
    ("^0.0.3-stable", ">= 0.0.3.0 < 0.0.4.0-dev"),
    ("^201903.0", ">= 201903.0-dev < 201904.0.0.0-dev"),
    ("^2.0.x-dev", ">= 2.0.9999999.9999999-dev < 3.0.0.0-dev"),
    ("v1 - v2", ">= 1.0.0.0-dev < 3.0.0.0-dev"),
    ("1.2.3 - 2.3.4.5", ">= 1.2.3.0-dev <= 2.3.4.5"),
    ("1.2-beta - 2.3", ">= 1.2.0.0-beta < 2.4.0.0-dev"),
    ("1.2-beta - 2.3-dev", ">= 1.2.0.0-beta <= 2.3.0.0-dev"),
    ("1.2-RC - 2.3.1", ">= 1.2.0.0-RC <= 2.3.1.0"),
    ("1.2.3-alpha - 2.3-RC", ">= 1.2.3.0-alpha <= 2.3.0.0-RC"),
    ("1 - 2.0", ">= 1.0.0.0-dev < 2.1.0.0-dev"),
    ("1.2 - 2.1.0", ">= 1.2.0.0-dev <= 2.1.0.0"),
    ("2.0.x-dev - 3.0.x-dev", ">= 2.0.9999999.9999999-dev <= 3.0.9999999.9999999-dev"),
    ("3-dev", "== 3.0.0.0-dev"),
    ("2.1.0 - 2.3-dev", ">= 2.1.0.0-dev <= 2.3.0.0-dev"),
    ("1.0 - 2.0.x-dev", ">= 1.0.0.0-dev <= 2.0.9999999.9999999-dev"),
    ("^1.", ">= 1.0.0.0-dev < 2.0.0.0-dev"),
    ("~1.", ">= 1.0.0.0-dev < 2.0.0.0-dev"),
    ("1.2.", "== 1.2.0.0"),
    ("1.2..dev", "== 1.2.0.0-dev"),
    ("1.2_-dev", "== 1.2.0.0-dev"),
    (
        "~2.5.9|~2.6,>=2.6.2",
        ">= 2.5.9.0-dev < 2.6.0.0-dev || >= 2.6.2.0-dev < 3.0.0.0-dev",
    ),
    (">2.0,<2.0.5 | >2.0.6", "> 2.0.0.0 < 2.0.5.0-dev || > 2.0.6.0"),
    (">2.0,<2.0.5 || >2.0.6", "> 2.0.0.0 < 2.0.5.0-dev || > 2.0.6.0"),
    ("> 2.0 , <2.0.5 | >  2.0.6", "> 2.0.0.0 < 2.0.5.0-dev || > 2.0.6.0"),
    (">=1.1.0-alpha4,<1.2.x-dev", ">= 1.1.0.0-alpha4 < 1.2.9999999.9999999-dev"),
    (">=1.1.0-alpha4,<1.2-beta2", ">= 1.1.0.0-alpha4 < 1.2.0.0-beta2"),
    (">2.0@stable,<=3.0@dev", "> 2.0.0.0 <= 3.0.0.0-dev"),
    (">2.0@stable,@dev", "> 2.0.0.0"),
    (">2.0@stable || 0@dev", "> 2.0.0.0 || == 0.0.0.0"),
    # Not upstream: `@stability` flags are stripped; `^1.0@beta` is just `^1.0`.
    ("^1.0@beta", ">= 1.0.0.0-dev < 2.0.0.0-dev"),
    (">=1.0@beta", ">= 1.0.0.0-beta"),
    # Deviation: an alias resolves to its right-hand side, and an exact numeric branch
    # (`1.0.x-dev`) means its whole line rather than one `9999999` pseudo-version.
    ("dev-feature as 1.0.x-dev", ">= 1.0.0.0-dev < 1.1.0.0-dev"),
    ("dev-x as 1.0.x-dev", ">= 1.0.0.0-dev < 1.1.0.0-dev"),
    ("3.x-dev", ">= 3.0.0.0-dev < 4.0.0.0-dev"),
    ("1.2.x-dev#abc123", ">= 1.2.0.0-dev < 1.3.0.0-dev"),
    ("foobar-dev as 2.1.0 || 3.5", "== 2.1.0.0 || == 3.5.0.0"),
]


@pytest.mark.parametrize(("text", "expected"), PARSE)
def test_parse_constraint(text: str, expected: str) -> None:
    assert _render(_range(text)) == expected


@pytest.mark.parametrize(
    "text",
    [
        ">2.0,<=3.0",
        ">2.0 <=3.0",
        ">2.0  <=3.0",
        ">2.0, <=3.0",
        ">2.0 ,<=3.0",
        ">2.0 , <=3.0",
        ">2.0   , <=3.0",
        "> 2.0   <=  3.0",
        "> 2.0  ,  <=  3.0",
        "  > 2.0  ,  <=  3.0 ",
    ],
)
def test_and_separators(text: str) -> None:
    assert _render(_range(text)) == "> 2.0.0.0 <= 3.0.0.0"


# Adapted from composer/semver tests/VersionParserTest.php failingConstraints (MIT), plus
# branch constraints, which name no version we can order.
INVALID = [
    "",
    "1.0.0-meh",
    ">2.0,,<=3.0",
    ">2.0 ,, <=3.0",
    ">2.0 ||| <=3.0",
    ",^1@dev || ^4@dev",
    ",^1@dev",
    "|| ^1@dev",
    "^1@dev ||",
    "^1@dev ,",
    "^2.0.*",
    "^2.0.x",
    "^2.0.x-beta",
    "^2.*",
    "^2.x",
    "^2.1.2.x-beta",
    "~2.0.*",
    "~2.x",
    "~2.1.2.x",
    "1.x - 2.*",
    "2.x.x.x-dev - 3.x.x.x-dev",
    "^1.*-beta-dev",
    "^1. *-dev",
    "~1.*-beta-dev",
    "1.0.0-dev<1.0.5-dev",
    "*-dev",
    "^",
    "^8 || ^",
    "~",
    "~1 ~",
    "~>1.2",
    "dev-main",
    "dev-master",
    ">=dev-master",
    "dev-feature/foo",
    "dev-master as 1.0.0 || dev-main",
    "foobar-dev",
    "master",
    "1.0 || dev-main",
]


@pytest.mark.parametrize("text", INVALID)
def test_invalid_constraints_are_none(text: str) -> None:
    assert parse_range(ECOSYSTEM_PACKAGIST, text) is None


# Adapted from composer/semver tests/SemverTest.php satisfiesProviderPositive (MIT).
SATISFIES = [
    ("1.2.3", "1.0.0 - 2.0.0"),
    ("1.2.3", "^1.2.3+build"),
    ("1.3.0", "^1.2.3+build"),
    ("2.4.3-alpha", "1.2.3+asdf - 2.4.3+asdf"),
    ("1.3.0-beta", ">1.2"),
    ("1.2.3-beta", "<=1.2.3"),
    ("1.2.3-beta", "^1.2.3"),
    ("1.2.3", "1.2.3+asdf - 2.4.3+asdf"),
    ("1.0.0", "1.0.0"),
    ("1.2.3", "*"),
    ("v1.2.3", "*"),
    ("1.0.0", ">=1.0.0"),
    ("1.0.1", ">=1.0.0"),
    ("1.0.1", ">1.0.0"),
    ("2.0.0", "<=2.0.0"),
    ("1.9999.9999", "<=2.0.0"),
    ("0.2.9", "<2.0.0"),
    ("1.0.0", ">= 1.0.0"),
    ("1.0.1", "> 1.0.0"),
    ("1.9999.9999", "<    2.0.0"),
    ("0.2.9", "<\t2.0.0"),
    ("v0.1.97", ">=0.1.97"),
    ("1.2.4", "0.1.20 || 1.2.4"),
    ("0.0.0", ">=0.2.3 || <0.0.1"),
    ("0.2.4", ">=0.2.3 || <0.0.1"),
    ("2.1.3", "2.x.x"),
    ("1.2.3", "1.2.x"),
    ("2.1.3", "1.2.x || 2.x"),
    ("1.2.3", "x"),
    ("2.1.3", "2.*.*"),
    ("1.2.3", "1.2.* || 2.*"),
    ("2.9.0", "~2.4"),
    ("2.4.5", "~2.4"),
    ("1.2.3", "~1"),
    ("1.4.7", "~1.0"),
    ("1.0.0", ">=1"),
    ("1.2.8", ">1.2"),
    ("1.1.1", "<1.2"),
    ("1.2.3", "~1.2.1 >=1.2.3"),
    ("1.2.3", "~1.2.1 =1.2.3"),
    ("1.2.3", "~1.2.1 1.2.3"),
    ("1.2.3", ">=1.2.1 1.2.3"),
    ("1.2.3", "1.2.3 >=1.2.1"),
    ("1.2.8", ">=1.2"),
    ("1.8.1", "^1.2.3"),
    ("0.1.2", "^0.1.2"),
    ("0.1.2", "^0.1"),
    ("1.4.2", "^1.2"),
    ("1.4.2", "^1.2 ^1"),
    ("0.0.1-beta", "^0.0.1-alpha"),
]


@pytest.mark.parametrize(("version", "text"), SATISFIES)
def test_satisfies(version: str, text: str) -> None:
    assert _range(text).contains(_v(version))


# Adapted from composer/semver tests/SemverTest.php satisfiesProviderNegative (MIT).
NOT_SATISFIES = [
    ("2.2.3", "1.0.0 - 2.0.0"),
    ("2.0.0", "^1.2.3+build"),
    ("1.2.0", "^1.2.3+build"),
    ("1.0.0beta", "1"),
    ("1.0.0beta", "<1"),
    ("1.0.0beta", "< 1"),
    ("1.0.1", "1.0.0"),
    ("0.0.0", ">=1.0.0"),
    ("0.1.0", ">=1.0.0"),
    ("0.0.1", ">1.0.0"),
    ("3.0.0", "<=2.0.0"),
    ("2.9999.9999", "<=2.0.0"),
    ("2.2.9", "<2.0.0"),
    ("v0.1.93", ">=0.1.97"),
    ("1.2.3", "0.1.20 || 1.2.4"),
    ("0.0.3", ">=0.2.3 || <0.0.1"),
    ("0.2.2", ">=0.2.3 || <0.0.1"),
    ("1.1.3", "2.x.x"),
    ("3.1.3", "2.x.x"),
    ("1.3.3", "1.2.x"),
    ("3.1.3", "1.2.x || 2.x"),
    ("1.1.3", "2.*.*"),
    ("1.3.3", "1.2.*"),
    ("1.1.2", "2"),
    ("2.4.1", "2.3"),
    ("3.0.0", "~2.4"),
    ("2.3.9", "~2.4"),
    ("0.2.3", "~1"),
    ("1.0.0", "<1"),
    ("1.1.1", ">=1.2"),
    ("2.0.0beta", "1"),
    ("0.5.4-alpha", "~v0.5.4-beta"),
    ("1.2.3-beta", "<1.2.3"),
    ("2.0.0-alpha", "^1.2.3"),
    ("1.2.2", "^1.2.3"),
    ("1.1.9", "^1.2"),
]


@pytest.mark.parametrize(("version", "text"), NOT_SATISFIES)
def test_does_not_satisfy(version: str, text: str) -> None:
    assert not _range(text).contains(_v(version))


# Adapted from composer/semver tests/SemverTest.php satisfiedByProvider (MIT).
@pytest.mark.parametrize(
    ("text", "versions", "expected"),
    [
        (
            "~1.0",
            ["1.0", "1.2", "1.9999.9999", "2.0", "2.1", "0.9999.9999"],
            ["1.0", "1.2", "1.9999.9999"],
        ),
        (
            ">1.0 <3.0 || >=4.0",
            ["1.0", "1.1", "2.9999.9999", "3.0", "3.1", "3.9999.9999", "4.0", "4.1"],
            ["1.1", "2.9999.9999", "4.0", "4.1"],
        ),
        ("^0.2.0", ["0.1.1", "0.1.9999", "0.2.0", "0.2.1", "0.3.0"], ["0.2.0", "0.2.1"]),
    ],
)
def test_satisfied_by(text: str, versions: list[str], expected: list[str]) -> None:
    r = _range(text)
    assert [v for v in versions if r.contains(_v(v))] == expected


def test_complex_conjunctive() -> None:
    # VersionParserTest::testComplexConjunctive.
    assert not _range("~0.1 || ~1.0 !=1.0.1").contains(_v("1.0.1"))
    assert _range("~0.1 || ~1.0 !=1.0.1").contains(_v("1.0.2"))


@pytest.mark.parametrize(
    ("text", "version", "included"),
    [
        ("^7.4", "8.0.0-alpha1", False),
        ("^7.4", "8.0.0-dev", False),
        ("^7.4", "7.4.0-RC1", True),
        ("^7.4", "7.9.99", True),
        ("^1.0@beta", "1.1.0-beta1", True),
        ("~1.2.3.4", "1.2.3.9", True),
        ("~1.2.3.4", "1.2.4", False),
        ("^1.0 | ^2.0", "2.3.0", True),
        ("^1.0 || ^2.0", "3.0.0", False),
        ("dev-x as 1.0.x-dev", "1.0.5", True),
        ("dev-x as 1.0.x-dev", "1.1.0", False),
    ],
)
def test_plan_examples(text: str, version: str, included: bool) -> None:
    assert _range(text).contains(_v(version)) is included


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("^7.4 || ^8.0", "7.4"),
        ("^8.0 || ^7.4", "7.4"),
        ("*", "0.0.0"),
        (">=0", "0.0.0"),
        ("@dev", "0.0.0"),
        ("~1.2.3", "1.2.3"),
        (">1.2", "1.2.0.1"),
        ("!=1.0", "0.0.0"),
        (">=1.0 !=1.0.0", "1.0.0.1"),
        ("1.0.0-beta1", "1.0.0-beta1"),
        (">=2.0-beta <2.0-stable", "2.0-beta"),
        ("dev-x as 1.0.x-dev", "1.0.0"),
    ],
)
def test_minimum(text: str, expected: str) -> None:
    assert _range(text).minimum() == _v(expected)


@pytest.mark.parametrize("text", [">2.0 <1.0", "1.0 2.0", "<0.0.0.0-dev"])
def test_minimum_of_unsatisfiable_range_is_none(text: str) -> None:
    assert _range(text).minimum() is None


def test_range_rejects_versions_of_other_ecosystems() -> None:
    other = parse_version("npm", "1.0.0")
    assert other is not None
    assert not _range("*").contains(other)
