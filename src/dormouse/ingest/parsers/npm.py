"""npm parser: ``package.json``, ``package-lock.json`` (v2/v3) and ``.nvmrc``. Pure.

``depth`` is the ``node_modules`` nesting level of the resolved package (0 = top level), not the
dependency distance from the project: lockfiles hoist, so distance is not recoverable.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from dormouse.contract.snapshot import (
    ECOSYSTEM_NPM,
    ECOSYSTEM_RUNTIME,
    Kind,
    Manifest,
    OriginKind,
    Role,
    Scope,
    SnapshotWarning,
    Usage,
)
from dormouse.ingest.parsers.base import ParseResult, basename

NPM_REGISTRY_HOST = "registry.npmjs.org"
_SECTIONS = (
    ("dependencies", Scope.RUNTIME),
    ("optionalDependencies", Scope.OPTIONAL),
    ("devDependencies", Scope.DEV),
    ("peerDependencies", Scope.PEER),
)
_NODE_MODULES = "node_modules/"
_VERSION_LIKE = re.compile(r"^\d+(\.\d+){0,2}$")


def _dir(path: str) -> str:
    return path.rpartition("/")[0]


def _join(directory: str, name: str) -> str:
    return f"{directory}/{name}" if directory else name


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _str_map(value: object) -> dict[str, str]:
    return {str(k): v for k, v in _dict(value).items() if isinstance(v, str)}


def _load(path: str, data: bytes, warnings: list[SnapshotWarning]) -> dict[str, Any] | None:
    try:
        parsed = json.loads(data)
    except ValueError:
        warnings.append(SnapshotWarning(code="invalid-json", path=path, message="not valid JSON"))
        return None
    if not isinstance(parsed, dict):
        warnings.append(
            SnapshotWarning(code="unexpected-structure", path=path, message="root is not an object")
        )
        return None
    return parsed


def _relative(directory: str, ancestor: str) -> str | None:
    """``directory`` relative to ``ancestor`` ('' for itself), or None if not inside it."""
    if directory == ancestor:
        return ""
    if not ancestor:
        return directory
    prefix = ancestor + "/"
    return directory[len(prefix) :] if directory.startswith(prefix) else None


def _name_from_key(key: str) -> str:
    return key.rsplit(_NODE_MODULES, 1)[-1]


def _alias_target(spec: str) -> str | None:
    """The real package name of an ``npm:real@range`` (or ``npm:@scope/real``) spec."""
    if not spec.startswith("npm:"):
        return None
    target = spec.removeprefix("npm:")
    name, sep, _range = target.rpartition("@")
    name = name if sep and name else target  # a leading '@' is a scope, not a version separator
    return name or None


def _real_name(declared: str, entry: Mapping[str, Any] | None, spec: str | None) -> str:
    """The package ``declared`` really is: the lock entry's ``name``, else the ``npm:`` spec."""
    if entry is not None:
        name = entry.get("name")
        if isinstance(name, str) and name:
            return name
    return (_alias_target(spec) if spec else None) or declared


def _depth(key: str) -> int:
    return key.count(_NODE_MODULES) - 1


def _origin_from_resolved(entry: Mapping[str, Any]) -> tuple[str | None, OriginKind]:
    resolved = entry.get("resolved")
    if entry.get("link") is True:
        return (resolved if isinstance(resolved, str) else None), OriginKind.PATH
    if not isinstance(resolved, str) or not resolved:
        return None, OriginKind.UNKNOWN
    if resolved.startswith(("git+", "git:", "git@")) or "codeload.github.com" in resolved:
        return resolved, OriginKind.VCS
    if resolved.startswith(("file:", ".", "/")):
        return resolved, OriginKind.PATH
    parts = urlsplit(resolved)
    if not parts.hostname:
        return None, OriginKind.UNKNOWN
    origin = f"{parts.scheme}://{parts.hostname}"
    kind = (
        OriginKind.REGISTRY if parts.hostname == NPM_REGISTRY_HOST else OriginKind.CUSTOM_REGISTRY
    )
    return origin, kind


def _origin_from_constraint(constraint: str) -> tuple[str | None, OriginKind | None]:
    if constraint.startswith(("file:", "link:")):
        return constraint.split(":", 1)[1], OriginKind.PATH
    if constraint.startswith(("git+", "git:", "github:", "gitlab:", "bitbucket:")):
        return constraint, OriginKind.VCS
    return None, None


