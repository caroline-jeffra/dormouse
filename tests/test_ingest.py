from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from dormouse.contract.snapshot import (
    Kind,
    Manifest,
    RefRung,
    Role,
    Snapshot,
    SnapshotWarning,
    Usage,
)
from dormouse.ingest import IngestMeta, ingest
from dormouse.ingest.parsers.base import ParseResult
from dormouse.tree import FileTooLargeError, IncompleteScanError, ReadBudgetExceededError
from tests.helpers import MemoryTree, assert_parser_contract

NOW = datetime(2024, 3, 1, tzinfo=UTC)


def _meta(**kw: object) -> IngestMeta:
    base = {
        "identity": "gitlab.example.com/example-org/app",
        "remote_url": None,
        "ref_name": "origin/main",
        "ref_rung": RefRung.ORIGIN_HEAD,
        "sha": "c" * 40,
        "last_commit_at": NOW,
        "last_fetch_at": None,
        "scanned_at": NOW,
    }
    return IngestMeta(**{**base, **kw})  # type: ignore[arg-type]


class StubParser:
    """Treats every ``stub.txt`` as a manifest listing one package per line."""

    filenames = ("stub.txt",)

    def __init__(self) -> None:
        self.seen: list[Mapping[str, bytes]] = []

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        self.seen.append(files)
        manifests, usages = [], []
        for path, data in files.items():
            if not path.endswith("stub.txt"):
                continue
            manifests.append(Manifest(path=path, kind="stub", blob_sha=""))
            for line in data.decode().split():
                usages.append(
                    Usage(
                        ecosystem="npm",
                        name=line,
                        kind=Kind.PACKAGE,
                        source_kind="stub.txt",
                        manifest_path=path,
                    )
                )
        return ParseResult(manifests=manifests, usages=usages)


class CrashingParser:
    filenames = ("boom.txt",)

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        raise RuntimeError("bad input")


def test_ingest_assembles_a_snapshot_from_parser_output() -> None:
    tree = MemoryTree({"stub.txt": "left-pad is-odd", "README.md": "ignored"})
    snap = ingest(tree, _meta(), parsers=[StubParser()])
    assert isinstance(snap, Snapshot)
    assert snap.sha == "c" * 40
    assert snap.repo.identity == "gitlab.example.com/example-org/app"
    assert [u.name for u in snap.usages] == ["left-pad", "is-odd"]
    assert [m.path for m in snap.manifests] == ["stub.txt"]
    assert snap.producer.name == "dormouse"


def test_manifest_blob_sha_is_the_git_blob_hash_of_the_raw_bytes() -> None:
    snap = ingest(MemoryTree({"stub.txt": "hello\n"}), _meta(), parsers=[StubParser()])
    # `printf 'hello\n' | git hash-object --stdin`
    assert snap.manifests[0].blob_sha == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_only_files_wanted_by_some_parser_are_read() -> None:
    tree = MemoryTree({"stub.txt": "a", "big.iso": "x", "src/main.py": "y"})
    ingest(tree, _meta(), parsers=[StubParser()])
    assert tree.reads == ["stub.txt"]


def test_excluded_directories_are_never_read() -> None:
    tree = MemoryTree({"stub.txt": "a", "node_modules/x/stub.txt": "b", "a/vendor/stub.txt": "c"})
    ingest(tree, _meta(exclude_dirs=["node_modules", "vendor"]), parsers=[StubParser()])
    assert tree.reads == ["stub.txt"]


def test_utf8_bom_is_stripped_before_parsing() -> None:
    parser = StubParser()
    ingest(MemoryTree({"stub.txt": b"\xef\xbb\xbfname"}), _meta(), parsers=[parser])
    assert parser.seen[0]["stub.txt"] == b"name"


def test_a_crashing_parser_becomes_a_warning_and_others_still_run() -> None:
    tree = MemoryTree({"stub.txt": "a", "boom.txt": "x"})
    snap = ingest(tree, _meta(), parsers=[CrashingParser(), StubParser()])
    assert [u.name for u in snap.usages] == ["a"]
    assert [w.code for w in snap.warnings] == ["parser-crashed"]
    assert "CrashingParser" in snap.warnings[0].message


def test_an_unreadable_listed_file_fails_the_ingest_instead_of_going_missing() -> None:
    class Failing(MemoryTree):
        def read(self, path: str) -> bytes:
            if path == "stub.txt":
                raise OSError("nope")
            return super().read(path)

    with pytest.raises(IncompleteScanError, match=r"stub\.txt.*OSError"):
        ingest(Failing({"stub.txt": "a", "boom.txt": "b"}), _meta(), parsers=[StubParser()])


def test_a_file_over_the_size_cap_is_a_warning_not_a_failure() -> None:
    class Big(MemoryTree):
        def read(self, path: str) -> bytes:
            if path == "big/stub.txt":
                raise FileTooLargeError(path)
            return super().read(path)

    snap = ingest(Big({"stub.txt": "a", "big/stub.txt": "b"}), _meta(), parsers=[StubParser()])
    assert [u.name for u in snap.usages] == ["a"]
    assert [(w.code, w.path) for w in snap.warnings] == [("unreadable-file", "big/stub.txt")]


def test_duplicate_usage_keys_from_parsers_are_dropped_with_a_warning() -> None:
    snap = ingest(MemoryTree({"stub.txt": "dup dup"}), _meta(), parsers=[StubParser()])
    assert [u.name for u in snap.usages] == ["dup"]
    assert [w.code for w in snap.warnings] == ["duplicate-usage"]


def test_meta_warnings_are_carried_into_the_snapshot() -> None:
    warning = SnapshotWarning(code="ambiguous-default-branch", message="m")
    snap = ingest(MemoryTree({}), _meta(warnings=[warning]), parsers=[])
    assert snap.warnings == [warning]


def test_contract_helper_rejects_duplicate_keys() -> None:
    usage = Usage(ecosystem="npm", name="a", kind=Kind.PACKAGE, source_kind="s", manifest_path="m")
    manifest = Manifest(path="m", kind="stub", blob_sha="")
    with pytest.raises(AssertionError, match="duplicate"):
        assert_parser_contract(ParseResult(manifests=[manifest], usages=[usage, usage]))


def test_contract_helper_rejects_runtime_without_role() -> None:
    usage = Usage(
        ecosystem="runtime", name="php", kind=Kind.RUNTIME, source_kind="s", manifest_path="m"
    )
    manifest = Manifest(path="m", kind="stub", blob_sha="")
    with pytest.raises(AssertionError, match="role"):
        assert_parser_contract(ParseResult(manifests=[manifest], usages=[usage]))
    ok = usage.model_copy(update={"role": Role.CONSTRAINT})
    assert_parser_contract(ParseResult(manifests=[manifest], usages=[ok]))


def test_total_bytes_read_is_budgeted_and_exceeding_it_fails_the_ingest() -> None:
    files = {f"d{i}/stub.txt": "a" * 10 for i in range(3)}
    ingest(MemoryTree(files), _meta(), parsers=[StubParser()], max_read_bytes=30)
    with pytest.raises(ReadBudgetExceededError):
        ingest(MemoryTree(files), _meta(), parsers=[StubParser()], max_read_bytes=29)


def test_the_budget_stops_reading_instead_of_collecting_a_partial_result() -> None:
    tree = MemoryTree({f"d{i}/stub.txt": "a" * 10 for i in range(5)})
    with pytest.raises(ReadBudgetExceededError):
        ingest(tree, _meta(), parsers=[StubParser()], max_read_bytes=25)
    assert len(tree.reads) == 3
