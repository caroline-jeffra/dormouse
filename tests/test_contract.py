import json
from datetime import UTC, datetime

from dormouse.contract.snapshot import (
    Manifest,
    Producer,
    RepoInfo,
    Scope,
    Snapshot,
    SnapshotWarning,
    Usage,
)


def _snapshot() -> Snapshot:
    return Snapshot(
        producer=Producer(name="dormouse", version="0.1.0"),
        repo=RepoInfo(
            identity="gitlab.example.com/example-org/app",
            remote_url="git@gitlab.example.com:example-org/app.git",
            ref_name="origin/main",
            ref_rung="origin-head",
        ),
        sha="a" * 40,
        last_commit_at=datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC),
        last_fetch_at=None,
        scanned_at=datetime(2024, 2, 1, tzinfo=UTC),
        manifests=[
            Manifest(
                path="composer.json",
                kind="composer",
                format_version=None,
                blob_sha="b" * 40,
                lockfile_path="composer.lock",
            )
        ],
        usages=[
            Usage(
                ecosystem="Packagist",
                name="acme/widgets",
                kind="package",
                source_kind="composer.json",
                version="1.2.3",
                constraint="^1.2",
                locked=True,
                manifest_path="composer.json",
                lockfile_path="composer.lock",
                direct=True,
                scope="dev",
            )
        ],
        warnings=[SnapshotWarning(code="x", path="composer.json", message="m")],
    )


def test_json_round_trip_is_lossless() -> None:
    snap = _snapshot()
    again = Snapshot.model_validate_json(snap.model_dump_json())
    assert again == snap
    assert snap.schema_version == 1


def test_unknown_enum_values_are_tolerated_on_read() -> None:
    raw = json.loads(_snapshot().model_dump_json())
    raw["usages"][0]["scope"] = "provided"
    raw["usages"][0]["origin_kind"] = "teleporter"
    snap = Snapshot.model_validate(raw)
    assert snap.usages[0].scope == "provided"
    assert snap.usages[0].origin_kind == "teleporter"
    assert snap.usages[0].scope != Scope.RUNTIME
    assert json.loads(snap.model_dump_json())["usages"][0]["scope"] == "provided"


def test_unknown_extra_fields_are_ignored_on_read() -> None:
    raw = json.loads(_snapshot().model_dump_json())
    raw["from_the_future"] = 1
    raw["usages"][0]["also_new"] = True
    assert Snapshot.model_validate(raw).usages[0].name == "acme/widgets"


def test_usage_key_identifies_one_usage() -> None:
    usage = _snapshot().usages[0]
    assert usage.key == (
        "Packagist",
        "acme/widgets",
        "composer.json",
        "dev",
        "package",
        "",
        "1.2.3",
    )


def test_alias_is_optional_and_old_payloads_without_it_still_load() -> None:
    raw = json.loads(_snapshot().model_dump_json())
    for usage in raw["usages"]:
        usage.pop("alias", None)
    snap = Snapshot.model_validate(raw)
    assert snap.usages[0].alias is None
    assert snap.schema_version == 1
    aliased = snap.usages[0].model_copy(update={"alias": "short"})
    again = Snapshot.model_validate_json(
        snap.model_copy(update={"usages": [aliased]}).model_dump_json()
    )
    assert again.usages[0].alias == "short"
