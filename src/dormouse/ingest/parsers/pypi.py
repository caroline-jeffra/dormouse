"""PyPI parser: ``uv.lock``, ``pyproject.toml``, ``requirements*.txt`` and ``.python-version``.

Pure. For uv lockfiles ``depth`` is the shortest distance from the project (direct = 0), found
by walking the lock's dependency graph; that graph also decides whether a transitive package is
reachable from runtime, optional or dev dependencies.
"""

import re
import tomllib
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from packaging.requirements import InvalidRequirement, Requirement

from dormouse.contract.snapshot import (
    ECOSYSTEM_PYPI,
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
from dormouse.ingest.parsers.base import ParseResult, basename

PYPI_REGISTRY = "https://pypi.org"
_VERSION_LIKE = re.compile(r"^\d+(\.\d+){0,2}$")
_DEV_FILE = re.compile(r"dev|test|lint|ci|docs", re.IGNORECASE)
_SELF_SOURCES = ("editable", "virtual")


def normalise_name(name: str) -> str:
    """PEP 503 normalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _dir(path: str) -> str:
    return path.rpartition("/")[0]


def _join(directory: str, name: str) -> str:
    return f"{directory}/{name}" if directory else name


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _toml(path: str, data: bytes, warnings: list[SnapshotWarning]) -> dict[str, Any] | None:
    try:
        return tomllib.loads(data.decode("utf-8", errors="replace"))
    except tomllib.TOMLDecodeError:
        warnings.append(SnapshotWarning(code="invalid-toml", path=path, message="not valid TOML"))
        return None


def _parse_requirement(text: str) -> Requirement | None:
    try:
        return Requirement(text)
    except InvalidRequirement:
        return None


def _constraint(req: Requirement) -> str | None:
    return str(req.specifier) or None


def _is_self(package: Mapping[str, Any]) -> bool:
    source = _dict(package.get("source"))
    return any(key in source for key in _SELF_SOURCES)


@dataclass(frozen=True)
class _Lock:
    path: str
    directory: str
    version: int
    packages: list[dict[str, Any]]
    requires_python: str | None


def _lock_origin(
    package: Mapping[str, Any],
) -> tuple[str | None, OriginKind, Pin | None, str | None]:
    source = _dict(package.get("source"))
    registry = source.get("registry")
    if isinstance(registry, str):
        if urlsplit(registry).hostname == "pypi.org":
            return PYPI_REGISTRY, OriginKind.REGISTRY, None, None
        return registry, OriginKind.CUSTOM_REGISTRY, None, None
    git = source.get("git")
    if isinstance(git, str):
        parts = urlsplit(git)
        base = git.split("?", 1)[0].split("#", 1)[0]
        query = dict(q.split("=", 1) for q in parts.query.split("&") if "=" in q)
        for field, pin in (("rev", Pin.COMMIT), ("tag", Pin.TAG), ("branch", Pin.BRANCH)):
            if field in query:
                return base, OriginKind.VCS, pin, query[field]
        return (
            base,
            OriginKind.VCS,
            (Pin.COMMIT if parts.fragment else None),
            parts.fragment or None,
        )
    local = next((source[k] for k in ("path", "directory") if isinstance(source.get(k), str)), None)
    if local is not None:
        return local, OriginKind.PATH, None, None
    url = source.get("url")
    return (url if isinstance(url, str) else None), OriginKind.UNKNOWN, None, None


@dataclass(frozen=True)
class _Where:
    """Which manifest a usage belongs to."""

    manifest_path: str
    source_kind: str
    lock: _Lock | None


@dataclass(frozen=True)
class _Placement:
    scope: Scope
    constraint: str | None
    direct: bool
    depth: int | None


class PypiParser:
    filenames = (
        "uv.lock",
        "pyproject.toml",
        "requirements*.txt",
        "*-requirements.txt",
        ".python-version",
    )

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        result = ParseResult()
        locks = self._load_locks(files, result)
        pyprojects: dict[str, dict[str, Any]] = {}
        for path in sorted(p for p in files if basename(p) == "pyproject.toml"):
            data = _toml(path, files[path], result.warnings)
            if data is not None:
                pyprojects[_dir(path)] = data
        for directory in sorted(set(pyprojects) | set(locks)):
            self._project(directory, pyprojects.get(directory), locks, result)
        for path in sorted(files):
            name = basename(path)
            if name == ".python-version":
                self._python_version(path, files[path], result)
            elif name.endswith(".txt") and "requirements" in name:
                self._requirements(path, files[path], result)
        return result

    def _load_locks(self, files: Mapping[str, bytes], result: ParseResult) -> dict[str, _Lock]:
        locks: dict[str, _Lock] = {}
        for path in sorted(p for p in files if basename(p) == "uv.lock"):
            data = _toml(path, files[path], result.warnings)
            if data is None:
                continue
            version = data.get("version")
            packages = [p for p in _list(data.get("package")) if isinstance(p, dict)]
            rp = data.get("requires-python")
            locks[_dir(path)] = _Lock(
                path,
                _dir(path),
                version if isinstance(version, int) else 0,
                packages,
                rp if isinstance(rp, str) else None,
            )
        return locks

    def _find_lock(self, directory: str, locks: Mapping[str, _Lock]) -> _Lock | None:
        if directory in locks:
            return locks[directory]
        for lock_dir in sorted(locks, key=len, reverse=True):
            prefix = lock_dir + "/" if lock_dir else ""
            if directory.startswith(prefix):
                relative = directory[len(prefix) :]
                for package in locks[lock_dir].packages:
                    source = _dict(package.get("source"))
                    if source.get("editable") == relative or source.get("virtual") == relative:
                        return locks[lock_dir]
        return None

    def _project(
        self,
        directory: str,
        pyproject: dict[str, Any] | None,
        locks: Mapping[str, _Lock],
        result: ParseResult,
    ) -> None:
        lock = self._find_lock(directory, locks)
        if pyproject is not None:
            manifest_path, source_kind = _join(directory, "pyproject.toml"), "pyproject.toml"
        elif lock is not None and lock.directory == directory:
            manifest_path, source_kind = lock.path, "uv.lock"
        else:
            return
        result.manifests.append(
            Manifest(
                path=manifest_path,
                kind="pyproject" if pyproject is not None else "uv-lock",
                blob_sha="",
                format_version=str(lock.version) if lock else None,
                lockfile_path=lock.path if lock else None,
            )
        )
        requires_python = (
            _dict(pyproject.get("project")).get("requires-python")
            if pyproject is not None
            else (lock.requires_python if lock else None)
        )
        if isinstance(requires_python, str):
            result.usages.append(
                Usage(
                    ecosystem=ECOSYSTEM_RUNTIME,
                    name="python",
                    kind=Kind.RUNTIME,
                    role=Role.CONSTRAINT,
                    product="python",
                    source_kind=source_kind,
                    constraint=requires_python,
                    manifest_path=manifest_path,
                )
            )

        graph = _Graph(lock) if lock else None
        declared = (
            self._declared_from_pyproject(pyproject, result, manifest_path)
            if pyproject is not None
            else (graph.root_declared() if graph else [])
        )
        where = _Where(manifest_path, source_kind, lock)
        names: set[str] = set()
        for name, constraint, scope in declared:
            names.add(name)
            locked_entries = graph.by_name(name) if graph else []
            if not locked_entries:
                result.usages.append(
                    Usage(
                        ecosystem=ECOSYSTEM_PYPI,
                        name=name,
                        kind=Kind.PACKAGE,
                        source_kind=source_kind,
                        constraint=constraint,
                        manifest_path=manifest_path,
                        lockfile_path=lock.path if lock else None,
                        scope=scope,
                    )
                )
            for entry in locked_entries:
                placement = _Placement(scope, constraint, direct=True, depth=0)
                result.usages.append(self._lock_usage(entry, where, placement))
        if lock is not None and graph is not None and lock.directory == directory:
            for entry in lock.packages:
                name = normalise_name(str(entry.get("name", "")))
                if not name or _is_self(entry) or name in names:
                    continue
                scope, depth = graph.reach.get(name, (Scope.RUNTIME, None))
                placement = _Placement(scope, None, direct=False, depth=depth)
                result.usages.append(self._lock_usage(entry, where, placement))

    def _lock_usage(self, entry: Mapping[str, Any], where: _Where, placement: _Placement) -> Usage:
        origin, kind, pin, pin_ref = _lock_origin(entry)
        version = entry.get("version")
        return Usage(
            ecosystem=ECOSYSTEM_PYPI,
            name=normalise_name(str(entry.get("name"))),
            kind=Kind.PACKAGE,
            source_kind=where.source_kind,
            version=version if isinstance(version, str) else None,
            constraint=placement.constraint,
            locked=isinstance(version, str),
            manifest_path=where.manifest_path,
            lockfile_path=where.lock.path if where.lock else None,
            direct=placement.direct,
            scope=placement.scope,
            depth=placement.depth,
            origin=origin,
            origin_kind=kind,
            pin=pin,
            pin_ref=pin_ref,
        )

    def _declared_from_pyproject(
        self, pyproject: Mapping[str, Any], result: ParseResult, manifest_path: str
    ) -> list[tuple[str, str | None, Scope]]:
        project = _dict(pyproject.get("project"))
        sources: list[tuple[list[Any], Scope]] = [
            (_list(project.get("dependencies")), Scope.RUNTIME)
        ]
        for extra in _dict(project.get("optional-dependencies")).values():
            sources.append((_list(extra), Scope.OPTIONAL))
        for group in _dict(pyproject.get("dependency-groups")).values():
            sources.append((_list(group), Scope.DEV))
        legacy = _list(_dict(_dict(pyproject.get("tool")).get("uv")).get("dev-dependencies"))
        sources.append((legacy, Scope.DEV))
        declared: list[tuple[str, str | None, Scope]] = []
        seen: set[tuple[str, Scope]] = set()
        for items, scope in sources:
            for item in items:
                if not isinstance(item, str):
                    continue  # e.g. {include-group = "..."}
                req = _parse_requirement(item)
                if req is None:
                    result.warnings.append(
                        SnapshotWarning(
                            code="unparsable-requirement",
                            path=manifest_path,
                            message="a dependency string could not be parsed",
                        )
                    )
                    continue
                name = normalise_name(req.name)
                if (name, scope) not in seen:
                    seen.add((name, scope))
                    declared.append((name, _constraint(req), scope))
        return declared

    def _python_version(self, path: str, data: bytes, result: ParseResult) -> None:
        lines = [
            line.strip()
            for line in data.decode("utf-8-sig", errors="replace").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not lines:
            result.warnings.append(
                SnapshotWarning(code="empty-file", path=path, message=".python-version is empty")
            )
            return
        text = lines[0]
        concrete = _VERSION_LIKE.match(text) is not None
        result.manifests.append(Manifest(path=path, kind="python-version", blob_sha=""))
        result.usages.append(
            Usage(
                ecosystem=ECOSYSTEM_RUNTIME,
                name="python",
                kind=Kind.RUNTIME,
                role=Role.CONCRETE,
                product="python",
                source_kind=".python-version",
                version=text if concrete else None,
                version_raw=text,
                unresolved=not concrete,
                raw=None if concrete else text,
                manifest_path=path,
            )
        )

    def _requirements(self, path: str, data: bytes, result: ParseResult) -> None:
        scope = Scope.DEV if _DEV_FILE.search(basename(path)) else Scope.RUNTIME
        result.manifests.append(Manifest(path=path, kind="requirements", blob_sha=""))
        seen: set[tuple[str, str]] = set()
        for number, line in _logical_lines(data.decode("utf-8", errors="replace")):
            if line.startswith("-"):
                if line.split(None, 1)[0] in (
                    "-r",
                    "-c",
                    "-e",
                    "--requirement",
                    "--constraint",
                    "--editable",
                ):
                    result.warnings.append(
                        SnapshotWarning(
                            code="unsupported-directive",
                            path=path,
                            message=f"line {number}: {line.split(None, 1)[0]} is not followed",
                        )
                    )
                continue
            req = _parse_requirement(line)
            if req is None:
                code = (
                    "unsupported-requirement" if _looks_like_url(line) else "unparsable-requirement"
                )
                result.warnings.append(
                    SnapshotWarning(code=code, path=path, message=f"line {number} not understood")
                )
                continue
            usage = self._requirement_usage(req, path, scope)
            if (usage.name, usage.version or "") not in seen:
                seen.add((usage.name, usage.version or ""))
                result.usages.append(usage)

    def _requirement_usage(self, req: Requirement, path: str, scope: Scope) -> Usage:
        specs = list(req.specifier)
        pinned = (
            specs[0].version
            if len(specs) == 1
            and specs[0].operator in ("==", "===")
            and "*" not in specs[0].version
            else None
        )
        return Usage(
            ecosystem=ECOSYSTEM_PYPI,
            name=normalise_name(req.name),
            kind=Kind.PACKAGE,
            source_kind=basename(path),
            version=pinned,
            constraint=_constraint(req),
            locked=pinned is not None,
            manifest_path=path,
            scope=scope,
            origin=req.url,
            origin_kind=OriginKind.UNKNOWN if req.url else None,
        )


def _looks_like_url(line: str) -> bool:
    return "://" in line or line.startswith(("git+", "."))


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Join ``\\`` continuations, drop comments and ``--hash`` options; yield (line no, text)."""
    out: list[tuple[int, str]] = []
    buffer, start = "", 0
    for number, raw in enumerate(text.splitlines(), start=1):
        if not buffer:
            start = number
        line = raw.rstrip()
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        full = (buffer + line).strip()
        buffer = ""
        full = re.sub(r"(^|\s)#.*$", "", full).strip()
        full = re.sub(r"\s--hash[= ]\S+", "", full).strip()
        if full:
            out.append((start, full))
    if buffer.strip():
        out.append((start, buffer.strip()))
    return out


class _Graph:
    """The uv lock's dependency graph: reachability, scope and distance per package name."""

    def __init__(self, lock: _Lock) -> None:
        self._packages: dict[str, list[dict[str, Any]]] = {}
        self._roots: list[dict[str, Any]] = []
        for package in lock.packages:
            name = normalise_name(str(package.get("name", "")))
            if _is_self(package):
                self._roots.append(package)
            else:
                self._packages.setdefault(name, []).append(package)
        self.reach: dict[str, tuple[Scope, int]] = {}
        self._walk()

    def by_name(self, name: str) -> list[dict[str, Any]]:
        return self._packages.get(name, [])

    def _root_edges(self) -> list[tuple[Scope, list[str]]]:
        edges: list[tuple[Scope, list[str]]] = []
        for root in self._roots:
            edges.append((Scope.RUNTIME, _dep_names(root.get("dependencies"))))
            for extra in _dict(root.get("optional-dependencies")).values():
                edges.append((Scope.OPTIONAL, _dep_names(extra)))
            for group in _dict(root.get("dev-dependencies")).values():
                edges.append((Scope.DEV, _dep_names(group)))
        return edges

    def root_declared(self) -> list[tuple[str, str | None, Scope]]:
        return [(n, None, scope) for scope, names in self._root_edges() for n in names]

    def _walk(self) -> None:
        for scope in (Scope.RUNTIME, Scope.OPTIONAL, Scope.DEV):
            queue: deque[tuple[str, int]] = deque(
                (n, 0) for s, names in self._root_edges() if s == scope for n in names
            )
            while queue:
                name, depth = queue.popleft()
                if name in self.reach:
                    continue
                self.reach[name] = (scope, depth)
                for package in self._packages.get(name, []):
                    queue.extend(
                        (dep, depth + 1) for dep in _dep_names(package.get("dependencies"))
                    )


def _dep_names(value: object) -> list[str]:
    return [
        normalise_name(str(d["name"])) for d in _list(value) if isinstance(d, dict) and "name" in d
    ]
