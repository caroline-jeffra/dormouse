from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from dormouse import gitio
from dormouse.cli import app
from dormouse.config import Settings
from dormouse.db.engine import open_engine
from dormouse.gitio import GitRepo, GitTooOldError
from dormouse.services import discover, scan_tracked

runner = CliRunner()


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    gitio.git_version.cache_clear()
    yield
    gitio.git_version.cache_clear()


def _fake(monkeypatch: pytest.MonkeyPatch, output: str) -> None:
    monkeypatch.setattr(gitio, "_read_version_output", lambda: output)


@pytest.mark.parametrize(
    ("output", "parsed"),
    [
        ("git version 2.54.0 (Apple Git-157)", (2, 54, 0)),
        ("git version 2.44.0.windows.1", (2, 44, 0)),
        ("git version 2.45.2", (2, 45, 2)),
        ("git version 3.0", (3, 0, 0)),
    ],
)
def test_version_parsing(
    monkeypatch: pytest.MonkeyPatch, output: str, parsed: tuple[int, int, int]
) -> None:
    _fake(monkeypatch, output)
    assert gitio.git_version() == parsed


@pytest.mark.parametrize("output", ["git version 2.43.5", "git version 1.9.0", "git version 2.30"])
def test_old_git_is_refused(monkeypatch: pytest.MonkeyPatch, output: str) -> None:
    _fake(monkeypatch, output)
    with pytest.raises(GitTooOldError, match=r"2\.44") as info:
        gitio.require_git_version()
    assert output.removeprefix("git version ") in str(info.value)


@pytest.mark.parametrize("output", ["git version 2.44.0", "git version 2.54.1 (Apple Git-1)"])
def test_new_enough_git_passes(monkeypatch: pytest.MonkeyPatch, output: str) -> None:
    _fake(monkeypatch, output)
    gitio.require_git_version()


@pytest.mark.parametrize("output", ["", "not git at all", "git version banana"])
def test_unparseable_version_is_an_error(monkeypatch: pytest.MonkeyPatch, output: str) -> None:
    _fake(monkeypatch, output)
    with pytest.raises(GitTooOldError, match="unparseable"):
        gitio.require_git_version()


def test_version_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def read() -> str:
        calls.append(1)
        return "git version 2.50.0"

    monkeypatch.setattr(gitio, "_read_version_output", read)
    gitio.git_version()
    gitio.git_version()
    assert len(calls) == 1


def test_git_repo_construction_checks_the_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake(monkeypatch, "git version 2.30.0")
    with pytest.raises(GitTooOldError):
        GitRepo(tmp_path)


def test_services_refuse_before_touching_any_repo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake(monkeypatch, "git version 2.30.0")
    engine = open_engine(tmp_path / "d.db")
    settings = Settings(data_dir=tmp_path)
    with pytest.raises(GitTooOldError):
        discover(str(tmp_path), settings=settings, engine=engine)
    with pytest.raises(GitTooOldError):
        scan_tracked(settings=settings, engine=engine)


@pytest.mark.parametrize("args", [["repos", "discover", "."], ["scan"]])
def test_cli_reports_old_git_and_exits_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args: list[str]
) -> None:
    monkeypatch.setenv("DORMOUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DORMOUSE_CONFIG", raising=False)
    _fake(monkeypatch, "git version 2.30.0")
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert "2.30.0" in result.output
    assert "2.44" in result.output
