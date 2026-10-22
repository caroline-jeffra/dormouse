"""Test doubles and shared assertions."""

from collections.abc import Mapping

from dormouse.ingest.parsers.base import ParseResult


class MemoryTree:
    """An in-memory ``Tree`` that records which paths were read."""

    def __init__(self, files: Mapping[str, bytes | str]) -> None:
        self._files = {k: v.encode() if isinstance(v, str) else v for k, v in files.items()}
        self.reads: list[str] = []

    def paths(self) -> list[str]:
        return list(self._files)

    def read(self, path: str) -> bytes:
        self.reads.append(path)
        return self._files[path]


def assert_parser_contract(result: ParseResult) -> None:
    """Invariants every parser's output must satisfy (shared by unit and corpus tests)."""
    keys = [u.key for u in result.usages]
    assert len(keys) == len(set(keys)), "duplicate usage keys"
    manifest_paths = {m.path for m in result.manifests}
    for usage in result.usages:
        label = f"{usage.ecosystem}:{usage.name}"
        assert usage.name, "usage without a name"
        assert usage.source_kind, f"{label}: no source_kind"
        assert usage.manifest_path in manifest_paths, f"{label}: manifest not declared"
        if usage.locked:
            assert usage.version is not None or usage.unresolved, f"{label}: locked, no version"
        if not usage.direct:
            assert usage.locked, f"{label}: transitive usage must be locked"
        if usage.kind == "image":
            assert usage.repository or usage.unresolved, f"{label}: image without repository"
        if usage.kind == "runtime":
            assert usage.role is not None, f"{label}: runtime without role"
    for warning in result.warnings:
        assert warning.code
