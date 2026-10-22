"""Versioned snapshot schema (schema_version 1).

Unstable until the end-to-end run of M1, additive-only after. Readers tolerate unknown enum
values and unknown fields so older consumers survive newer producers.
"""

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, field_validator

from dormouse.contract.identity import redact_embedded_urls, redact_url

SCHEMA_VERSION = 1


class TolerantEnum(StrEnum):
    """A string enum that accepts (and round-trips) values it does not know."""

    @classmethod
    def _missing_(cls, value: object) -> Self:
        if not isinstance(value, str):
            raise ValueError(value)
        member = str.__new__(cls, value)
        member._name_ = value
        member._value_ = value
        return member


class Kind(TolerantEnum):
    PACKAGE = "package"
    RUNTIME = "runtime"
    IMAGE = "image"


class Role(TolerantEnum):
    CONSTRAINT = "constraint"
    CONCRETE = "concrete"
    IMAGE = "image"


class Scope(TolerantEnum):
    RUNTIME = "runtime"
    DEV = "dev"
    OPTIONAL = "optional"
    PEER = "peer"


class OriginKind(TolerantEnum):
    REGISTRY = "registry"
    VCS = "vcs"
    PATH = "path"
    CUSTOM_REGISTRY = "custom-registry"
    UNKNOWN = "unknown"


class Pin(TolerantEnum):
    BRANCH = "branch"
    TAG = "tag"
    COMMIT = "commit"


class RefRung(TolerantEnum):
    ORIGIN_HEAD = "origin-head"
    ORIGIN_BRANCH = "origin-branch"
    LOCAL_BRANCH = "local-branch"
    HEAD = "head"


# Ecosystem strings follow OSV; "docker" and "runtime" are Dormouse's own.
ECOSYSTEM_PACKAGIST = "Packagist"
ECOSYSTEM_NPM = "npm"
ECOSYSTEM_PYPI = "PyPI"
ECOSYSTEM_DOCKER = "docker"
ECOSYSTEM_RUNTIME = "runtime"


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Producer(_Model):
    name: str
    version: str


class RepoInfo(_Model):
    identity: str
    remote_url: str | None
    ref_name: str
    ref_rung: RefRung

    @field_validator("remote_url")
    @classmethod
    def _no_credentials(cls, value: str | None) -> str | None:
        return redact_url(value) if value is not None else None


class Manifest(_Model):
    path: str
    kind: str
    format_version: str | None = None
    blob_sha: str
    lockfile_path: str | None = None


class SnapshotWarning(_Model):
    code: str
    path: str | None = None
    message: str


class Usage(_Model):
    ecosystem: str
    name: str
    alias: str | None = None
    """The name the manifest declares it under, when that differs from ``name`` (npm aliases)."""
    kind: Kind
    role: Role | None = None
    product: str | None = None
    source_kind: str
    version: str | None = None
    version_raw: str | None = None
    constraint: str | None = None
    locked: bool = False
    manifest_path: str
    lockfile_path: str | None = None
    direct: bool = True
    scope: Scope = Scope.RUNTIME
    depth: int | None = None
    origin: str | None = None
    origin_kind: OriginKind | None = None
    pin: Pin | None = None
    pin_ref: str | None = None
    unresolved: bool = False
    raw: str | None = None
    registry: str | None = None
    repository: str | None = None
    tag: str | None = None
    digest: str | None = None

    @field_validator("origin")
    @classmethod
    def _no_credentials_in_origin(cls, value: str | None) -> str | None:
        """Origins are often URLs copied from lockfiles; never let their credentials through."""
        return redact_url(value) if value is not None else None

    @field_validator("constraint", "version_raw", "raw")
    @classmethod
    def _no_credentials_in_text(cls, value: str | None) -> str | None:
        return redact_embedded_urls(value) if value is not None else None

    @property
    def key(self) -> tuple[str, str, str, str, str, str, str]:
        """The identity of a usage: ``(ecosystem, name, manifest, scope, kind, role, version)``.

        ``role`` keeps a runtime constraint (``require.php``) and a concrete platform pin
        (``config.platform.php``) in one manifest apart; ``version`` keeps the several resolved
        versions of one package in a lockfile (nested ``node_modules``) apart.
        """
        return (
            self.ecosystem,
            self.name,
            self.manifest_path,
            str(self.scope),
            str(self.kind),
            str(self.role or ""),
            self.version or "",
        )


class Snapshot(_Model):
    schema_version: int = SCHEMA_VERSION
    producer: Producer
    repo: RepoInfo
    sha: str
    last_commit_at: datetime
    last_fetch_at: datetime | None = None
    scanned_at: datetime
    manifests: list[Manifest] = []
    usages: list[Usage] = []
    warnings: list[SnapshotWarning] = []
