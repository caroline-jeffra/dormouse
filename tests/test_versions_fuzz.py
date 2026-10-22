"""Every parse function returns None on bad input and never raises."""

import random

import pytest

from dormouse.contract.snapshot import ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI
from dormouse.versions import Version, bump_level, is_stable, parse_range, parse_version
from dormouse.versions.composer import normalize

ECOSYSTEMS = [ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI, "cargo", ""]

# Fragments that the grammars care about, so random strings get deep into the parsers.
FRAGMENTS = [
    *"0123456789",
    "0",
    "1",
    "99999",
    "9999999",
    "00",
    ".",
    ".",
    "-",
    "+",
    "_",
    "x",
    "X",
    "*",
    "^",
    "~",
    "~>",
    "~=",
    "<",
    ">",
    "=",
    "==",
    "===",
    "!=",
    "<>",
    ">=",
    "<=",
    "|",
    "||",
    ",",
    " ",
    "  ",
    "\t",
    "\n",
    "@",
    "@dev",
    "@beta",
    "#",
    "v",
    "a",
    "b",
    "rc",
    "RC",
    "alpha",
    "beta",
    "dev",
    "dev-",
    "-dev",
    ".x-dev",
    "patch",
    "pl",
    "p",
    "post",
    "stable",
    " as ",
    " - ",
    "!",
    "1!",
    ":",
    "/",
    "npm:",
    "\u0661",
    "\u00e9",
    "\x00",
    "(",
    ")",
    "[",
    "\\",
]

NASTY = [
    "",
    " ",
    "\n",
    "\x00",
    "||",
    "|",
    ",",
    " - ",
    "-",
    "*",
    "x",
    "@dev",
    "^",
    "~",
    "~>",
    "dev-",
    "as",
    " as ",
    "1 as",
    "as 1",
    "dev-main as",
    "1.0 as 2.0 as 3.0",
    "9" * 300,
    "1." * 3000,
    "1" * 5000,
    "1.0-" + "a" * 5000,
    "^" + "9" * 30 + ".0.0",
    ">=" + "9" * 4400,
    "~" + ".".join(["1"] * 50),
    "1.2.3-" + ".".join(["a"] * 500),
    "1.0.0+" + "+" * 100,
    "||" * 500,
    " " * 3000,
    "<" * 1000,
    "~1.0.x-dev",
    "^0.x-dev",
    "0.x-dev - 1.x-dev",
    "9999999.x-dev",
    "1.0.0-alpha1.2.3.4.5.6.7.8.9",
    "20100102.203040.1.2.3",
    "1!2!3",
    "===",
    "==1.0.*.*",
    "~=1.0.*",
    "\ufeff1.0.0",
    "\u00a0>=1.0.0",
    "1.0.0\x00",
    "\uff11.\uff12.\uff13",  # fullwidth digits
]


OPERATORS = ["", "", "v", "=", "^", "~", "~>", "~=", "<", ">", "<=", ">=", "==", "!=", "==="]
SUFFIXES = ["", "", "", "-alpha", "-beta.2", "rc1", "-RC1", "-dev", ".dev0", ".post1", "+b.1"]
JOINERS = [" ", ",", ", ", " || ", "|", " - ", " as "]


def _random_version(rng: random.Random) -> str:
    parts = [rng.choice(["0", "1", "2", "10", "x", "*", "007"]) for _ in range(rng.randint(1, 4))]
    return rng.choice(OPERATORS) + ".".join(parts) + rng.choice(SUFFIXES)


def _random_text(rng: random.Random) -> str:
    """Half grammar-shaped (operators, versions, joiners), half random fragments."""
    if rng.random() < 0.5:
        return "".join(rng.choice(FRAGMENTS) for _ in range(rng.randint(0, 16)))
    pieces = [_random_version(rng) for _ in range(rng.randint(1, 3))]
    text = pieces[0]
    for piece in pieces[1:]:
        text += rng.choice(JOINERS) + piece
    if rng.random() < 0.2:  # corrupt one character
        i = rng.randrange(len(text) + 1)
        text = text[:i] + rng.choice(FRAGMENTS) + text[i:]
    return text


def _exercise(eco: str, text: str, probes: list[Version]) -> None:
    v = parse_version(eco, text)
    if v is not None:
        assert isinstance(v.major, int)
        is_stable(v)
        hash(v)
        for p in probes:
            if type(p) is type(v):
                _ = p < v
                bump_level(p, v)
        probes.append(v)
    r = parse_range(eco, text)
    if r is not None:
        r.minimum()
        for p in probes[-20:]:
            r.contains(p)
    if eco == ECOSYSTEM_PACKAGIST:
        normalize(text)


@pytest.mark.parametrize("eco", ECOSYSTEMS)
def test_nasty_corpus_never_raises(eco: str) -> None:
    probes: list[Version] = []
    for text in NASTY:
        _exercise(eco, text, probes)


@pytest.mark.parametrize("eco", ECOSYSTEMS)
def test_random_inputs_never_raise(eco: str) -> None:
    rng = random.Random(f"dormouse-versions-{eco}")  # noqa: S311 - seeded, reproducible fuzzing
    probes: list[Version] = []
    for _ in range(4000):
        text = _random_text(rng)
        try:
            _exercise(eco, text, probes)
        except Exception as exc:  # pragma: no cover - the failure message is the point
            pytest.fail(f"{eco} raised {exc!r} on {text!r}")
    if eco in (ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI):
        assert probes, "the generator should produce some valid versions"
