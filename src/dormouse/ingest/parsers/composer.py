"""Composer (``composer.json`` + ``composer.lock``) parser. Pure; raw constraint strings only."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from dormouse.contract.snapshot import (
    ECOSYSTEM_PACKAGIST,
    ECOSYSTEM_RUNTIME,
    Kind,
    Manifest,
    OriginKind,
    Pin,
    Role,
    Scope,
    SnapshotWarning,
    Usage,
)
from dormouse.ingest.parsers.base import ParseResult

PACKAGIST_HOST = "packagist.org"


def _dir(path: str) -> str:
    return path.rpartition("/")[0]


def _join(directory: str, name: str) -> str:
    return f"{directory}/{name}" if directory else name


def _load(
    path: str, data: bytes, warnings: list[SnapshotWarning], *, expect: str
) -> dict[str, Any] | None:
    try:
        parsed = json.loads(data)
    except ValueError:
        warnings.append(SnapshotWarning(code="invalid-json", path=path, message="not valid JSON"))
        return None
    if not isinstance(parsed, dict):
        warnings.append(
            SnapshotWarning(
                code="unexpected-structure", path=path, message=f"{expect} root is not an object"
            )
        )
        return None
    return parsed


def _str_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, str)}


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _is_package_name(name: str) -> bool:
    return "/" in name


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _branch_ref(version: str) -> str | None:
    """The branch a Composer version string points at, if it is a branch version."""
    version = version.split(" as ", maxsplit=1)[0].strip()
    if version.startswith("dev-"):
        return version.removeprefix("dev-").split("#")[0].split("@")[0]
    if version.endswith("-dev"):
        return version.removesuffix("-dev")
    return None


def _base(url: str) -> str:
    return f"{urlsplit(url).scheme}://{_host(url)}"


def _origin(
    locked: Mapping[str, Any], composer_repo_hosts: set[str]
) -> tuple[str | None, OriginKind]:
    dist = _dict(locked.get("dist"))
    dist_url = str(dist.get("url") or "")
    source_url = str(_dict(locked.get("source")).get("url") or "")
    notification = str(locked.get("notification-url") or "")
    if dist.get("type") == "path":
        return dist_url, OriginKind.PATH
    declared = next(
        (u for u in (dist_url, source_url, notification) if _host(u) in composer_repo_hosts), None
    )
    if declared:
        return _base(declared), OriginKind.CUSTOM_REGISTRY
    if notification:
        kind = (
            OriginKind.REGISTRY
            if _host(notification) == PACKAGIST_HOST
            else OriginKind.CUSTOM_REGISTRY
        )
        return _base(notification), kind
    if source_url:
        return source_url, OriginKind.VCS
    if dist_url:
        # An archive-only package (e.g. from a mirror of a third-party catalogue).
        return _base(dist_url), OriginKind.CUSTOM_REGISTRY
    return None, OriginKind.UNKNOWN


@dataclass(frozen=True)
class _Project:
    manifest_path: str
    lock_path: str
    source_kind: str
    declared: Mapping[str, tuple[str, Scope]]
    composer_hosts: set[str]


class ComposerParser:
    filenames = ("composer.json", "composer.lock")

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        result = ParseResult()
        directories = sorted(
            {_dir(p) for p in files if p.rsplit("/", 1)[-1] in self.filenames},
        )
        for directory in directories:
            self._parse_project(directory, files, result)
        return result

    def _parse_project(
        self, directory: str, files: Mapping[str, bytes], result: ParseResult
    ) -> None:
        json_path = _join(directory, "composer.json")
        lock_path = _join(directory, "composer.lock")
        manifest = (
            _load(json_path, files[json_path], result.warnings, expect="composer.json")
            if json_path in files
            else None
        )
        lock = (
            _load(lock_path, files[lock_path], result.warnings, expect="composer.lock")
            if lock_path in files
            else None
        )
        if manifest is None and lock is None:
            return
        manifest_path = json_path if manifest is not None else lock_path
        source_kind = "composer.json" if manifest is not None else "composer.lock"
        lock_ref = lock_path if lock is not None else None
        result.manifests.append(
            Manifest(
                path=manifest_path,
                kind="composer",
                blob_sha="",
                lockfile_path=lock_ref,
            )
        )

        declared: dict[str, tuple[str, Scope]] = {}
        if manifest is not None:
            self._runtime_usages(manifest, manifest_path, result)
            for section, scope in (("require", Scope.RUNTIME), ("require-dev", Scope.DEV)):
                for name, constraint in _str_map(manifest.get(section)).items():
                    lowered = name.lower()
                    if _is_package_name(lowered):
                        declared[lowered] = (constraint, scope)
        repos = manifest.get("repositories") if manifest is not None else None
        repo_entries = repos.values() if isinstance(repos, dict) else (repos or [])
        composer_hosts = {
            _host(str(r.get("url") or ""))
            for r in repo_entries
            if isinstance(r, dict) and r.get("type") == "composer"
        } - {"", PACKAGIST_HOST}

        project = _Project(manifest_path, lock_path, source_kind, declared, composer_hosts)
        locked_names: set[str] = set()
        if lock is not None:
            for section, scope in (("packages", Scope.RUNTIME), ("packages-dev", Scope.DEV)):
                entries = lock.get(section)
                for entry in entries if isinstance(entries, list) else []:
                    usage = self._locked_usage(entry, scope, project)
                    if usage is not None and usage.name not in locked_names:
                        locked_names.add(usage.name)
                        result.usages.append(usage)
        for name, (constraint, scope) in declared.items():
            if name in locked_names:
                continue
            branch = _branch_ref(constraint)
            result.usages.append(
                Usage(
                    ecosystem=ECOSYSTEM_PACKAGIST,
                    name=name,
                    kind=Kind.PACKAGE,
                    source_kind=source_kind,
                    constraint=constraint,
                    manifest_path=manifest_path,
                    lockfile_path=lock_ref,
                    direct=True,
                    scope=scope,
                    pin=Pin.BRANCH if branch else None,
                    pin_ref=branch,
                )
            )

    def _locked_usage(self, entry: object, scope: Scope, project: _Project) -> Usage | None:
        if not isinstance(entry, dict):
            return None
        name, raw_version = entry.get("name"), entry.get("version")
        if not isinstance(name, str) or not isinstance(raw_version, str):
            return None
        name = name.lower()
        origin, origin_kind = _origin(entry, project.composer_hosts)
        branch = _branch_ref(raw_version)
        declared = project.declared
        direct = name in declared
        return Usage(
            ecosystem=ECOSYSTEM_PACKAGIST,
            name=name,
            kind=Kind.PACKAGE,
            source_kind=project.source_kind,
            version=raw_version.removeprefix("v") if branch is None else raw_version,
            version_raw=raw_version,
            constraint=declared[name][0] if direct else None,
            locked=True,
            manifest_path=project.manifest_path,
            lockfile_path=project.lock_path,
            direct=direct,
            scope=scope,
            origin=origin,
            origin_kind=origin_kind,
            pin=Pin.BRANCH if branch else None,
            pin_ref=branch,
        )

    def _runtime_usages(
        self, manifest: Mapping[str, Any], manifest_path: str, result: ParseResult
    ) -> None:
        php = _str_map(manifest.get("require")).get("php")
        if php is not None:
            result.usages.append(
                Usage(
                    ecosystem=ECOSYSTEM_RUNTIME,
                    name="php",
                    kind=Kind.RUNTIME,
                    role=Role.CONSTRAINT,
                    product="php",
                    source_kind="composer.json",
                    constraint=php,
                    manifest_path=manifest_path,
                )
            )
        platform = _str_map(_dict(_dict(manifest.get("config")).get("platform")))
        if "php" in platform:
            result.usages.append(
                Usage(
                    ecosystem=ECOSYSTEM_RUNTIME,
                    name="php",
                    kind=Kind.RUNTIME,
                    role=Role.CONCRETE,
                    product="php",
                    source_kind="composer.json",
                    version=platform["php"],
                    version_raw=platform["php"],
                    manifest_path=manifest_path,
                )
            )
