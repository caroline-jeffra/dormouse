import pytest

from dormouse.contract.snapshot import ECOSYSTEM_NPM
from dormouse.versions import Range, Version, parse_range, parse_version
from dormouse.versions.ranges import IntervalRange

MAX_SAFE_INTEGER = 2**53 - 1


def _range(text: str) -> Range:
    r = parse_range(ECOSYSTEM_NPM, text)
    assert r is not None, text
    return r


def _v(text: str) -> Version:
    v = parse_version(ECOSYSTEM_NPM, text)
    assert v is not None, text
    return v


def _render(r: Range) -> str:
    """node-semver's canonical form, after intersecting each comparator set."""
    assert isinstance(r, IntervalRange)
    sets = []
    for i in r.intervals:
        lo, hi = i.lower, i.upper
        if lo is not None and hi is not None and lo.version == hi.version:
            sets.append(lo.version.text)
            continue
        parts = []
        if lo is not None:
            parts.append((">=" if lo.inclusive else ">") + lo.version.text)
        if hi is not None:
            parts.append(("<=" if hi.inclusive else "<") + hi.version.text)
        sets.append(" ".join(parts) or "*")
    return "||".join(sets) if sets else "(empty)"


# Adapted from node-semver test/fixtures/range-include.js (ISC licence). Rows needing
# `loose` (e.g. `1.2.3pre`) or `includePrerelease` are omitted: we support neither.
INCLUDE = [
    ("1.0.0 - 2.0.0", "1.2.3"),
    ("^1.2.3+build", "1.2.3"),
    ("^1.2.3+build", "1.3.0"),
    ("1.2.3-pre+asdf - 2.4.3-pre+asdf", "1.2.3"),
    ("1.2.3-pre+asdf - 2.4.3-pre+asdf", "1.2.3-pre.2"),
    ("1.2.3-pre+asdf - 2.4.3-pre+asdf", "2.4.3-alpha"),
    ("1.2.3+asdf - 2.4.3+asdf", "1.2.3"),
    ("1.0.0", "1.0.0"),
    (">=*", "0.2.4"),
    ("", "1.0.0"),
    ("*", "1.2.3"),
    ("*", "v1.2.3"),
    (">=1.0.0", "1.0.0"),
    (">=1.0.0", "1.0.1"),
    (">=1.0.0", "1.1.0"),
    (">1.0.0", "1.0.1"),
    (">1.0.0", "1.1.0"),
    ("<=2.0.0", "2.0.0"),
    ("<=2.0.0", "1.9999.9999"),
    ("<=2.0.0", "0.2.9"),
    ("<2.0.0", "1.9999.9999"),
    ("<2.0.0", "0.2.9"),
    (">= 1.0.0", "1.0.0"),
    (">=  1.0.0", "1.0.1"),
    (">=   1.0.0", "1.1.0"),
    ("> 1.0.0", "1.0.1"),
    (">  1.0.0", "1.1.0"),
    ("<=   2.0.0", "2.0.0"),
    ("<= 2.0.0", "1.9999.9999"),
    ("<=  2.0.0", "0.2.9"),
    ("<    2.0.0", "1.9999.9999"),
    ("<\t2.0.0", "0.2.9"),
    (">=0.1.97", "v0.1.97"),
    (">=0.1.97", "0.1.97"),
    ("0.1.20 || 1.2.4", "1.2.4"),
    (">=0.2.3 || <0.0.1", "0.0.0"),
    (">=0.2.3 || <0.0.1", "0.2.3"),
    (">=0.2.3 || <0.0.1", "0.2.4"),
    ("||", "1.3.4"),
    ("2.x.x", "2.1.3"),
    ("1.2.x", "1.2.3"),
    ("1.2.x || 2.x", "2.1.3"),
    ("1.2.x || 2.x", "1.2.3"),
    ("x", "1.2.3"),
    ("2.*.*", "2.1.3"),
    ("1.2.*", "1.2.3"),
    ("1.2.* || 2.*", "2.1.3"),
    ("1.2.* || 2.*", "1.2.3"),
    ("2", "2.1.2"),
    ("2.3", "2.3.1"),
    ("~0.0.1", "0.0.1"),
    ("~0.0.1", "0.0.2"),
    ("~x", "0.0.9"),
    ("~2", "2.0.9"),
    ("~2.4", "2.4.0"),
    ("~2.4", "2.4.5"),
    ("~>3.2.1", "3.2.2"),
    ("~1", "1.2.3"),
    ("~>1", "1.2.3"),
    ("~> 1", "1.2.3"),
    ("~1.0", "1.0.2"),
    ("~ 1.0", "1.0.2"),
    ("~ 1.0.3", "1.0.12"),
    (">=1", "1.0.0"),
    (">= 1", "1.0.0"),
    ("<1.2", "1.1.1"),
    ("< 1.2", "1.1.1"),
    ("~v0.5.4-pre", "0.5.5"),
    ("~v0.5.4-pre", "0.5.4"),
    ("=0.7.x", "0.7.2"),
    ("<=0.7.x", "0.7.2"),
    (">=0.7.x", "0.7.2"),
    ("<=0.7.x", "0.6.2"),
    ("~1.2.1 >=1.2.3", "1.2.3"),
    ("~1.2.1 =1.2.3", "1.2.3"),
    ("~1.2.1 1.2.3", "1.2.3"),
    ("~1.2.1 >=1.2.3 1.2.3", "1.2.3"),
    ("~1.2.1 1.2.3 >=1.2.3", "1.2.3"),
    (">=1.2.1 1.2.3", "1.2.3"),
    ("1.2.3 >=1.2.1", "1.2.3"),
    (">=1.2.3 >=1.2.1", "1.2.3"),
    (">=1.2.1 >=1.2.3", "1.2.3"),
    (">=1.2", "1.2.8"),
    ("^1.2.3", "1.8.1"),
    ("^0.1.2", "0.1.2"),
    ("^0.1", "0.1.2"),
    ("^0.0.1", "0.0.1"),
    ("^1.2", "1.4.2"),
    ("^1.2 ^1", "1.4.2"),
    ("^1.2.3-alpha", "1.2.3-pre"),
    ("^1.2.0-alpha", "1.2.0-pre"),
    ("^0.0.1-alpha", "0.0.1-beta"),
    ("^0.0.1-alpha", "0.0.1"),
    ("^0.1.1-alpha", "0.1.1-beta"),
    ("^x", "1.2.3"),
    ("x - 1.0.0", "0.9.7"),
    ("x - 1.x", "0.9.7"),
    ("1.0.0 - x", "1.9.7"),
    ("1.x - x", "1.9.7"),
    ("<=7.x", "7.9.9"),
]


