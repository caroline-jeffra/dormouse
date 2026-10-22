import pytest

from dormouse.contract.snapshot import ECOSYSTEM_NPM, ECOSYSTEM_PYPI
from dormouse.versions import Version, bump_level, is_stable, parse_version


def _npm(text: str) -> Version:
    v = parse_version(ECOSYSTEM_NPM, text)
    assert v is not None, text
    return v


def _pypi(text: str) -> Version:
    v = parse_version(ECOSYSTEM_PYPI, text)
    assert v is not None, text
    return v


# Adapted from node-semver test/fixtures/comparisons.js (ISC licence): left > right.
# Upstream's loose-mode rows are kept only where the looseness is a leading `v`, which we accept.
NPM_GREATER = [
    ("0.0.0", "0.0.0-foo"),
    ("0.0.1", "0.0.0"),
    ("1.0.0", "0.9.9"),
    ("0.10.0", "0.9.0"),
    ("0.99.0", "0.10.0"),
    ("2.0.0", "1.2.3"),
    ("v0.0.0", "0.0.0-foo"),
    ("v0.0.1", "0.0.0"),
    ("v1.0.0", "0.9.9"),
    ("v0.10.0", "0.9.0"),
    ("v0.99.0", "0.10.0"),
    ("v2.0.0", "1.2.3"),
    ("0.0.0", "v0.0.0-foo"),
    ("0.0.1", "v0.0.0"),
    ("1.0.0", "v0.9.9"),
    ("0.10.0", "v0.9.0"),
    ("0.99.0", "v0.10.0"),
    ("2.0.0", "v1.2.3"),
    ("1.2.3", "1.2.3-asdf"),
    ("1.2.3", "1.2.3-4"),
    ("1.2.3", "1.2.3-4-foo"),
    ("1.2.3-5-foo", "1.2.3-5"),
    ("1.2.3-5", "1.2.3-4"),
    ("1.2.3-5-foo", "1.2.3-5-Foo"),
    ("3.0.0", "2.7.2+asdf"),
    ("1.2.3-a.10", "1.2.3-a.5"),
    ("1.2.3-a.b", "1.2.3-a.5"),
    ("1.2.3-a.b", "1.2.3-a"),
    ("1.2.3-a.b.c.10.d.5", "1.2.3-a.b.c.5.d.100"),
    ("1.2.3-r2", "1.2.3-r100"),
    ("1.2.3-r100", "1.2.3-R2"),
]


@pytest.mark.parametrize(("greater", "lesser"), NPM_GREATER)
def test_npm_ordering(greater: str, lesser: str) -> None:
    a, b = _npm(greater), _npm(lesser)
    assert a > b
    assert b < a
    assert a >= b
    assert b <= a
    assert a != b


# Adapted from node-semver test/fixtures/equality.js (ISC licence). Upstream's loose rows
# with a space between `v`/`=` and the number are kept: we tolerate any leading `v`, `=`
# and whitespace.
NPM_EQUAL = [
    ("1.2.3", "v1.2.3"),
    ("1.2.3", "=1.2.3"),
    ("1.2.3", "v 1.2.3"),
    ("1.2.3", "= 1.2.3"),
    ("1.2.3", " v1.2.3"),
    ("1.2.3", " =1.2.3"),
    ("1.2.3-0", "v1.2.3-0"),
    ("1.2.3-0", " = 1.2.3-0"),
    ("1.2.3-1", "=1.2.3-1"),
    ("1.2.3-beta", "v1.2.3-beta"),
    ("1.2.3-beta", " v 1.2.3-beta"),
    ("1.2.3-beta+build", " = 1.2.3-beta+otherbuild"),
    ("1.2.3+build", " = 1.2.3+otherbuild"),
    ("1.2.3-beta+build", "1.2.3-beta+otherbuild"),
    ("1.2.3+build", "1.2.3+otherbuild"),
    ("  v1.2.3+build", "1.2.3+otherbuild"),
]


@pytest.mark.parametrize(("left", "right"), NPM_EQUAL)
def test_npm_equality_ignores_prefix_and_build(left: str, right: str) -> None:
    a, b = _npm(left), _npm(right)
    assert a == b
    assert hash(a) == hash(b)
    assert not a < b
    assert a <= b


@pytest.mark.parametrize(
    "text",
    [
        "",
        "1",
        "1.2",
        "1.2.3.4",
        "01.2.3",
        "1.02.3",
        "1.2.3-01",
        "1.2.3-",
        "1.2.3+",
        "1.2.3-a..b",
        "1.2.3pre",
        "1.2.x",
        "latest",
        "not a version",
        "^1.2.3",
        "1.2.3 - 2.0.0",
        "1.2.3-é",
        "\u0661.\u0662.\u0663",  # Arabic-Indic digits
        "9007199254740992.0.0",
        "1." * 200 + "1",
    ],
)
def test_npm_invalid_is_none(text: str) -> None:
    assert parse_version(ECOSYSTEM_NPM, text) is None


