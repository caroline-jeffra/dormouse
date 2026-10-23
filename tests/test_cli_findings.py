from pathlib import Path

import pytest
from sqlalchemy import Engine
from typer.testing import CliRunner

from dormouse.check.models import Severity
from dormouse.cli import app
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.findings import FindingStore
from dormouse.diff.model import Candidate, DiffResult, FindingType
from dormouse.render import describe
from tests.fake_state import REPO, T0

runner = CliRunner()

VULN = Candidate(
    type=FindingType.VULN,
    key="npm|axios",
    severity=Severity.HIGH,
    ecosystem="npm",
    name="axios",
    material=frozenset({"GHSA-1"}),
    details={
        "versions": ["0.21.1"],
        "advisories": [
            {"id": "GHSA-1", "severity": "high"},
            {"id": "GHSA-2", "severity": "moderate"},
            {"id": "GHSA-3", "severity": "moderate"},
        ],
        "fix": {"0.21.1": "0.21.4"},
        "dev_only": False,
    },
)
BUMP = Candidate(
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
    },
)
LOCKFILE = Candidate(
    type=FindingType.BUMP_LOCKFILE,
    key="composer.lock",
    severity=Severity.LOW,
    details={"count": 14, "command": "composer update", "lockfile": "composer.lock"},
)


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engine:
    data = tmp_path / "data"
    monkeypatch.setenv("DORMOUSE_DATA_DIR", str(data))
    monkeypatch.delenv("DORMOUSE_CONFIG", raising=False)
    engine = open_engine(data / "dormouse.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=T0)
    catalog.track(REPO, category="work", now=T0)
    FindingStore(engine).apply(REPO, DiffResult(produced=[VULN, BUMP, LOCKFILE]), now=T0)
    return engine


def test_describe_reads_like_the_spec(engine: Engine) -> None:
    lines = {f.type: describe(f) for f in FindingStore(engine).findings(now=T0)}
    assert lines["vuln"] == "axios 0.21.1 -> 0.21.4: 3 advisories (1 high, 2 moderate)"
    assert lines["bump-constraint"] == (
        "vue 2.7.0 -> 3.5.0 (major, 1 major behind); constraint ^2.6.0 in package.json"
    )
    assert lines["bump-lockfile"] == "14 outdated via `composer update` (composer.lock)"


def test_findings_lists_open_findings_with_ids(engine: Engine) -> None:
    result = runner.invoke(app, ["findings"])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("#1\thigh\tvuln\tgitlab.example.com/example-org/app\taxios")


def test_snooze_ignore_and_unsuppress_round_trip(engine: Engine) -> None:
    assert runner.invoke(app, ["snooze", "1", "30"]).exit_code == 0
    assert runner.invoke(app, ["ignore", "package", "2"]).exit_code == 0
    shown = runner.invoke(app, ["findings"]).stdout
    assert "#1\t" not in shown
    assert "#2\t" not in shown
    hidden = runner.invoke(app, ["findings", "--suppressed"]).stdout.splitlines()
    assert [line.split("\t")[0] for line in hidden] == ["#1", "#2"]
    assert "[snooze until" in hidden[0]
    assert "[ignore-package]" in hidden[1]
    result = runner.invoke(app, ["unsuppress", "1"])
    assert result.stdout.strip() == "removed 1 suppression(s) from #1"
    assert "#1\t" in runner.invoke(app, ["findings"]).stdout


def test_suppression_errors_are_clean(engine: Engine) -> None:
    result = runner.invoke(app, ["ignore", "package", "3"])
    assert result.exit_code == 1
    assert "not about one package" in result.stderr
    assert runner.invoke(app, ["snooze", "99", "30"]).exit_code == 1
    assert runner.invoke(app, ["unsuppress", "99"]).exit_code == 1
    assert runner.invoke(app, ["ignore", "version", "1"]).exit_code == 0


def test_findings_can_filter_by_repo_and_include_resolved(engine: Engine) -> None:
    FindingStore(engine).apply(REPO, DiffResult(produced=[VULN]), now=T0)
    assert len(runner.invoke(app, ["findings", "--repo", REPO]).stdout.splitlines()) == 1
    everything = runner.invoke(app, ["findings", "--all"]).stdout
    assert "resolved" in everything
    assert runner.invoke(app, ["findings", "--repo", "nope"]).exit_code == 1


def test_untracked_repos_are_listed_only_when_named(engine: Engine) -> None:
    Catalog(engine).untrack(REPO)
    assert runner.invoke(app, ["findings"]).output == "(no findings)\n"
    named = runner.invoke(app, ["findings", "--repo", REPO]).output.splitlines()
    assert len(named) == 3
    assert all(line.endswith("[untracked]") for line in named)