@pytest.mark.parametrize(("text", "version"), INCLUDE)
def test_range_includes(text: str, version: str) -> None:
    assert _range(text).contains(_v(version))


# Adapted from node-semver test/fixtures/range-exclude.js (ISC licence). Rows needing
# `loose` or `includePrerelease` are omitted, as are rows whose version is not valid
# strict semver (`glorp`, `1.0.0beta`): those fail parse_version instead.
EXCLUDE = [
    ("1.0.0 - 2.0.0", "2.2.3"),
    ("1.2.3+asdf - 2.4.3+asdf", "1.2.3-pre.2"),
    ("1.2.3+asdf - 2.4.3+asdf", "2.4.3-alpha"),
    ("^1.2.3+build", "2.0.0"),
    ("^1.2.3+build", "1.2.0"),
    ("^1.2.3", "1.2.3-pre"),
    ("^1.2", "1.2.0-pre"),
    (">1.2", "1.3.0-beta"),
    ("<=1.2.3", "1.2.3-beta"),
    ("^1.2.3", "1.2.3-beta"),
    ("=0.7.x", "0.7.0-asdf"),
    (">=0.7.x", "0.7.0-asdf"),
    ("<=0.7.x", "0.7.0-asdf"),
    ("1.0.0", "1.0.1"),
    (">=1.0.0", "0.0.0"),
    (">=1.0.0", "0.0.1"),
    (">=1.0.0", "0.1.0"),
    (">1.0.0", "0.0.1"),
    (">1.0.0", "0.1.0"),
    ("<=2.0.0", "3.0.0"),
    ("<=2.0.0", "2.9999.9999"),
    ("<=2.0.0", "2.2.9"),
    ("<2.0.0", "2.9999.9999"),
    ("<2.0.0", "2.2.9"),
    (">=0.1.97", "v0.1.93"),
    (">=0.1.97", "0.1.93"),
    ("0.1.20 || 1.2.4", "1.2.3"),
    (">=0.2.3 || <0.0.1", "0.0.3"),
    (">=0.2.3 || <0.0.1", "0.2.2"),
    ("2.x.x", "1.1.3"),
    ("2.x.x", "3.1.3"),
    ("1.2.x", "1.3.3"),
    ("1.2.x || 2.x", "3.1.3"),
    ("1.2.x || 2.x", "1.1.3"),
    ("2.*.*", "1.1.3"),
    ("2.*.*", "3.1.3"),
    ("1.2.*", "1.3.3"),
    ("1.2.* || 2.*", "3.1.3"),
    ("1.2.* || 2.*", "1.1.3"),
    ("2", "1.1.2"),
    ("2.3", "2.4.1"),
    ("~0.0.1", "0.1.0-alpha"),
    ("~0.0.1", "0.1.0"),
    ("~2.4", "2.5.0"),
    ("~2.4", "2.3.9"),
    ("~>3.2.1", "3.3.2"),
    ("~>3.2.1", "3.2.0"),
    ("~1", "0.2.3"),
    ("~>1", "2.2.3"),
    ("~1.0", "1.1.0"),
    ("<1", "1.0.0"),
    (">=1.2", "1.1.1"),
    ("~v0.5.4-beta", "0.5.4-alpha"),
    ("=0.7.x", "0.8.2"),
    (">=0.7.x", "0.6.2"),
    ("<0.7.x", "0.7.2"),
    ("<1.2.3", "1.2.3-beta"),
    ("=1.2.3", "1.2.3-beta"),
    (">1.2", "1.2.8"),
    ("^0.0.1", "0.0.2-alpha"),
    ("^0.0.1", "0.0.2"),
    ("^1.2.3", "2.0.0-alpha"),
    ("^1.2.3", "1.2.2"),
    ("^1.2", "1.1.9"),
    ("*", "v1.2.3-foo"),
    ("^1.0.0", "2.0.0-rc1"),
    ("1 - 2", "2.0.0-pre"),
    ("1 - 2", "1.0.0-pre"),
    ("1.0 - 2", "1.0.0-pre"),
    ("1.1.x", "1.0.0-a"),
    ("1.1.x", "1.1.0-a"),
    ("1.1.x", "1.2.0-a"),
    ("1.x", "1.0.0-a"),
    ("1.x", "1.1.0-a"),
    ("1.x", "1.2.0-a"),
    (">=1.0.0 <1.1.0", "1.1.0"),
    (">=1.0.0 <1.1.0", "1.1.0-pre"),
    (">=1.0.0 <1.1.0-pre", "1.1.0-pre"),
]


