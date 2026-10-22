from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from dormouse.check.models import Severity
from dormouse.config import Settings, load_settings
from dormouse.policy import ActivityMode, Policy, activity_mode, effective_policy, is_ignored

NOW = datetime(2026, 6, 1, tzinfo=UTC)


def test_defaults_match_the_spec() -> None:
    policy = Policy()
    assert (policy.active_days, policy.stale_ref_days, policy.eol_warn_days) == (30, 30, 90)
    assert (policy.cve.direct, policy.cve.transitive, policy.cve.dev) == (
        Severity.LOW,
        Severity.MODERATE,
        Severity.HIGH,
    )
    assert (policy.bumps.constraint, policy.bumps.lockfile) == ("individual", "summary")
    assert policy.activity == "auto"
    assert policy.ignore == []


def test_yaml_overrides_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DORMOUSE_CONFIG", raising=False)
    config = tmp_path / "d.yml"
    config.write_text(
        "policy:\n"
        "  active_days: 14\n"
        "  cve: {transitive: high}\n"
        "  bumps: {lockfile: 'off'}\n"
        "  ignore:\n"
        "    - {package: 'npm:caniuse-lite'}\n"
        "    - {package: 'Packagist:acme/x', repo: gitlab.example.com/example-org/app}\n"
    )
    policy = load_settings(config).policy
    assert policy.active_days == 14
    assert (policy.cve.direct, policy.cve.transitive) == (Severity.LOW, Severity.HIGH)
    assert policy.bumps.lockfile == "off"
    assert len(policy.ignore) == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"active_days": -1},
        {"cve": {"direct": "severe"}},
        {"ignore": [{"package": "no-ecosystem"}]},
        {"ignore": [{"package": "cargo:serde"}]},
        {"ignore": [{"package": " :name"}]},
        {"ignore": [{"package": "npm: "}]},
        {"unknown": 1},
    ],
)
def test_invalid_policy_is_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Policy.model_validate(bad)


@pytest.mark.parametrize(
    ("days_ago", "mode"),
    [
        (0, ActivityMode.ACTIVE),
        (29, ActivityMode.ACTIVE),
        (30, ActivityMode.DORMANT),
        (400, ActivityMode.DORMANT),
    ],
)
def test_activity_boundary(days_ago: int, mode: ActivityMode) -> None:
    assert activity_mode(Policy(), NOW - timedelta(days=days_ago), now=NOW) == mode


def test_a_forced_activity_mode_wins() -> None:
    old = NOW - timedelta(days=400)
    assert activity_mode(Policy(activity="active-only"), old, now=NOW) == ActivityMode.ACTIVE
    assert activity_mode(Policy(activity="full"), NOW, now=NOW) == ActivityMode.DORMANT


def test_ignore_rules_match_by_ecosystem_name_and_optional_repo() -> None:
    policy = Policy.model_validate(
        {
            "ignore": [
                {"package": "npm:caniuse-lite"},
                {"package": "PyPI:Foo_Bar"},
                {"package": "Packagist:acme/x", "repo": "h/o/app"},
            ]
        }
    )
    assert is_ignored(policy, "npm", "caniuse-lite", repo="h/o/any")
    assert not is_ignored(policy, "npm", "caniuse", repo="h/o/any")
    assert is_ignored(policy, "PyPI", "foo-bar", repo="h/o/any")
    assert is_ignored(policy, "Packagist", "Acme/X", repo="h/o/app")
    assert not is_ignored(policy, "Packagist", "acme/x", repo="h/o/other")


def test_ignore_rule_ecosystems_are_case_insensitive_and_canonicalised() -> None:
    policy = Policy.model_validate(
        {
            "ignore": [
                {"package": "pypi:requests"},
                {"package": " packagist : monolog/monolog "},
                {"package": "NPM:left-pad"},
            ]
        }
    )
    assert [r.package for r in policy.ignore] == [
        "PyPI:requests",
        "Packagist:monolog/monolog",
        "npm:left-pad",
    ]
    assert is_ignored(policy, "PyPI", "Requests", repo="h/o/any")
    assert is_ignored(policy, "Packagist", "monolog/monolog", repo="h/o/any")
    assert is_ignored(policy, "npm", "left-pad", repo="h/o/any")


def test_an_unknown_ignore_ecosystem_is_named_in_the_error() -> None:
    with pytest.raises(ValidationError, match="unknown ecosystem 'cargo'"):
        Policy.model_validate({"ignore": [{"package": "cargo:serde"}]})


def test_effective_policy_is_the_global_policy_for_now() -> None:
    settings = Settings(policy=Policy(active_days=7))
    assert effective_policy(settings, "h/o/r").active_days == 7
