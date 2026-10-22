from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from dormouse.cli import app
from tests.conftest import commit_files, fake_origin

MakeRepo = Callable[..., Path]
runner = CliRunner()


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DORMOUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DORMOUSE_CONFIG", raising=False)


@pytest.fixture
def code_root(tmp_path: Path, init_repo: MakeRepo) -> Path:
    root = tmp_path / "code"
    root.mkdir()
    for name in ("alpha", "beta"):
        repo = init_repo(name)
        commit_files(repo, {"README.md": "x"})
        fake_origin(repo, url=f"git@gitlab.example.com:example-org/{name}.git")
        repo.rename(root / name)
    return root


def test_version_flag_prints_package_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == version("dormouse")


def test_discover_adds_untracked_repos(code_root: Path) -> None:
    result = runner.invoke(app, ["repos", "discover", str(code_root)])
    assert result.exit_code == 0, result.output
    assert "found 2 repos" in result.stdout
    listing = runner.invoke(app, ["repos", "list"]).stdout
    assert "gitlab.example.com/example-org/alpha\tuntracked\t-\t" in listing
    assert "gitlab.example.com/example-org/beta\tuntracked" in listing


def test_track_by_identity_and_by_path_then_filter(code_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(code_root)])
    ok = runner.invoke(
        app,
        ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "active"],
    )
    assert ok.exit_code == 0, ok.output
    runner.invoke(app, ["repos", "track", str(code_root / "beta"), "--category", "dormant"])
    tracked = runner.invoke(app, ["repos", "list", "--tracked"]).stdout
    assert "alpha\ttracked\tactive" in tracked
    assert "beta\ttracked\tdormant" in tracked
    runner.invoke(app, ["repos", "untrack", "gitlab.example.com/example-org/beta"])
    assert "beta" not in runner.invoke(app, ["repos", "list", "--tracked"]).stdout
    assert "beta\tuntracked\tdormant" in runner.invoke(app, ["repos", "list", "--untracked"]).stdout


def test_categories_list_shows_counts(code_root: Path) -> None:
    assert "(no categories)" in runner.invoke(app, ["categories", "list"]).stdout
    runner.invoke(app, ["repos", "discover", str(code_root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "a"]
    )
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/beta", "--category", "a"])
    assert runner.invoke(app, ["categories", "list"]).stdout.strip() == "a\t2"


def test_tracking_an_unknown_repo_fails_cleanly() -> None:
    result = runner.invoke(app, ["repos", "track", "nope", "--category", "x"])
    assert result.exit_code == 1
    assert "no repo matches" in result.output


def test_tracked_and_untracked_flags_are_exclusive() -> None:
    result = runner.invoke(app, ["repos", "list", "--tracked", "--untracked"])
    assert result.exit_code == 2


def test_missing_config_file_exits_with_an_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--config", str(tmp_path / "nope.yml"), "repos", "list"])
    assert result.exit_code == 2
    assert "config file not found" in result.output


def test_config_file_is_used(
    tmp_path: Path, code_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DORMOUSE_DATA_DIR")
    cfg = tmp_path / "c.yml"
    cfg.write_text(f"data_dir: {tmp_path / 'from-config'}\n")
    runner.invoke(app, ["--config", str(cfg), "repos", "discover", str(code_root)])
    assert (tmp_path / "from-config" / "dormouse.db").is_file()