@pytest.mark.parametrize(("text", "version"), EXCLUDE)
def test_range_excludes(text: str, version: str) -> None:
    assert not _range(text).contains(_v(version))


# Adapted from node-semver test/fixtures/range-parse.js (ISC licence), strict mode only.
# Upstream keeps redundant comparators (`>=1.2.0 <1.3.0-0 >=1.2.3`); ours are intersected,
# so those expectations are rewritten as the single interval they denote; unsatisfiable
# sets are dropped ("(empty)" when none is left); and upstream's elision of a redundant
# `>=0.0.0` is not reproduced. Omitted: rows using JS-only whitespace
# (U+00A0, U+FEFF) and the recent detached-`+build` rows (`~ +build 1`, `>= 1 +build < 2`).
PARSE = [
    ("1.0.0 - 2.0.0", ">=1.0.0 <=2.0.0"),
    ("1 - 2", ">=1.0.0 <3.0.0-0"),
    ("1.0 - 2.0", ">=1.0.0 <2.1.0-0"),
    ("1.0.0", "1.0.0"),
    (">=*", "*"),
    ("", "*"),
    ("*", "*"),
    (">=1.0.0", ">=1.0.0"),
    (">1.0.0", ">1.0.0"),
    ("<=2.0.0", "<=2.0.0"),
    ("1", ">=1.0.0 <2.0.0-0"),
    ("<2.0.0", "<2.0.0"),
    (">= 1.0.0", ">=1.0.0"),
    ("> 1.0.0", ">1.0.0"),
    ("<    2.0.0", "<2.0.0"),
    ("<\t2.0.0", "<2.0.0"),
    ("1.2.3-dev = 1.2.3-dev", "1.2.3-dev"),
    ("1.2.3 = 1.2.3", "1.2.3"),
    (">=\t1.2.3 <\n2.0.0", ">=1.2.3 <2.0.0"),
    ("= v1.2.3", "1.2.3"),
    (">= 1.2 < 2", ">=1.2.0 <2.0.0-0"),
    ("~ 1.2 >= 1.2.3", ">=1.2.3 <1.3.0-0"),
    ("^ 0.2.3 < 0.3.0", ">=0.2.3 <0.3.0-0"),
    (">= 1.x <= 2.X", ">=1.0.0 <3.0.0-0"),
    ("> *", "<0.0.0-0"),
    ("<= 0.x", "<1.0.0-0"),
    ("1.2.3+dev = 1.2.3+build", "1.2.3"),
    ("1.2.3 = 1.2.3 || >= 2 < 3", "1.2.3||>=2.0.0 <3.0.0-0"),
    ("1.2.3+build - 2.0.0+build", ">=1.2.3 <=2.0.0"),
    (">= 2 < 1", "(empty)"),
    (">= 1.2.3 > 1.2.3", ">1.2.3"),
    ("~1.2.3-dev = 1.2.3-dev", "1.2.3-dev"),
    ("1.2.3-dev = 1", "1.2.3-dev"),
    ("1.2.3-dev = x", "1.2.3-dev"),
    ("1.2.3-dev || = 2.0.0", "1.2.3-dev||2.0.0"),
    ("1.2.3-dev - 2.0.0-dev", ">=1.2.3-dev <=2.0.0-dev"),
    ("||", "*||*"),
    ("2.x.x", ">=2.0.0 <3.0.0-0"),
    ("1.2.x || 2.x", ">=1.2.0 <1.3.0-0||>=2.0.0 <3.0.0-0"),
    ("vvv1", ">=1.0.0 <2.0.0-0"),
    (">= vvv1", ">=1.0.0"),
    ("~1.2.3-beta.4", ">=1.2.3-beta.4 <1.3.0-0"),
    ("^0", ">=0.0.0 <1.0.0-0"),
    ("^0.0.1-beta", ">=0.0.1-beta <0.0.2-0"),
    ("^1.2.3-beta.4", ">=1.2.3-beta.4 <2.0.0-0"),
    ("^ 1.2 ^ 1", ">=1.2.0 <2.0.0-0"),
    ("1.2 - 3.4.5", ">=1.2.0 <=3.4.5"),
    ("1.2.3 - 3.4", ">=1.2.3 <3.5.0-0"),
    (">1", ">=2.0.0"),
    (">1.2", ">=1.3.0"),
    ("<x <* || >* 2.x", "<0.0.0-0"),
    (">x 2.x || * || <x", "*||<0.0.0-0"),
    (f"={MAX_SAFE_INTEGER}.0.0", f"{MAX_SAFE_INTEGER}.0.0"),
    (f"^{MAX_SAFE_INTEGER - 1}.0.0", f">={MAX_SAFE_INTEGER - 1}.0.0 <{MAX_SAFE_INTEGER}.0.0-0"),
    ("1.x.x+build >2.x+build", "(empty)"),
    (">1.x+build <=2.x.x+meta", ">=2.0.0 <3.0.0-0"),
    ("1.x.x-alpha+build", ">=1.0.0 <2.0.0-0"),
    ("4.17.0+" + "a" * 251, "4.17.0"),
    ("1.2.3+sha256." + "a" * 200 + "." + "b" * 200, "1.2.3"),
    ("<=1.2.X", "<1.3.0-0"),
    ("<1.2.*", "<1.2.0-0"),
    ("=x.x", "*"),
    ("<*.*.*", "<0.0.0-0"),
    (">=0.0.0-0", ">=0.0.0-0"),
    ("0.0", ">=0.0.0 <0.1.0-0"),
    ("~0.0.1", ">=0.0.1 <0.1.0-0"),
    ("^0.0.0", ">=0.0.0 <0.0.1-0"),
    ("* - 2.3.4", "<=2.3.4"),
    ("1.2.3 - *", ">=1.2.3"),
    ("1.x - 2.3.x", ">=1.0.0 <2.4.0-0"),
    ("1.2\t-\n2.3", ">=1.2.0 <2.4.0-0"),
    (">=1.2.3 <* <2.0.0", "(empty)"),
    (" || 1.2.3", "*||1.2.3"),
    ("1.2.3-01alpha", "1.2.3-01alpha"),
    ("1.2.3+00", "1.2.3"),
    ("1.2.3-2.0.0", "1.2.3-2.0.0"),
    (f"1.2.3 - 1.2.{MAX_SAFE_INTEGER}", f">=1.2.3 <=1.2.{MAX_SAFE_INTEGER}"),
]


