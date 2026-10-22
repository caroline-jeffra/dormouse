import itertools

import pytest

from dormouse.contract.snapshot import ECOSYSTEM_PACKAGIST
from dormouse.versions import Version, bump_level, is_stable, parse_version
from dormouse.versions.composer import normalize


def _v(text: str) -> Version:
    v = parse_version(ECOSYSTEM_PACKAGIST, text)
    assert v is not None, text
    return v


# Adapted from composer/semver tests/VersionParserTest.php successfulNormalizedVersions (MIT).
NORMALIZED = [
    ("1.0.0", "1.0.0.0"),
    ("1.2.3.4", "1.2.3.4"),
    ("1.0.0RC1dev", "1.0.0.0-RC1-dev"),
    ("1.0.0-rC15-dev", "1.0.0.0-RC15-dev"),
    ("1.0.0.RC.15-dev", "1.0.0.0-RC15-dev"),
    ("1.0.0-rc1", "1.0.0.0-RC1"),
    ("1.0.0.pl3-dev", "1.0.0.0-patch3-dev"),
    ("1.0-dev", "1.0.0.0-dev"),
    ("0", "0.0.0.0"),  # noqa: S104 - a version, not an address
    ("99999", "99999.0.0.0"),
    ("10.4.13-beta", "10.4.13.0-beta"),
    ("10.4.13beta2", "10.4.13.0-beta2"),
    ("10.4.13beta.2", "10.4.13.0-beta2"),
    ("v1.13.11-beta.0", "1.13.11.0-beta0"),
    ("1.13.11.0-beta0", "1.13.11.0-beta0"),
    ("10.4.13-b", "10.4.13.0-beta"),
    ("10.4.13-b5", "10.4.13.0-beta5"),
    ("v1.0.0", "1.0.0.0"),
    ("2010.01", "2010.01.0.0"),
    ("2010.01.02", "2010.01.02.0"),
    ("2010.1.555", "2010.1.555.0"),
    ("2010.10.200", "2010.10.200.0"),
    ("20230131.0.0", "20230131.0.0"),
    ("202301310000.0.0", "202301310000.0.0"),
    ("v20100102", "20100102"),
    ("20100102", "20100102"),
    ("20100102.0", "20100102.0"),
    ("20100102.1.0", "20100102.1.0"),
    ("100000", "100000"),
    ("2010-01-02-10-20-30.0.3", "2010.01.02.10.20.30.0.3"),
    ("2010-01-02", "2010.01.02"),
    ("2010-01-02.5", "2010.01.02.5"),
    ("20100102-203040", "20100102.203040"),
    ("20100102203040-10", "20100102203040.10"),
    ("20100102-203040-p1", "20100102.203040-patch1"),
    ("201903.0-p2", "201903.0-patch2"),
    ("1.0.0+foo@dev", "1.0.0.0"),
    ("1.0.0-beta.5+foo", "1.0.0.0-beta5"),
    ("1.0.0+foo", "1.0.0.0"),
    ("1.0.0-alpha.3.1+foo", "1.0.0.0-alpha3.1"),
    ("1.0.0-alpha2.1+foo", "1.0.0.0-alpha2.1"),
    ("1.0.0-alpha-2.1-3+foo", "1.0.0.0-alpha2.1-3"),
    ("1.0.0+foo as 2.0", "1.0.0.0"),
    ("00.01.03.04", "00.01.03.04"),
    ("0700", "0700.0.0.0"),
    (" 1.0.0", "1.0.0.0"),
    ("1.0.0 ", "1.0.0.0"),
    # Branches normalise upstream, but are not versions we can order.
    ("dev-master", "dev-master"),
    ("master", "dev-master"),
    ("DEV-FOOBAR", "dev-FOOBAR"),
    ("dev-feature/foo", "dev-feature/foo"),
    ("dev-master as 1.0.0", "dev-master"),
    ("1.x-dev", "1.9999999.9999999.9999999-dev"),
    ("20100102.x-dev", "20100102.9999999.9999999.9999999-dev"),
    ("041.x-dev", "041.9999999.9999999.9999999-dev"),
]


@pytest.mark.parametrize(("text", "expected"), NORMALIZED)
def test_normalize(text: str, expected: str) -> None:
    assert normalize(text) == expected