@dataclass(frozen=True)
class _Lock:
    path: str
    directory: str
    version: int
    packages: dict[str, Any]


@dataclass(frozen=True)
class _Project:
    manifest_path: str
    source_kind: str
    key: str
    lock: _Lock | None


class NpmParser:
    filenames = ("package.json", "package-lock.json", ".nvmrc")

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        result = ParseResult()
        locks = self._load_locks(files, result)
        package_dirs = {_dir(p) for p in files if basename(p) == "package.json"}
        for directory in sorted(package_dirs | set(locks)):
            self._project(directory, files, locks, package_dirs, result)
        for path in sorted(p for p in files if basename(p) == ".nvmrc"):
            self._nvmrc(path, files[path], result)
        return result

    def _load_locks(self, files: Mapping[str, bytes], result: ParseResult) -> dict[str, _Lock]:
        locks: dict[str, _Lock] = {}
        for path in sorted(p for p in files if basename(p) == "package-lock.json"):
            data = _load(path, files[path], result.warnings)
            if data is None:
                continue
            version = data.get("lockfileVersion")
            packages = data.get("packages")
            if not isinstance(version, int) or version < 2 or not isinstance(packages, dict):
                result.warnings.append(
                    SnapshotWarning(
                        code="unsupported-lockfile",
                        path=path,
                        message=f"lockfileVersion {version!r} is not supported (need 2 or 3)",
                    )
                )
                continue
            locks[_dir(path)] = _Lock(path, _dir(path), version, packages)
        return locks

    def _find_lock(self, directory: str, locks: Mapping[str, _Lock]) -> tuple[_Lock, str] | None:
        """The lock covering ``directory``: its own, or an ancestor's that lists it as a member."""
        if directory in locks:
            return locks[directory], ""
        for lock_dir in sorted(locks, key=len, reverse=True):
            key = _relative(directory, lock_dir)
            if key and key in locks[lock_dir].packages:
                return locks[lock_dir], key
        return None

    def _project(
        self,
        directory: str,
        files: Mapping[str, bytes],
        locks: Mapping[str, _Lock],
        package_dirs: set[str],
        result: ParseResult,
    ) -> None:
        json_path = _join(directory, "package.json")
        manifest: dict[str, Any] | None = None
        if directory in package_dirs:
            manifest = _load(json_path, files[json_path], result.warnings)
            if manifest is None:
                return
        found = self._find_lock(directory, locks)
        if manifest is None and found is None:
            return
        lock, key = found if found else (None, "")
        if manifest is None and lock is not None:
            manifest_path, source_kind = lock.path, "package-lock.json"
            declared_src = _dict(lock.packages.get(key))
        else:
            manifest_path, source_kind = json_path, "package.json"
            declared_src = manifest or {}
        project = _Project(manifest_path, source_kind, key, lock)
        result.manifests.append(
            Manifest(
                path=manifest_path,
                kind="npm",
                blob_sha="",
                format_version=str(lock.version) if lock else None,
                lockfile_path=lock.path if lock else None,
            )
        )

        resolved_keys: set[str] = set()
        for section, scope in _SECTIONS:
            for name, constraint in _str_map(declared_src.get(section)).items():
                usage, lock_key = self._direct_usage(name, constraint, scope, project)
                result.usages.append(usage)
                if lock_key:
                    resolved_keys.add(lock_key)
        if manifest is not None:
            self._engines(manifest, project, result)
        if lock is not None and not key and lock.directory == directory:
            self._transitives(lock, project, resolved_keys, result)

    def _resolve(self, project: _Project, name: str) -> tuple[str, dict[str, Any]] | None:
        """Find ``name`` the way node does: nearest ``node_modules`` walking up from the member."""
        if project.lock is None:
            return None
        base = project.key
        while True:
            candidate = _join(base, f"{_NODE_MODULES}{name}")
            entry = project.lock.packages.get(candidate)
            if isinstance(entry, dict):
                return candidate, entry
            if not base:
                return None
            base = _dir(base)

    def _direct_usage(
        self, name: str, constraint: str, scope: Scope, project: _Project
    ) -> tuple[Usage, str | None]:
        found = self._resolve(project, name)
        real = _real_name(name, found[1] if found else None, constraint)
        alias = name if real != name else None
        if found is None:
            origin, kind = _origin_from_constraint(constraint)
            return (
                Usage(
                    ecosystem=ECOSYSTEM_NPM,
                    name=real,
                    alias=alias,
                    kind=Kind.PACKAGE,
                    source_kind=project.source_kind,
                    constraint=constraint,
                    manifest_path=project.manifest_path,
                    lockfile_path=project.lock.path if project.lock else None,
                    direct=True,
                    scope=scope,
                    origin=origin,
                    origin_kind=kind,
                ),
                None,
            )
        lock_key, entry = found
        origin, kind = _origin_from_resolved(entry)
        version = entry.get("version")
        assert project.lock is not None  # noqa: S101
        return (
            Usage(
                ecosystem=ECOSYSTEM_NPM,
                name=real,
                alias=alias,
                kind=Kind.PACKAGE,
                source_kind=project.source_kind,
                version=version if isinstance(version, str) else None,
                constraint=constraint,
                locked=isinstance(version, str),
                manifest_path=project.manifest_path,
                lockfile_path=project.lock.path,
                direct=True,
                scope=scope,
                depth=_depth(lock_key),
                origin=origin,
                origin_kind=kind,
            ),
            lock_key,
        )

    def _transitives(
        self, lock: _Lock, project: _Project, skip: set[str], result: ParseResult
    ) -> None:
        seen = {u.key for u in result.usages}
        for lock_key, entry in sorted(lock.packages.items(), key=lambda kv: _depth(kv[0])):
            if _NODE_MODULES not in lock_key or lock_key in skip or not isinstance(entry, dict):
                continue
            if entry.get("link") is True or not lock_key.startswith(_NODE_MODULES):
                continue
            version = entry.get("version")
            if not isinstance(version, str):
                continue
            origin, kind = _origin_from_resolved(entry)
            if entry.get("dev") is True:
                scope = Scope.DEV
            elif entry.get("optional") is True or entry.get("devOptional") is True:
                scope = Scope.OPTIONAL
            elif entry.get("peer") is True:
                scope = Scope.PEER
            else:
                scope = Scope.RUNTIME
            declared = _name_from_key(lock_key)
            real = _real_name(declared, entry, None)
            usage = Usage(
                ecosystem=ECOSYSTEM_NPM,
                name=real,
                alias=declared if real != declared else None,
                kind=Kind.PACKAGE,
                source_kind=project.source_kind,
                version=version,
                locked=True,
                manifest_path=project.manifest_path,
                lockfile_path=lock.path,
                direct=False,
                scope=scope,
                depth=_depth(lock_key),
                origin=origin,
                origin_kind=kind,
            )
            if usage.key not in seen:  # identical copies at several nesting levels: keep shallowest
                seen.add(usage.key)
                result.usages.append(usage)

    def _engines(self, manifest: Mapping[str, Any], project: _Project, result: ParseResult) -> None:
        node = _str_map(_dict(manifest.get("engines"))).get("node")
        if node is None:
            return
        result.usages.append(
            Usage(
                ecosystem=ECOSYSTEM_RUNTIME,
                name="node",
                kind=Kind.RUNTIME,
                role=Role.CONSTRAINT,
                product="node",
                source_kind="package.json",
                constraint=node,
                manifest_path=project.manifest_path,
            )
        )

    def _nvmrc(self, path: str, data: bytes, result: ParseResult) -> None:
        text = data.decode("utf-8-sig", errors="replace").strip()
        if not text:
            result.warnings.append(
                SnapshotWarning(code="empty-file", path=path, message=".nvmrc is empty")
            )
            return
        result.manifests.append(Manifest(path=path, kind="nvmrc", blob_sha=""))
        version = text.removeprefix("v")
        concrete = _VERSION_LIKE.match(version) is not None
        result.usages.append(
            Usage(
                ecosystem=ECOSYSTEM_RUNTIME,
                name="node",
                kind=Kind.RUNTIME,
                role=Role.CONCRETE,
                product="node",
                source_kind=".nvmrc",
                version=version if concrete else None,
                version_raw=text,
                unresolved=not concrete,
                raw=None if concrete else text,
                manifest_path=path,
            )
        )
