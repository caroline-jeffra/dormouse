"""Settings: YAML file plus ``DORMOUSE_*`` environment variables (env wins).

Secrets are never read from YAML: unknown YAML keys are rejected, so a token pasted into the
file fails loudly instead of being silently ignored.
"""

import os
from dataclasses import dataclass
from datetime import timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from dormouse.policy import Policy

DEFAULT_EXCLUDE_DIRS = [
    "node_modules",
    "vendor",
    ".venv",
    "venv",
    "__pycache__",
    ".git",
    "dist",
    "build",
]

DEFAULT_MAX_TREE_PATHS = 200_000
DEFAULT_MAX_READ_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_BLOB_BYTES = 5 * 1024 * 1024


DEFAULT_CHECK_WORKERS = 8
DEFAULT_CHECK_CACHE_TTL = timedelta(hours=6)
DEFAULT_CHECK_TIMEOUT = 30.0
PROJECT_URL = "https://github.com/caroline-jeffra/dormouse"


def _default_user_agent() -> str:
    try:
        package_version = version("dormouse")
    except PackageNotFoundError:  # pragma: no cover - only when run from an uninstalled tree
        package_version = "unknown"
    return f"dormouse/{package_version} (+{PROJECT_URL})"


def _default_scan_workers() -> int:
    return min(8, os.cpu_count() or 4)


@dataclass(frozen=True)
class Limits:
    """Hard per-repo resource limits; exceeding one fails that repo's scan."""

    max_tree_paths: int = DEFAULT_MAX_TREE_PATHS
    max_read_bytes: int = DEFAULT_MAX_READ_BYTES
    max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES


class Mount(BaseModel):
    """A host directory visible inside the container at ``container_path``."""

    host_path: Path
    container_path: Path


def _default_data_dir() -> Path:
    return Path.home() / ".local" / "share" / "dormouse"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DORMOUSE_", extra="forbid")

    data_dir: Path = Field(default_factory=_default_data_dir)
    mounts: list[Mount] = []
    exclude_dirs: list[str] = list(DEFAULT_EXCLUDE_DIRS)
    # Threads used for per-repo git and parsing work; 1 is sequential. Database writes stay
    # on the calling thread either way.
    scan_workers: int = Field(default_factory=_default_scan_workers, ge=1)
    # Hard per-repo limits: a repo that exceeds one fails its scan instead of being truncated.
    max_tree_paths: int = Field(default=DEFAULT_MAX_TREE_PATHS, gt=0)
    max_read_bytes: int = Field(default=DEFAULT_MAX_READ_BYTES, gt=0)
    max_blob_bytes: int = Field(default=DEFAULT_MAX_BLOB_BYTES, gt=0)
    # `dormouse check`: lookup threads, HTTP cache freshness, per-request timeout (seconds) and
    # the User-Agent sent to registries (no contact email: it would leak to every registry).
    check_workers: int = Field(default=DEFAULT_CHECK_WORKERS, ge=1)
    check_cache_ttl: timedelta = Field(default=DEFAULT_CHECK_CACHE_TTL, gt=timedelta(0))
    check_timeout: float = Field(default=DEFAULT_CHECK_TIMEOUT, gt=0)
    check_user_agent: str = Field(default_factory=_default_user_agent, min_length=1)
    # What gets reported: activity mode, CVE thresholds, bump reporting, ignore rules.
    policy: Policy = Policy()

    @property
    def limits(self) -> Limits:
        return Limits(self.max_tree_paths, self.max_read_bytes, self.max_blob_bytes)

    @property
    def http_cache_dir(self) -> Path:
        return self.data_dir / "http-cache"

    @field_validator("check_cache_ttl", mode="before")
    @classmethod
    def _seconds_string(cls, value: object) -> object:
        # Environment values are strings; let "3600" mean seconds as it does in YAML.
        if isinstance(value, str) and value.strip().isdigit():
            return int(value)
        return value

    @field_validator("data_dir")
    @classmethod
    def _expand_user(cls, value: Path) -> Path:
        return value.expanduser()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        del dotenv_settings, file_secret_settings
        return (init_settings, env_settings, YamlConfigSettingsSource(settings_cls))


def load_settings(config_path: Path | None) -> Settings:
    """Load settings from ``config_path`` (or ``$DORMOUSE_CONFIG``) and the environment."""
    if config_path is None and os.environ.get("DORMOUSE_CONFIG"):
        config_path = Path(os.environ["DORMOUSE_CONFIG"])
    if config_path is not None and not config_path.is_file():
        raise FileNotFoundError(config_path)

    class _Loaded(Settings):
        model_config = SettingsConfigDict(
            env_prefix="DORMOUSE_",
            extra="forbid",
            yaml_file=config_path,
        )

    return _Loaded()