@pytest.mark.parametrize(("text", "expected"), PARSE)
def test_range_parse(text: str, expected: str) -> None:
    assert _render(_range(text)) == expected


INVALID = [
    "== 1",
    ">v= 1.2.3",
    "> +foo 1.2.3",
    "1.2.3 +build = 1.2.3",
    "= 01.2.3",
    "=>1.2.3",
    "=<1.2.3",
    "><1.2.3",
    "> = 1.2.3",
    "1.2.3-dev= 1",
    "1.2.3 || 1.2.3= x",
    "1.x.5",
    "1.*.5",
    "> invalid",
    "x.1",
    "x.x.1",
    "vvv1.2.3",
    "===1.2.3",
    "v=1.2.3",
    ">01.02.03",
    "~1.2.3beta",
    ">=09090",
    f"^{MAX_SAFE_INTEGER}.0.0",
    "1.2.3 || invalid",
    ">=1.2.3 invalid <2.0.0",
    "1.2.3-01",
    "1.2.3-",
    "1.2.3-alpha..1",
    "1.2.3-alpha_1",
    "1.2.3+",
    "1.2.3.4",
    "1.",
    "1.2.3, <2.0.0",
    "1.2.3 | 2.0.0",
    ">=",
    "~",
    "^",
    "1.2.3 -",
    "- 2.0.0",
    f"{MAX_SAFE_INTEGER + 1}.0.0",
    f"~1.{MAX_SAFE_INTEGER}.0",
    f"^0.0.{MAX_SAFE_INTEGER}",
    f">1.{MAX_SAFE_INTEGER}",
    f"<={MAX_SAFE_INTEGER}",
    # Not ranges at all: dist-tags, aliases, protocols, URLs and paths.
    "latest",
    "next",
    "npm:react@^18.0.0",
    "workspace:*",
    "workspace:^1.2.3",
    "file:../local-pkg",
    "link:../local-pkg",
    "github:user/repo#v1.0.0",
    "user/repo",
    "git+https://github.com/user/repo.git#semver:^1.0.0",
    "git+ssh://git@github.com:user/repo.git",
    "https://example.com/pkg.tgz",
    "./local",
]