# Adapted from composer/semver tests/VersionParserTest.php failingNormalizedVersions (MIT).
FAILING = [
    "",
    "a",
    "1.0.0-meh",
    "1.0.0.0.0",
    "feature-foo",
    "1.0.0+foo bar",
    "1.0.1-SNAPSHOT",
    "1.0.0<1.0.5-dev",
    "1.0.0-dev<1.0.5-dev",
    "foo bar-dev",
    "1.0 .2",
    " as ",
    " as 1.2",
    "^",
    "~",
    "~1",
    "^1",
    "1.*",
    "20100102.0.3.4",
    "100000.0.0.0",
    "2023013.0.0",
    "202301311.0.0",
    "20230131000.0.0",
    "2023013100000.0.0",
]


@pytest.mark.parametrize("text", FAILING)
def test_invalid_versions_are_none(text: str) -> None:
    assert normalize(text) is None
    assert parse_version(ECOSYSTEM_PACKAGIST, text) is None


@pytest.mark.parametrize(
    "text",
    ["dev-master", "master", "dev-feature/foo", "1.x-dev", "1.0.x-dev", "dev-main as 1.0.x-dev"],
)
def test_branches_are_not_versions(text: str) -> None:
    assert parse_version(ECOSYSTEM_PACKAGIST, text) is None


# Ascending, per composer's stability order dev < alpha < beta < RC < stable < patch.
ASCENDING = [
    "1.0.0-dev",
    "1.0.0-alpha-dev",
    "1.0.0-alpha",
    "1.0.0-alpha1",
    "1.0.0-alpha2.1",
    "1.0.0-alpha10",
    "1.0.0-beta1-dev",
    "1.0.0-beta1",
    "1.0.0-beta.2",
    "1.0.0-RC1",
    "1.0.0",
    "1.0.0-p1",
    "1.0.0-pl2",
    "1.0.0.1",
    "1.0.1",
    "1.1",
    "2.0",
    "20100102",
]


def test_stability_ordering() -> None:
    versions = [_v(t) for t in ASCENDING]
    for lower, higher in itertools.pairwise(versions):
        assert lower < higher, (lower.text, higher.text)
    shuffled = versions[1::2] + versions[::2]
    assert sorted(shuffled) == versions


# Adapted from composer/semver tests/SemverTest.php sortProvider (MIT); branches excluded.
def test_sort_like_upstream() -> None:
    texts = ["1.0", "0.1", "0.1", "3.2.1", "2.4.0-alpha", "2.4.0"]
    ordered = [v.text for v in sorted(_v(t) for t in texts)]
    assert ordered == ["0.1", "0.1", "1.0", "2.4.0-alpha", "2.4.0", "3.2.1"]


@pytest.mark.parametrize(
    ("left", "right"),
    [("1.0", "1.0.0.0"), ("v1.0.0", "1.0"), ("1.0.0-b2", "1.0.0-beta.2"), ("00.01", "0.1")],
)
def test_equal_after_normalisation(left: str, right: str) -> None:
    assert _v(left) == _v(right)
    assert hash(_v(left)) == hash(_v(right))


@pytest.mark.parametrize(
    ("text", "stable"),
    [
        ("1.0.0", True),
        ("1.0.0-p1", True),
        ("1.0.0-stable", True),
        ("1.0.0-alpha1", False),
        ("1.0.0-beta", False),
        ("1.0.0-RC2", False),
        ("1.0.0-dev", False),
        ("1.0.0-patch1-dev", False),
    ],
)
def test_stability(text: str, stable: bool) -> None:
    v = _v(text)
    assert is_stable(v) is stable
    assert v.is_prerelease is not stable


def test_fields() -> None:
    v = _v("v7.4.12.3-RC1")
    assert (v.major, v.minor, v.patch) == (7, 4, 12)
    assert v.text == "v7.4.12.3-RC1"
    assert (_v("8").minor, _v("8").patch) == (0, 0)


@pytest.mark.parametrize(
    ("old", "new", "level"),
    [
        ("7.4.0", "8.0.0", "major"),
        ("7.4.0", "7.5.0", "minor"),
        ("7.4.0", "7.4.1", "patch"),
        ("7.4.0", "7.4.0.1", "patch"),
        ("0.3.0", "0.4.0", "major"),
        ("7.4.0", "7.4.0-RC1", None),
    ],
)
def test_bump_level(old: str, new: str, level: str | None) -> None:
    assert bump_level(_v(old), _v(new)) == level
