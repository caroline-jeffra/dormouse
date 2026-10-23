from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from dormouse.check.models import PackageState, Severity, TargetStatus
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.contract.snapshot import (
    Manifest,
    OriginKind,
    Producer,
    RefRung,
    RepoInfo,
    Snapshot,
    SnapshotWarning,
)
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.findings import FindingStore, SuppressionKind
from dormouse.db.snapshots import SnapshotStore
from dormouse.diff.model import Candidate, DiffResult, FindingType
from dormouse.report import Reporter
from tests.fake_state import REPO, T0, image, package, runtime

NOW = T0 + timedelta(days=200)


def _eol(key: str, severity: Severity, **details: object) -> Candidate:
    base = {
        "product": "php",
        "kind": "runtime",
        "past_eol": True,
        "range": False,
        "checked_version": "8.1",
    }
    return Candidate(
        type=FindingType.EOL, key=key, severity=severity, name="php", details={**base, **details}
    )


FINDINGS = [
    Candidate(
        type=FindingType.VULN,
        key="npm|axios",
        severity=Severity.HIGH,
        ecosystem="npm",
        name="axios",
        details={
            "versions": ["0.21.1"],
            "advisories": [{"id": "GHSA-1", "severity": "high"}],
            "fix": {"0.21.1": "0.21.2"},
            "dev_only": False,
        },
    ),
    Candidate(
        type=FindingType.VULN,
        key="npm|lodash",
        severity=Severity.MODERATE,
        ecosystem="npm",
        name="lodash",
        details={
            "versions": ["4.17.0"],
            "advisories": [{"id": "GHSA-2", "severity": "moderate"}],
            "fix": {"4.17.0": None},
            "dev_only": True,
        },
    ),
    _eol(
        "php|runtime|Dockerfile|Dockerfile|concrete",
        Severity.HIGH,
        cycle="8.1",
        eol_from="2025-12-31",
        declared="8.1",
        source="Dockerfile",
        manifest="Dockerfile",
    ),
    _eol(
        "php|runtime|composer.json|composer.json|range",
        Severity.MODERATE,
        cycle="7.4",
        eol_from="2022-11-28",
        declared="^7.4",
        source="composer.json",
        manifest="composer.json",
        range=True,
    ),
    Candidate(
        type=FindingType.RUNTIME_DRIFT,
        key="php",
        severity=Severity.MODERATE,
        name="php",
        details={
            "product": "php",
            "versions": ["8.1", "8.2"],
            "sources": [
                {"source": "Dockerfile", "manifest": "Dockerfile", "version": "8.1"},
                {"source": ".gitlab-ci.yml", "manifest": ".gitlab-ci.yml", "version": "8.2"},
            ],
        },
    ),
    Candidate(
        type=FindingType.BUMP_CONSTRAINT,
        key="npm|vue|package.json",
        severity=Severity.LOW,
        ecosystem="npm",
        name="vue",
        details={
            "current": "2.7.0",
            "latest": "3.5.0",
            "level": "major",
            "majors_behind": 1,
            "constraint": "^2.6.0",
            "manifest": "package.json",
            "link": "https://github.com/vuejs/core",
        },
    ),
    Candidate(
        type=FindingType.BUMP_LOCKFILE,
        key="package-lock.json",
        severity=Severity.LOW,
        details={"count": 9, "command": "npm update", "lockfile": "package-lock.json"},
    ),
    Candidate(
        type=FindingType.UNPINNED,
        key="redis|compose.yml",
        severity=Severity.LOW,
        name="redis",
        details={"image": "redis", "tag": None, "manifest": "compose.yml"},
    ),
    Candidate(
        type=FindingType.VULN,
        key="npm|snoozed",
        severity=Severity.CRITICAL,
        ecosystem="npm",
        name="snoozed",
        details={"versions": ["1.0.0"], "advisories": [], "fix": {}, "dev_only": False},
    ),
]


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=T0)
    catalog.track(REPO, category="work", now=T0)
    usages = [
        package("axios", "0.21.1"),
        package("vue", "2.7.0", constraint="^2.6.0"),
        package("acme/sdk", "1.0.0", ecosystem="Packagist", origin=OriginKind.VCS),
        package("gone", "1.0.0"),
        runtime("php", version="8.1", source_kind="Dockerfile", manifest="Dockerfile"),
        image("redis", None, manifest="compose.yml"),
    ]
    SnapshotStore(engine).save(
        Snapshot(
            producer=Producer(name="dormouse", version="0.1.0"),
            repo=RepoInfo(
                identity=REPO, remote_url=None, ref_name="origin/main", ref_rung=RefRung.ORIGIN_HEAD
            ),
            sha="0123456789abcdef" * 2 + "01234567",
            last_commit_at=T0,
            last_fetch_at=T0,
            scanned_at=NOW,
            manifests=[Manifest(path="package.json", kind="npm", blob_sha="b")],
            usages=usages,
            warnings=[
                SnapshotWarning(code="invalid-json", path="sub/package.json", message="bad JSON")
            ],
        ),
        now=NOW,
    )
    states = StateStore(engine)
    for name in ("axios", "vue"):
        states.save_package(
            PackageState(ecosystem="npm", name=name, status=TargetStatus.OK, checked_at=NOW)
        )
    states.save_package(
        PackageState(ecosystem="npm", name="gone", status=TargetStatus.UNRESOLVABLE, checked_at=NOW)
    )
    findings = FindingStore(engine)
    findings.apply(REPO, DiffResult(produced=FINDINGS), now=NOW)
    snoozed = next(f for f in findings.findings(now=NOW) if f.name == "snoozed")
    findings.suppress(snoozed.id, SuppressionKind.SNOOZE, now=NOW, days=30)
    return engine