@pytest.mark.parametrize("text", INVALID)
def test_invalid_ranges_are_none(text: str) -> None:
    assert parse_range(ECOSYSTEM_NPM, text) is None


@pytest.mark.parametrize(
    ("text", "version", "included"),
    [
        ("^1.2.3", "2.0.0-0", False),
        ("^1.2.3", "1.99.99", True),
        ("1.2.3 - 2", "2.99.0", True),
        ("1.2.3 - 2", "3.0.0", False),
        ("~1", "1.99.0", True),
        ("^1.2.x", "1.2.0", True),
        ("^1.2.x", "1.9.0", True),
        ("^1.2.x", "2.0.0", False),
        (">= 1.2.3", "1.2.3", True),
    ],
)
def test_plan_examples(text: str, version: str, included: bool) -> None:
    assert _range(text).contains(_v(version)) is included


def test_prerelease_needs_a_comparator_on_the_same_tuple() -> None:
    r = _range(">1.2.3-alpha.3")
    assert r.contains(_v("1.2.3-alpha.7"))
    assert r.contains(_v("3.4.5"))
    assert not r.contains(_v("3.4.5-alpha.9"))
    # Each comparator set decides on its own.
    union = _range("<1.0.0 || >=2.0.0-beta <3.0.0")
    assert union.contains(_v("2.0.0-rc.1"))
    assert not union.contains(_v("0.9.0-rc.1"))


