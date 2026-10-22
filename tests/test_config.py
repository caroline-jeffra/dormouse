from pathlib import Path

import pytest
from pydantic import ValidationError

from dormouse.config import Mount, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("DORMOUSE_DATA_DIR", "DORMOUSE_EXCLUDE_DIRS", "DORMOUSE_CONFIG"):
        monkeypatch.delenv(key, raising=False)


def test_defaults_without_a_config_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = load_settings(None)
    assert settings.data_dir == tmp_path / ".local" / "share" / "dormouse"
    assert settings.mounts == []
    assert "node_modules" in settings.exclude_dirs
    assert "vendor" in settings.exclude_dirs


def test_yaml_file_is_loaded(tmp_path: Path) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text(
        "data_dir: /srv/dormouse\n"
        "mounts:\n"
        "  - host_path: /Users/me/code\n"
        "    container_path: /repos\n"
        "exclude_dirs: [build]\n"
    )
    settings = load_settings(cfg)
    assert settings.data_dir == Path("/srv/dormouse")
    assert settings.mounts == [
        Mount(host_path=Path("/Users/me/code"), container_path=Path("/repos"))
    ]
    assert settings.exclude_dirs == ["build"]


def test_env_overrides_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("data_dir: /from/yaml\n")
    monkeypatch.setenv("DORMOUSE_DATA_DIR", "/from/env")
    assert load_settings(cfg).data_dir == Path("/from/env")


def test_config_path_can_come_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "x.yml"
    cfg.write_text("data_dir: /from/yaml\n")
    monkeypatch.setenv("DORMOUSE_CONFIG", str(cfg))
    assert load_settings(None).data_dir == Path("/from/yaml")


def test_missing_explicit_config_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(tmp_path / "nope.yml")


def test_secret_like_keys_in_yaml_are_rejected(tmp_path: Path) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("gitlab_token: abc\n")
    with pytest.raises(ValidationError):
        load_settings(cfg)


def test_tilde_in_data_dir_is_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("data_dir: ~/dm\n")
    assert load_settings(cfg).data_dir == tmp_path / "dm"
