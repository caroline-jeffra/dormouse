"""Package registries: every published version of a package, and its latest stable one.

Only registry-origin packages are ever looked up; internal and custom-registry packages
never reach this module, so their names never leave the machine.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

from packaging.utils import canonicalize_name
from pydantic import BaseModel, ConfigDict, Field

from dormouse.check.models import PackageState, TargetStatus, VersionInfo
from dormouse.contract.snapshot import ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI
from dormouse.http import HttpClient, HttpError, HttpResponse
from dormouse.urls import safe_url
from dormouse.versions import Version, parse_version

PACKAGIST_URL = "https://repo.packagist.org/p2/{}.json"
NPM_URL = "https://registry.npmjs.org/{}"
NPM_ABBREVIATED = "application/vnd.npm.install-v1+json"
PYPI_URL = "https://pypi.org/pypi/{}/json"

_UNSET = "__unset"


class UnsupportedEcosystemError(ValueError):
    """No registry lookup exists for this ecosystem."""


class RegistryShapeError(ValueError):
    """The registry answered, but not in the shape Dormouse expects."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _NpmVersion(_Model):
    deprecated: str | bool | None = None


class _NpmDocument(_Model):
    dist_tags: dict[str, str] = Field(default={}, alias="dist-tags")
    versions: dict[str, _NpmVersion] = {}


class _PypiFile(_Model):
    yanked: bool = False
    upload_time_iso_8601: datetime | None = None


class _PypiInfo(_Model):
    project_urls: dict[str, str] | None = None
    home_page: str | None = None


class _PypiDocument(_Model):
    info: _PypiInfo
    releases: dict[str, list[_PypiFile]] = {}


def normalise_name(ecosystem: str, name: str) -> str:
    """The key a package is stored and looked up under."""
    if ecosystem == ECOSYSTEM_PYPI:
        return canonicalize_name(name)
    if ecosystem == ECOSYSTEM_PACKAGIST:
        return name.lower()
    return name


def fetch_package(client: HttpClient, ecosystem: str, name: str, *, now: datetime) -> PackageState:
    """Look one package up; raises ``HttpError`` or ``RegistryShapeError`` on failure.

    A package the registry does not know (404) is ``unresolvable``, not a failure.
    """
    fetchers: dict[str, Callable[[HttpClient, str], _Found | None]] = {
        ECOSYSTEM_PACKAGIST: _packagist,
        ECOSYSTEM_NPM: _npm,
        ECOSYSTEM_PYPI: _pypi,
    }
    if ecosystem not in fetchers:
        raise UnsupportedEcosystemError(ecosystem)
    key = normalise_name(ecosystem, name)
    try:
        found = fetchers[ecosystem](client, key)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:  # incl. ValidationError
        raise RegistryShapeError(f"{ecosystem} {key}: {type(exc).__name__}: {exc}") from exc
    if found is None:
        return PackageState(
            ecosystem=ecosystem,
            name=key,
            status=TargetStatus.UNRESOLVABLE,
            checked_at=now,
            last_attempt_at=now,
        )
    return PackageState(
        ecosystem=ecosystem,
        name=key,
        status=TargetStatus.OK,
        latest_stable=_latest_stable(ecosystem, found.versions, found.preferred),
        versions=tuple(_sorted(ecosystem, found.versions)),
        repository_url=found.repository_url,
        abandoned=found.abandoned,
        checked_at=now,
        last_attempt_at=now,
    )


@dataclass(frozen=True)
class _Found:
    versions: list[VersionInfo]
    repository_url: str | None = None
    abandoned: bool = False
    preferred: str | None = None
    """The registry's own "latest" pointer, used when it is a stable, installable version."""


def _get(client: HttpClient, url: str, headers: Mapping[str, str] | None = None) -> Any | None:
    """The JSON body, or None for a 404."""
    response: HttpResponse = client.request("GET", url, headers=headers)
    if response.status == 404:
        return None
    if response.status != 200:
        raise HttpError(f"unexpected status {response.status}", url=url, status=response.status)
    return response.json()


