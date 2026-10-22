import pytest

from dormouse.contract.snapshot import ECOSYSTEM_PYPI
from dormouse.versions import Range, Version, parse_range, parse_version


def _range(text: str) -> Range:
    r = parse_range(ECOSYSTEM_PYPI, text)
    assert r is not None, text
    return r


def _v(text: str) -> Version:
    v = parse_version(ECOSYSTEM_PYPI, text)
    assert v is not None, text
    return v


@pytest.mark.parametrize(
    ("text", "version", "included"),
    [
        ("", "1.0", True),
        ("", "0.0.1", True),
        ("~=1.4.2", "1.4.2", True),
        ("~=1.4.2", "1.4.9", True),
        ("~=1.4.2", "1.5.0", False),
        ("~=1.4.2", "1.4.1", False),
        ("~=1.4", "1.9", True),
        ("~=1.4", "2.0", False),
        # `!=` is a union: both sides of the hole.
        ("!=1.5", "1.4", True),
        ("!=1.5", "1.6", True),
        ("!=1.5", "1.5", False),
        ("!=1.5", "1.5.0", False),
        ("!=1.5.*", "1.5.3", False),
        ("!=1.5.*", "1.6.0", True),
        (">=1.0,!=1.3.4.*,<2.0", "1.3.4.1", False),
        (">=1.0,!=1.3.4.*,<2.0", "1.3.5", True),
        (">= 1.0 , < 2.0", "1.5", True),
        ("===1.0", "1.0", True),
        ("===1.0", "1.0.0", False),
        ("==1.0.*", "1.0.7", True),
        ("==1.0.*", "1.1", False),
        ("==1.0", "1.0+local", True),
        (">1.0", "1.0.post1", False),
        (">1.0", "1.0.1", True),
        ("<=2.0", "2.0", True),
        ("==1!2.0", "1!2.0", True),
        ("==1!2.0", "2.0", False),
        # Prereleases are excluded unless a specifier names one.
        (">=1.0", "2.0rc1", False),
        (">=1.0", "1.5.dev0", False),
        ("", "1.0a1", False),
        ("<2", "1.5a1", False),
        ("~=1.4", "1.5b2", False),
        (">=1.0rc1", "2.0rc1", True),
        (">=1.0rc1", "1.0rc1", True),
        ("==2.0rc1", "2.0rc1", True),
        (">=1.0.dev0", "1.0.dev3", True),
    ],
)
def test_contains(text: str, version: str, included: bool) -> None:
    assert _range(text).contains(_v(version)) is included


@pytest.mark.parametrize(
    "text",
    [
        "~=1",
        "1!=2.0",
        ">=1.0 <2.0",
        "requests>=1.0",
        "latest",
        "=>1.0",
        "==",
        "1.0",
        "*",
        "^1.0",
        ">=1.0;python_version<'3'",
        "1" * 5000,
    ],
)
def test_invalid_specifiers_are_none(text: str) -> None:
    assert parse_range(ECOSYSTEM_PYPI, text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "0.0.0"),
        (">=1.4,<2", "1.4"),
        ("~=1.4.2", "1.4.2"),
        (">1.0", "1.0.1"),
        ("!=1.0", "0.0.0"),
        ("<3", "0.0.0"),
        (">=1.0,!=1.0", "1.0.1"),
        ("==2.0.*", "2.0"),
        (">=2.0rc1", "2.0"),
        ("==2.0rc1", "2.0rc1"),
        ("===1.0", "1.0"),
        (">=1!1.0", "1!1.0"),
    ],
)
def test_minimum(text: str, expected: str) -> None:
    assert _range(text).minimum() == _v(expected)


@pytest.mark.parametrize("text", ["<1.0,>2.0", "==1.0,==2.0", "===foo"])
def test_minimum_of_unsatisfiable_range_is_none(text: str) -> None:
    assert _range(text).minimum() is None


def test_range_rejects_versions_of_other_ecosystems() -> None:
    other = parse_version("npm", "1.0.0")
    assert other is not None
    assert not _range("").contains(other)