EXPECTED = """\
== gitlab.example.com/example-org/app [work] dormant
  as of last fetch: 2026-06-01 ⚠ stale
  ref origin/main @ 0123456789, last commit 2026-06-01
  Security:
    HIGH     axios 0.21.1 -> 0.21.2: 1 advisory (1 high)
    MODERATE lodash 4.17.0 (no fix yet): 1 advisory (1 moderate) [dev only]
  End of life and drift:
    HIGH     php 8.1 EOL since 2025-12-31: 8.1 in Dockerfile (Dockerfile); also composer.json ^7.4
    MODERATE php differs across sources: Dockerfile 8.1, .gitlab-ci.yml 8.2
  Outdated:
    1 constraint bump; top 1:
      vue 2.7.0 -> 3.5.0 (major, 1 major behind); constraint ^2.6.0 in package.json \
<https://github.com/vuejs/core>
    9 outdated via `npm update` (package-lock.json)
  Images:
    LOW      redis:(no tag) in compose.yml
  Coverage: checked 4, internal 1, unresolvable 1
  Warnings:
    [invalid-json] sub/package.json: bad JSON
"""


def test_report_golden(engine: Engine) -> None:
    assert Reporter(engine, Settings()).report(REPO, now=NOW) == EXPECTED


def test_unscanned_and_untracked(engine: Engine, tmp_path: Path) -> None:
    other = open_engine(tmp_path / "other.db")
    assert Reporter(other, Settings()).report(None, now=NOW) == "(no tracked repos)\n"
    Catalog(other).record_discovery(
        "/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=T0
    )
    text = Reporter(other, Settings()).report(REPO, now=NOW)
    assert text == f"== {REPO} [-]\n  (not scanned yet)\n"


def test_an_unsafe_stored_link_is_not_printed(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=T0)
    catalog.track(REPO, category="work", now=T0)
    SnapshotStore(engine).save(
        Snapshot(
            producer=Producer(name="dormouse", version="0.1.0"),
            repo=RepoInfo(
                identity=REPO, remote_url=None, ref_name="origin/main", ref_rung=RefRung.ORIGIN_HEAD
            ),
            sha="0" * 40,
            last_commit_at=T0,
            last_fetch_at=T0,
            scanned_at=NOW,
            manifests=[],
            usages=[],
        ),
        now=NOW,
    )
    bump = next(c for c in FINDINGS if c.type == FindingType.BUMP_CONSTRAINT)
    stored = Candidate(
        type=bump.type,
        key=bump.key,
        severity=bump.severity,
        ecosystem=bump.ecosystem,
        name=bump.name,
        details={**bump.details, "link": "javascript:alert(1)"},
    )
    FindingStore(engine).apply(REPO, DiffResult(produced=[stored]), now=NOW)
    text = Reporter(engine, Settings()).report(REPO, now=NOW)
    assert "vue 2.7.0 -> 3.5.0" in text
    assert "javascript" not in text
