import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dormouse.contract.snapshot import (
    Kind,
    Manifest,
    Producer,
    RefRung,
    RepoInfo,
    Snapshot,
    Usage,
)
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.snapshots import SnapshotStore, UnknownRepoError, content_hash

T0 = datetime(2024, 1, 1, tzinfo=UTC)
IDENTITY = "gitlab.example.com/example-org/app"


def _snapshot(
    *names: str, scanned_at: datetime = T0, sha: str = "a" * 40, fetched: datetime | None = None
) -> Snapshot:
    return Snapshot(
        producer=Producer(name="dormouse", version="0.1.0"),
        repo=RepoInfo(
            identity=IDENTITY, remote_url=None, ref_name="origin/main", ref_rung=RefRung.ORIGIN_HEAD
        ),
        sha=sha,
        last_commit_at=T0,
        last_fetch_at=fetched,
        scanned_at=scanned_at,
        manifests=[Manifest(path="package.json", kind="npm", blob_sha="b")],
        usages=[
            Usage(
                ecosystem="npm",
                name=name,
                kind=Kind.PACKAGE,
                source_kind="package.json",
                manifest_path="package.json",
                version="1.0.0",
                locked=True,
            )
            for name in names
        ],
    )


@pytest.fixture
def store(tmp_path: Path) -> SnapshotStore:
    engine = open_engine(tmp_path / "d.db")
    Catalog(engine).record_discovery(
        "/code",
        [
            FoundRepo(
                identity=IDENTITY,
                name="app",
                remote_url=None,
                host_path="/code/app",
                last_fetch_at=None,
            )
        ],
        now=T0,
    )
    return SnapshotStore(engine)


def test_saved_snapshot_round_trips(store: SnapshotStore) -> None:
    snap = _snapshot("a", "b")
    result = store.save(snap, now=T0)
    assert result.changed is True
    assert store.latest(IDENTITY) == snap


def test_usage_projection_mirrors_the_latest_snapshot(store: SnapshotStore) -> None:
    store.save(_snapshot("a", "b"), now=T0)
    assert sorted(u.name for u in store.usages(IDENTITY)) == ["a", "b"]
    store.save(_snapshot("b", "c"), now=T0 + timedelta(days=1))
    assert sorted(u.name for u in store.usages(IDENTITY)) == ["b", "c"]


def test_projected_usage_equals_the_original(store: SnapshotStore) -> None:
    snap = _snapshot("a")
    store.save(snap, now=T0)
    assert store.usages(IDENTITY) == snap.usages


def test_history_keeps_every_changed_snapshot(store: SnapshotStore) -> None:
    store.save(_snapshot("a"), now=T0)
    store.save(_snapshot("a", "b", sha="b" * 40), now=T0 + timedelta(days=1))
    history = store.history(IDENTITY)
    assert [h.sha for h in history] == ["b" * 40, "a" * 40]  # newest first


def test_unchanged_content_only_touches_last_scanned_at(store: SnapshotStore) -> None:
    store.save(_snapshot("a", scanned_at=T0), now=T0)
    later = T0 + timedelta(days=7)
    result = store.save(_snapshot("a", scanned_at=later, fetched=later), now=later)
    assert result.changed is False
    assert len(store.history(IDENTITY)) == 1
    assert store.last_scanned_at(IDENTITY) == later
    latest = store.latest(IDENTITY)
    assert latest is not None
    assert latest.scanned_at == T0


def test_changed_content_after_unchanged_scans_adds_a_row(store: SnapshotStore) -> None:
    store.save(_snapshot("a"), now=T0)
    store.save(_snapshot("a", scanned_at=T0 + timedelta(days=1)), now=T0)
    store.save(_snapshot("a", "z"), now=T0 + timedelta(days=2))
    assert len(store.history(IDENTITY)) == 2


def test_snapshot_for_an_unknown_repo_is_rejected(tmp_path: Path) -> None:
    store = SnapshotStore(open_engine(tmp_path / "d.db"))
    with pytest.raises(UnknownRepoError):
        store.save(_snapshot("a"), now=T0)


def test_latest_is_none_before_any_scan(store: SnapshotStore) -> None:
    assert store.latest(IDENTITY) is None
    assert store.history(IDENTITY) == []


def test_alias_survives_the_usage_projection(store: SnapshotStore) -> None:
    snap = _snapshot("real")
    snap.usages[0] = snap.usages[0].model_copy(update={"alias": "foo"})
    store.save(snap, now=T0)
    assert [(u.name, u.alias) for u in store.usages(IDENTITY)] == [("real", "foo")]
    assert store.latest(IDENTITY) == snap


def test_content_hash_ignores_an_unset_alias_so_stored_snapshots_keep_their_hash() -> None:
    snap = _snapshot("a")
    payload = snap.model_dump(mode="json", exclude={"scanned_at", "last_fetch_at"})
    for usage in payload["usages"]:
        usage.pop("alias")
    legacy = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert content_hash(snap) == legacy
    snap.usages[0] = snap.usages[0].model_copy(update={"alias": "x"})
    assert content_hash(snap) != legacy
