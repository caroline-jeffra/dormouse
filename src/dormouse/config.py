"""Settings: YAML file plus ``DORMOUSE_*`` environment variables (env wins).

Secrets are never read from YAML: unknown YAML keys are rejected, so a token pasted into the
file fails loudly instead of being silently ignored.
"""

import os
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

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