def _stable(ecosystem: str, version: str) -> bool:
    parsed = parse_version(ecosystem, version)
    return parsed is not None and not parsed.is_prerelease


def _sorted(ecosystem: str, versions: list[VersionInfo]) -> list[VersionInfo]:
    """Oldest first; versions that do not parse are dropped (they can never be compared)."""
    parsed: list[tuple[Version, VersionInfo]] = []
    for info in versions:
        version = parse_version(ecosystem, info.version)
        if version is not None:
            parsed.append((version, info))
    parsed.sort(key=lambda pair: pair[0])
    return [info for _, info in parsed]


def _latest_stable(
    ecosystem: str, versions: list[VersionInfo], preferred: str | None
) -> str | None:
    usable = {v.version: v for v in versions if v.stable and not v.yanked}
    if preferred in usable:
        return preferred
    ordered = _sorted(ecosystem, list(usable.values()))
    return ordered[-1].version if ordered else None


def expand_minified(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Composer 2's minified p2 format: each entry repeats only what changed from the last."""
    expanded: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for entry in entries:
        current = dict(current)
        for key, value in entry.items():
            if value == _UNSET:
                current.pop(key, None)
            else:
                current[key] = value
        expanded.append(current)
    return expanded


def _packagist(client: HttpClient, name: str) -> _Found | None:
    document = _get(client, PACKAGIST_URL.format(quote(name, safe="/")))
    if document is None:
        return None
    entries = document["packages"][name]
    if not isinstance(entries, list):
        raise TypeError("packagist: packages entry is not a list")
    if document.get("minified") == "composer/2.0":
        entries = expand_minified(entries)
    versions = []
    repository_url = None
    abandoned = False
    for entry in entries:
        # Same form as lockfile usages (the parser strips a leading "v"), so the two compare.
        version = str(entry.get("version", "")).removeprefix("v")
        released = entry.get("time")
        versions.append(
            VersionInfo(
                version=version,
                stable=_stable(ECOSYSTEM_PACKAGIST, version),
                released_at=datetime.fromisoformat(released) if isinstance(released, str) else None,
            )
        )
    if entries:
        newest = entries[0]
        source = newest.get("source")
        if isinstance(source, Mapping) and isinstance(source.get("url"), str):
            repository_url = safe_url(source["url"].removesuffix(".git"))
        abandoned = bool(newest.get("abandoned", False))
    return _Found(versions, repository_url=repository_url, abandoned=abandoned)


def _npm(client: HttpClient, name: str) -> _Found | None:
    raw = _get(client, NPM_URL.format(quote(name, safe="@")), {"Accept": NPM_ABBREVIATED})
    if raw is None:
        return None
    document = _NpmDocument.model_validate(raw)
    versions = [
        VersionInfo(
            version=version,
            stable=_stable(ECOSYSTEM_NPM, version),
            deprecated=bool(meta.deprecated),
        )
        for version, meta in document.versions.items()
    ]
    return _Found(versions, preferred=document.dist_tags.get("latest"))


_SOURCE_KEYS = ("source", "source code", "repository", "code", "github")


def _pypi(client: HttpClient, name: str) -> _Found | None:
    raw = _get(client, PYPI_URL.format(quote(name, safe="")))
    if raw is None:
        return None
    document = _PypiDocument.model_validate(raw)
    versions = []
    for version, files in document.releases.items():
        uploaded = [f.upload_time_iso_8601 for f in files if f.upload_time_iso_8601]
        versions.append(
            VersionInfo(
                version=version,
                stable=_stable(ECOSYSTEM_PYPI, version),
                # A release with no files, or only yanked ones, cannot be installed.
                yanked=not files or all(f.yanked for f in files),
                released_at=min(uploaded) if uploaded else None,
            )
        )
    urls = {k.lower(): v for k, v in (document.info.project_urls or {}).items()}
    candidates = [urls.get(k) for k in _SOURCE_KEYS] + [document.info.home_page]
    repository_url = next((url for c in candidates if (url := safe_url(c))), None)
    return _Found(versions, repository_url=repository_url)
