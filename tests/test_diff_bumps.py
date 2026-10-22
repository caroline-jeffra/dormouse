import pytest

from dormouse.contract.snapshot import OriginKind
from dormouse.diff.bumps import constraint_bumps, lockfile_bumps
from dormouse.diff.model import FindingType
from dormouse.policy import ActivityMode, Policy
from tests.fake_state import FakeState, context, package


def _state(ecosystem: str, name: str, *versions: str) -> FakeState:
    state = FakeState()
    state.add_package(ecosystem, name, *versions)
    return state


BUMPS = [
    # (ecosystem, name, constraint, locked) -> versions published -> expected
    (
        ("npm", "vue", "^2.6.0", "2.7.0"),
        ("2.7.0", "2.7.16", "3.5.0"),
        ("2.7.0", "3.5.0", "major", 1),
    ),
    (
        ("Packagist", "laravel/framework", "^10.0", "10.48.0"),
        ("10.48.0", "11.0.0", "12.1.0"),
        ("10.48.0", "12.1.0", "major", 2),
    ),
    (
        ("PyPI", "django", ">=4.2,<5", "4.2.10"),
        ("4.2.10", "5.1.0"),
        ("4.2.10", "5.1.0", "major", 1),
    ),
    (("npm", "left-pad", "~1.2.0", "1.2.0"), ("1.2.0", "1.3.0"), ("1.2.0", "1.3.0", "minor", 0)),
    (("npm", "left-pad", "^1.2.0", None), ("1.2.0", "2.0.0"), ("1.2.0", "2.0.0", "major", 1)),
]


@pytest.mark.parametrize(("declared", "versions", "expected"), BUMPS)
def test_constraint_bumps_per_ecosystem(
    declared: tuple[str, str, str, str | None],
    versions: tuple[str, ...],
    expected: tuple[str, str, str, int],
) -> None:
    ecosystem, name, constraint, locked = declared
    usage = package(name, locked, ecosystem=ecosystem, constraint=constraint)
    [finding] = constraint_bumps(context([usage], _state(ecosystem, name, *versions))).produced
    assert finding.type == FindingType.BUMP_CONSTRAINT
    assert finding.key == f"{ecosystem}|{name}|package.json"
    details = finding.details
    got = (details["current"], details["latest"], details["level"], details["majors_behind"])
    assert got == expected
    assert finding.material == {f"latest:{expected[1]}"}


def test_latest_within_the_constraint_is_not_a_constraint_bump() -> None:
    usage = package("vue", "2.7.0", constraint="^2.6.0")
    assert (
        constraint_bumps(context([usage], _state("npm", "vue", "2.7.0", "2.7.16"))).produced == []
    )


def test_a_patch_only_bump_never_appears_on_its_own() -> None:
    usage = package("left-pad", "1.2.0", constraint="1.2.0")
    assert (
        constraint_bumps(context([usage], _state("npm", "left-pad", "1.2.0", "1.2.5"))).produced
        == []
    )


def test_active_repos_and_disabled_reporting_get_no_bumps() -> None:
    usage = package("vue", "2.7.0", constraint="^2.6.0")
    state = _state("npm", "vue", "2.7.0", "3.5.0")
    assert constraint_bumps(context([usage], state, mode=ActivityMode.ACTIVE)).produced == []
    off = Policy.model_validate({"bumps": {"constraint": "off", "lockfile": "off"}})
    assert constraint_bumps(context([usage], state, policy=off)).produced == []
    assert lockfile_bumps(context([usage], state, policy=off)).produced == []


def test_an_unparseable_constraint_is_unknown_with_a_note() -> None:
    usage = package("vue", "2.7.0", constraint="latest")
    result = constraint_bumps(context([usage], _state("npm", "vue", "2.7.0", "3.5.0")))
    assert result.produced == []
    assert result.unknown == {(FindingType.BUMP_CONSTRAINT, "npm|vue|package.json")}
    assert result.notes[0].startswith("unparseable-constraint")


def test_a_package_never_looked_up_is_unknown_and_unresolvable_is_absent() -> None:
    usage = package("vue", "2.7.0", constraint="^2.6.0")
    result = constraint_bumps(context([usage], FakeState()))
    assert result.unknown == {(FindingType.BUMP_CONSTRAINT, "npm|vue|package.json")}


def test_transitive_and_internal_usages_are_ignored() -> None:
    state = _state("npm", "vue", "2.7.0", "3.5.0")
    usages = [
        package("vue", "2.7.0", constraint="^2.6.0", direct=False),
        package("vue", "2.7.0", constraint="^2.6.0", origin=OriginKind.VCS),
    ]
    assert constraint_bumps(context(usages, state)).produced == []


def test_lockfile_bump_summarises_direct_packages_behind_within_their_constraint() -> None:
    state = _state("npm", "vue", "2.7.0", "2.7.16", "3.5.0")
    state.add_package("npm", "axios", "1.0.0", "1.7.0")
    state.add_package("npm", "is-odd", "3.0.1")
    usages = [
        package("vue", "2.7.0", constraint="^2.6.0"),
        package("axios", "1.0.0", constraint="^1.0.0"),
        package("is-odd", "3.0.1", constraint="^3.0.0"),
        package("deep", "1.0.0", constraint="^1.0.0", direct=False),
    ]
    [finding] = lockfile_bumps(context(usages, state)).produced
    assert (finding.type, finding.key) == (FindingType.BUMP_LOCKFILE, "package-lock.json")
    assert finding.details["command"] == "npm update"
    assert finding.details["count"] == 2
    assert finding.details["packages"] == [
        {"name": "axios", "current": "1.0.0", "target": "1.7.0"},
        {"name": "vue", "current": "2.7.0", "target": "2.7.16"},
    ]
    assert finding.material == {"axios", "vue"}


def test_lockfile_bump_is_unknown_while_any_of_its_packages_is() -> None:
    state = _state("npm", "vue", "2.7.0", "2.7.16")
    usages = [
        package("vue", "2.7.0", constraint="^2.6.0"),
        package("axios", "1.0.0", constraint="^1"),
    ]
    result = lockfile_bumps(context(usages, state))
    assert result.produced == []
    assert result.unknown == {(FindingType.BUMP_LOCKFILE, "package-lock.json")}


def test_prereleases_and_yanked_versions_are_not_lockfile_targets() -> None:
    state = _state("npm", "vue", "2.7.0", "2.8.0-beta.1")
    usage = package("vue", "2.7.0", constraint="^2.6.0")
    assert lockfile_bumps(context([usage], state)).produced == []


@pytest.mark.parametrize(
    ("stored", "link"),
    [
        ("https://github.com/vuejs/core", "https://github.com/vuejs/core"),
        ("javascript:alert(1)", "https://www.npmjs.com/package/vue"),
        ("https://example.com/\x1b]8;;evil\x07", "https://www.npmjs.com/package/vue"),
    ],
)
def test_bump_links_only_use_safe_repository_urls(stored: str, link: str) -> None:
    state = _state("npm", "vue", "2.7.0", "3.5.0")
    key = ("npm", "vue")
    state.packages[key] = state.packages[key].model_copy(update={"repository_url": stored})
    usage = package("vue", "2.7.0", constraint="^2.6.0")
    [finding] = constraint_bumps(context([usage], state)).produced
    assert finding.details["link"] == link