def test_range_rejects_versions_of_other_ecosystems() -> None:
    other = parse_version("PyPI", "1.0.0")
    assert other is not None
    assert not _range("*").contains(other)


# Adapted from node-semver test/ranges/min-version.js (ISC licence). Where a stable version
# is in range, minimum() prefers it over a lower prerelease bound (upstream returns the
# prerelease), so `~1.1.1-beta` gives 1.1.1 and `>1.0.0-0` gives 1.0.0.
MINIMUM = [
    ("*", "0.0.0"),
    ("* || >=2", "0.0.0"),
    (">=2 || *", "0.0.0"),
    (">2 || *", "0.0.0"),
    ("1.0.0", "1.0.0"),
    ("1.0", "1.0.0"),
    ("1.0.x", "1.0.0"),
    ("1.0.*", "1.0.0"),
    ("1", "1.0.0"),
    ("1.x.x", "1.0.0"),
    ("1.x", "1.0.0"),
    ("=1.0.0", "1.0.0"),
    ("~1.1.1", "1.1.1"),
    ("~1.1.1-beta", "1.1.1"),
    ("~1.1.1 || >=2", "1.1.1"),
    ("^1.1.1", "1.1.1"),
    ("^1.1.1-beta", "1.1.1"),
    ("^1.1.1 || >=2", "1.1.1"),
    ("^2.16.2 ^2.16", "2.16.2"),
    ("1.1.1 - 1.8.0", "1.1.1"),
    ("1.1 - 1.8.0", "1.1.0"),
    ("<2", "0.0.0"),
    ("<0.0.0-beta", "0.0.0-0"),
    ("<0.0.1-beta", "0.0.0"),
    ("<2 || >4", "0.0.0"),
    (">4 || <2", "0.0.0"),
    ("<=2 || >=4", "0.0.0"),
    ("<0.0.0-beta >0.0.0-alpha", "0.0.0-alpha.0"),
    (">=1.1.1 <2 || >=2.2.2 <2", "1.1.1"),
    (">=2.2.2 <2 || >=1.1.1 <2", "1.1.1"),
    (">1.0.0", "1.0.1"),
    (">1.0.0-0", "1.0.0"),
    (">2 || >1.0.0", "1.0.1"),
    (">=1.0.0-beta <1.0.0", "1.0.0-beta"),
    (">=0", "0.0.0"),
]


@pytest.mark.parametrize(("text", "expected"), MINIMUM)
def test_minimum(text: str, expected: str) -> None:
    assert _range(text).minimum() == _v(expected)


@pytest.mark.parametrize("text", [">4 <3", "<0.0.0", ">=1.2.3 <1.2.3", ">*"])
def test_minimum_of_unsatisfiable_range_is_none(text: str) -> None:
    assert _range(text).minimum() is None
