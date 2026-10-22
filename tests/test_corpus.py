"""Local-only check of every registered parser against real repos.

Skipped unless ``DORMOUSE_CORPUS`` points at a directory (for example ``~/code``). Real content
is read at test time only; nothing is copied or printed except counts and anonymous indices.
"""

import os
from pathlib import Path

import pytest

from dormouse.gitio import GitError, GitRepo
from dormouse.ingest import IngestMeta, ingest
from dormouse.ingest.parsers import PARSERS
from dormouse.ingest.parsers.base import ParseResult
from tests.helpers import assert_parser_contract

pytestmark = pytest.mark.corpus

_SKIP_DIRS = {"node_modules", "vendor", ".venv", "venv", "__pycache__"}
_MAX_DEPTH = 3


def _find_repos(root: Path) -> list[Path]:
    found: list[Path] = []

    def walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            return
        if any(e.name == ".git" for e in entries):
            found.append(directory)
            return
        if depth >= _MAX_DEPTH:
            return
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and entry.name not in _SKIP_DIRS:
                walk(Path(entry.path), depth + 1)

    walk(root, 0)
    return found


@pytest.fixture(scope="module")
def corpus_repos() -> list[Path]:
    root = os.environ.get("DORMOUSE_CORPUS")
    if not root or not Path(root).expanduser().is_dir():
        pytest.skip("DORMOUSE_CORPUS not set to a directory")
    return _find_repos(Path(root).expanduser())


def test_registered_parsers_handle_real_manifests(
    corpus_repos: list[Path], request: pytest.FixtureRequest
) -> None:
    scanned = manifests = usages = empty_manifests = 0
    failures: list[str] = []
    manifests_by_kind: dict[str, int] = {}
    usages_by_kind: dict[str, int] = {}
    for index, path in enumerate(corpus_repos):
        repo = GitRepo(path)
        try:
            ref = repo.resolve_ref()
        except GitError:
            continue
        meta = IngestMeta(
            identity=f"corpus/{index}",
            remote_url=None,
            ref_name=ref.name,
            ref_rung=ref.rung,
            sha=ref.sha,
            last_commit_at=repo.commit_time(ref.sha),
            last_fetch_at=None,
            scanned_at=repo.commit_time(ref.sha),
            exclude_dirs=sorted(_SKIP_DIRS),
        )
        snap = ingest(repo.tree(ref.sha), meta)
        scanned += 1
        manifests += len(snap.manifests)
        usages += len(snap.usages)
        crashed = [w for w in snap.warnings if w.code == "parser-crashed"]
        if crashed:
            failures.append(f"repo #{index}: {len(crashed)} parser-crashed ({crashed[0].message})")
        per_manifest = {m.path: 0 for m in snap.manifests}
        for usage in snap.usages:
            per_manifest[usage.manifest_path] = per_manifest.get(usage.manifest_path, 0) + 1
        for manifest_path, count in per_manifest.items():
            kind = next(m.kind for m in snap.manifests if m.path == manifest_path)
            manifests_by_kind[kind] = manifests_by_kind.get(kind, 0) + 1
            usages_by_kind[kind] = usages_by_kind.get(kind, 0) + count
            if count == 0:
                # A manifest may legitimately declare nothing (e.g. a theme's composer.json).
                empty_manifests += 1
        try:
            assert_parser_contract(
                ParseResult(manifests=snap.manifests, usages=snap.usages, warnings=snap.warnings)
            )
        except AssertionError as exc:
            failures.append(f"repo #{index}: contract: {str(exc).split(':')[-1].strip()[:80]}")
    reporter = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(
            f"\ncorpus: parsers={len(PARSERS)} repos={len(corpus_repos)} scanned={scanned} "
            f"manifests={manifests} usages={usages} empty_manifests={empty_manifests}"
        )
    for kind, count in manifests_by_kind.items():
        if count and not usages_by_kind[kind]:
            failures.append(f"kind {kind}: {count} manifests but no usages at all")
    assert not failures, "\n".join(failures)
