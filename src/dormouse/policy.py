"""Reporting policy: activity mode, CVE thresholds, bump reporting and ignore rules.

v1 resolves policy from the YAML config only. ``effective_policy`` is the one seam where
category and repo overrides (stored in the database, set from the UI) will be layered on.
"""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from dormouse.check.models import Severity
from dormouse.check.registries import normalise_name
from dormouse.contract.snapshot import ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI

if TYPE_CHECKING:
    from dormouse.config import Settings


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CveThresholds(_Strict):
    """The lowest severity reported, per kind of dependency."""

    direct: Severity = Severity.LOW
    transitive: Severity = Severity.MODERATE
    dev: Severity = Severity.HIGH


def yaml_off(value: object) -> object:
    """YAML 1.1 reads a bare ``off`` as False; take it to mean the string "off"."""
    return "off" if value is False else value


class BumpReporting(_Strict):
    constraint: Literal["individual", "off"] = "individual"
    lockfile: Literal["summary", "off"] = "summary"

    _off = field_validator("constraint", "lockfile", mode="before")(yaml_off)


_IGNORABLE_ECOSYSTEMS = {e.lower(): e for e in (ECOSYSTEM_NPM, ECOSYSTEM_PYPI, ECOSYSTEM_PACKAGIST)}
_IGNORE_FORMAT = (
    "expected ecosystem:name with ecosystem one of npm, PyPI, Packagist "
    "(any case), e.g. npm:caniuse-lite"
)


class IgnoreRule(_Strict):
    """Never report ``package`` (``ecosystem:name``), optionally only in one repo.

    The ecosystem is matched case-insensitively and stored in its canonical spelling.
    """

    package: str
    repo: str | None = None

    @field_validator("package")
    @classmethod
    def _canonical_ecosystem(cls, value: str) -> str:
        raw_ecosystem, _, raw_name = value.partition(":")
        name = raw_name.strip()
        if not raw_ecosystem.strip() or not name:
            raise ValueError(_IGNORE_FORMAT)
        ecosystem = _IGNORABLE_ECOSYSTEMS.get(raw_ecosystem.strip().lower())
        if ecosystem is None:
            raise ValueError(f"unknown ecosystem {raw_ecosystem.strip()!r}; {_IGNORE_FORMAT}")
        return f"{ecosystem}:{name}"

    def matches(self, ecosystem: str, name: str, repo: str) -> bool:
        rule_ecosystem, _, rule_name = self.package.partition(":")
        return (
            rule_ecosystem == ecosystem
            and normalise_name(ecosystem, rule_name) == normalise_name(ecosystem, name)
            and (self.repo is None or self.repo == repo)
        )


class Policy(_Strict):
    active_days: int = Field(default=30, ge=0)
    stale_ref_days: int = Field(default=30, ge=0)
    eol_warn_days: int = Field(default=90, ge=0)
    activity: Literal["auto", "full", "active-only"] = "auto"
    """``auto`` decides from the last commit; ``full`` and ``active-only`` force a mode."""
    cve: CveThresholds = CveThresholds()
    bumps: BumpReporting = BumpReporting()
    ignore: list[IgnoreRule] = []


class ActivityMode(StrEnum):
    ACTIVE = "active"
    """Recently committed to: security, EOL and drift findings only."""
    DORMANT = "dormant"
    """Everything, bumps included."""


def activity_mode(policy: Policy, last_commit_at: datetime, *, now: datetime) -> ActivityMode:
    if policy.activity == "full":
        return ActivityMode.DORMANT
    if policy.activity == "active-only":
        return ActivityMode.ACTIVE
    recent = now - last_commit_at < timedelta(days=policy.active_days)
    return ActivityMode.ACTIVE if recent else ActivityMode.DORMANT


def is_ignored(policy: Policy, ecosystem: str, name: str, *, repo: str) -> bool:
    return any(rule.matches(ecosystem, name, repo) for rule in policy.ignore)


def effective_policy(settings: "Settings", identity: str) -> Policy:
    """The policy for one repo. Global only in v1; overrides arrive with the UI (M4)."""
    del identity
    return settings.policy