def test_npm_fields() -> None:
    v = _npm(" v1.2.3-beta.4+build ")
    assert (v.major, v.minor, v.patch) == (1, 2, 3)
    assert v.is_prerelease
    assert not is_stable(v)
    assert v.text == " v1.2.3-beta.4+build "
    assert is_stable(_npm("1.2.3+build"))


# PEP 440 ordering, including epochs, post, dev and local releases: left < right.
PYPI_LESS = [
    ("1.0.dev0", "1.0a1"),
    ("1.0a1", "1.0a2.dev0"),
    ("1.0a2.dev0", "1.0a2"),
    ("1.0a2", "1.0b1"),
    ("1.0b1", "1.0rc1"),
    ("1.0rc1", "1.0"),
    ("1.0", "1.0+local"),
    ("1.0+local", "1.0.post1.dev0"),
    ("1.0.post1.dev0", "1.0.post1"),
    ("1.0.post1", "1.0.1"),
    ("1.0.1", "1.1"),
    ("1.9", "1.10"),
    ("2013.10", "1!0.1"),
    ("1!1.0", "2!0.0.1"),
    ("1.0+abc.5", "1.0+abc.10"),
    ("1.0+abc", "1.0+abc.5"),
]


@pytest.mark.parametrize(("lesser", "greater"), PYPI_LESS)
def test_pypi_ordering(lesser: str, greater: str) -> None:
    a, b = _pypi(lesser), _pypi(greater)
    assert a < b
    assert b > a
    assert a != b


@pytest.mark.parametrize(
    ("left", "right"),
    [("1.0", "1.0.0"), ("1.0", "v1.0"), ("1.0rc1", "1.0-RC1"), ("1.0.post1", "1.0-1")],
)
def test_pypi_equality_is_normalised(left: str, right: str) -> None:
    a, b = _pypi(left), _pypi(right)
    assert a == b
    assert hash(a) == hash(b)


@pytest.mark.parametrize(
    "text",
    ["", "french toast", "1.0-foo-bar", "1.0.0-beta.1.2.x", "==1.0", "1.0 2.0", "1" * 5000],
)
def test_pypi_legacy_or_invalid_is_none(text: str) -> None:
    assert parse_version(ECOSYSTEM_PYPI, text) is None


def test_pypi_fields_and_stability() -> None:
    v = _pypi("1!2.3rc1")
    assert (v.major, v.minor, v.patch) == (2, 3, 0)
    assert v.is_prerelease
    assert not is_stable(_pypi("1.0.dev3"))
    assert is_stable(_pypi("1.0.post2"))
    assert is_stable(_pypi("2"))
    assert _pypi("2").minor == 0


def test_unknown_ecosystem_is_none() -> None:
    assert parse_version("cargo", "1.0.0") is None


def test_versions_from_different_ecosystems_do_not_order() -> None:
    a, b = _npm("1.0.0"), _pypi("1.0.0")
    assert a != b
    with pytest.raises(TypeError):
        _ = a < b


@pytest.mark.parametrize(
    ("eco", "old", "new", "level"),
    [
        (ECOSYSTEM_NPM, "1.2.3", "2.0.0", "major"),
        (ECOSYSTEM_NPM, "1.2.3", "1.3.0", "minor"),
        (ECOSYSTEM_NPM, "1.2.3", "1.2.4", "patch"),
        # 0.x: a minor change is breaking under caret semantics.
        (ECOSYSTEM_NPM, "0.2.3", "0.3.0", "major"),
        (ECOSYSTEM_NPM, "0.2.3", "0.2.4", "patch"),
        (ECOSYSTEM_NPM, "1.0.0-beta", "1.0.0", "patch"),
        (ECOSYSTEM_NPM, "1.2.3", "1.2.3", None),
        (ECOSYSTEM_NPM, "1.2.3", "1.2.2", None),
        (ECOSYSTEM_PYPI, "1.2", "2.0", "major"),
        (ECOSYSTEM_PYPI, "1.2", "1.3", "minor"),
        (ECOSYSTEM_PYPI, "1.2", "1.2.1", "patch"),
        # PEP 440 has no caret semantics, so 0.x minors stay minor.
        (ECOSYSTEM_PYPI, "0.2", "0.3", "minor"),
        (ECOSYSTEM_PYPI, "1.2", "1.2.post1", "patch"),
        (ECOSYSTEM_PYPI, "1.0", "1.0.0", None),
    ],
)
def test_bump_level(eco: str, old: str, new: str, level: str | None) -> None:
    a = parse_version(eco, old)
    b = parse_version(eco, new)
    assert a is not None
    assert b is not None
    assert bump_level(a, b) == level


def test_bump_level_across_ecosystems_is_none() -> None:
    assert bump_level(_npm("1.0.0"), _pypi("2.0.0")) is None
