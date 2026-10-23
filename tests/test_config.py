from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from dormouse.check.models import Severity
from dormouse.config import Limits, Mount, load_settings
from dormouse.notify.kinds import DigestKind


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "DORMOUSE_DATA_DIR",
        "DORMOUSE_EXCLUDE_DIRS",
        "DORMOUSE_CONFIG",
        "DORMOUSE_MAX_TREE_PATHS",
        "DORMOUSE_MAX_READ_BYTES",
        "DORMOUSE_CHECK_WORKERS",
        "DORMOUSE_CHECK_CACHE_TTL",
        "DORMOUSE_CHECK_TIMEOUT",
        "DORMOUSE_CHECK_USER_AGENT",
    ):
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


def test_resource_limit_defaults_yaml_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_settings(None).limits == Limits(200_000, 50 * 1024 * 1024, 5 * 1024 * 1024)
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("max_tree_paths: 10\nmax_blob_bytes: 99\n")
    monkeypatch.setenv("DORMOUSE_MAX_READ_BYTES", "7")
    assert load_settings(cfg).limits == Limits(10, 7, 99)


def test_limits_must_be_positive(tmp_path: Path) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("max_tree_paths: 0\n")
    with pytest.raises(ValidationError):
        load_settings(cfg)


def test_scan_workers_default_is_bounded_and_overridable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("os.cpu_count", lambda: 64)
    assert load_settings(None).scan_workers == 8
    monkeypatch.setattr("os.cpu_count", lambda: 2)
    assert load_settings(None).scan_workers == 2
    monkeypatch.setattr("os.cpu_count", lambda: None)
    assert load_settings(None).scan_workers == 4
    monkeypatch.setenv("DORMOUSE_SCAN_WORKERS", "1")
    assert load_settings(None).scan_workers == 1
    monkeypatch.setenv("DORMOUSE_SCAN_WORKERS", "0")
    with pytest.raises(ValidationError):
        load_settings(None)


def test_check_settings_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = load_settings(None)
    assert settings.check_workers == 8
    assert settings.check_cache_ttl == timedelta(hours=6)
    assert settings.check_timeout == 30.0
    assert settings.check_user_agent == (
        f"dormouse/{version('dormouse')} (+https://github.com/caroline-jeffra/dormouse)"
    )
    assert "@" not in settings.check_user_agent
    assert settings.http_cache_dir == settings.data_dir / "http-cache"


def test_check_settings_from_yaml_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("check_workers: 3\ncheck_cache_ttl: PT2H\ncheck_user_agent: probe/1\n")
    assert load_settings(cfg).check_cache_ttl == timedelta(hours=2)
    monkeypatch.setenv("DORMOUSE_CHECK_TIMEOUT", "5.5")
    monkeypatch.setenv("DORMOUSE_CHECK_CACHE_TTL", "60")
    settings = load_settings(cfg)
    assert settings.check_workers == 3
    assert settings.check_cache_ttl == timedelta(seconds=60)
    assert settings.check_timeout == 5.5
    assert settings.check_user_agent == "probe/1"


@pytest.mark.parametrize(
    "line", ["check_workers: 0", "check_timeout: 0", "check_cache_ttl: -5", "check_cache_ttl: 0"]
)
def test_check_settings_are_validated(tmp_path: Path, line: str) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text(line + "\n")
    with pytest.raises(ValidationError):
        load_settings(cfg)


def test_schedule_server_and_channel_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = load_settings(None)
    assert settings.schedule.timezone == "UTC"
    assert (settings.schedule.check, settings.schedule.digest) == ("0 */6 * * *", "0 8 * * 1")
    assert settings.schedule.immediate_min_severity == Severity.CRITICAL
    assert (settings.schedule.publish_empty, settings.schedule.downtime_hours) == (False, 48)
    assert settings.server.host == "127.0.0.1"
    assert settings.server.port == 8080
    assert settings.server.base_url == "http://localhost:8080"
    assert settings.server.allowed_hosts == ["localhost", "127.0.0.1", "[::1]"]
    [channel] = settings.channels
    assert (channel.type, channel.categories, channel.kinds, channel.min_severity) == (
        "feed",
        None,
        None,
        None,
    )


def test_schedule_server_and_channels_from_yaml(tmp_path: Path) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text(
        "schedule:\n"
        "  timezone: America/New_York\n"
        "  check: '*/30 * * * *'\n"
        "  immediate_min_severity: 'off'\n"
        "  publish_empty: true\n"
        "server:\n"
        "  port: 9090\n"
        "  base_url: http://localhost:9090/\n"
        "channels:\n"
        "  - {type: feed, categories: [work], kinds: [digest, alert], min_severity: high}\n"
    )
    settings = load_settings(cfg)
    assert settings.schedule.zone == ZoneInfo("America/New_York")
    assert settings.schedule.immediate_min_severity == "off"
    assert settings.server.base_url == "http://localhost:9090"
    [channel] = settings.channels
    assert channel.kinds == [DigestKind.DIGEST, DigestKind.ALERT]
    assert channel.min_severity == Severity.HIGH


@pytest.mark.parametrize(
    "yaml",
    [
        "schedule: {check: 'not a cron'}",
        "schedule: {digest: '0 8 * * 1 2026'}",
        "schedule: {digest: '@weekly'}",
        "schedule: {timezone: Mars/Olympus}",
        "schedule: {timezone: '../../etc/passwd'}",
        "schedule: {immediate_min_severity: urgent}",
        "schedule: {downtime_hours: 0}",
        "schedule: {unknown: 1}",
        "server: {port: 0}",
        "server: {port: 70000}",
        "server: {base_url: 'javascript:alert(1)'}",
        "server: {base_url: 'http://u:p@localhost:8080'}",
        "server: {allowed_hosts: []}",
        "channels: [{type: email}]",
        "channels: [{type: feed, kinds: [weekly]}]",
    ],
)
def test_schedule_server_and_channels_are_validated(tmp_path: Path, yaml: str) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text(yaml + "\n")
    with pytest.raises(ValidationError):
        load_settings(cfg)


def test_a_bare_yaml_off_means_off(tmp_path: Path) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text(
        "schedule: {immediate_min_severity: off}\n"
        "policy: {bumps: {constraint: off, lockfile: off}}\n"
    )
    settings = load_settings(cfg)
    assert settings.schedule.immediate_min_severity == "off"
    assert (settings.policy.bumps.constraint, settings.policy.bumps.lockfile) == ("off", "off")


@pytest.mark.parametrize("host", ["localhost:8080", "http://localhost", "::1", "", "a/b"])
def test_allowed_hosts_must_be_bare_names(tmp_path: Path, host: str) -> None:
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text(f"server: {{allowed_hosts: ['{host}']}}\n")
    with pytest.raises(ValidationError, match="bare host names"):
        load_settings(cfg)


def test_mount_host_paths_expand_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = tmp_path / "dormouse.yml"
    cfg.write_text("mounts: [{host_path: ~/code, container_path: /host/code}]\n")
    assert load_settings(cfg).mounts[0].host_path == tmp_path / "code"
