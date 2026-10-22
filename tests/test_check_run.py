import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from dormouse.check import registries
from dormouse.check.coverage import Bucket, bucket, public_packages
from dormouse.check.eol import PRODUCTS_URL
from dormouse.check.models import SourceStatus, TargetStatus
from dormouse.check.osv import QUERYBATCH_URL, VULN_URL
from dormouse.check.run import Checker
from dormouse.check.store import StateStore
from dormouse.contract.snapshot import Kind, OriginKind, Role, Scope, Usage
from dormouse.db.engine import open_engine
from dormouse.http import HttpClient

T0 = datetime(2026, 1, 1, tzinfo=UTC)
TTL = timedelta(hours=6)


def pkg(
    name: str,
    version: str | None = "1.0.0",
    *,
    ecosystem: str = "npm",
    origin: OriginKind | None = OriginKind.REGISTRY,
    manifest: str = "package.json",
) -> Usage:
    return Usage(
        ecosystem=ecosystem,
        name=name,
        kind=Kind.PACKAGE,
        source_kind="package-lock.json",
        version=version,
        locked=version is not None,
        manifest_path=manifest,
        origin_kind=origin,
        scope=Scope.RUNTIME,
    )


def image(repository: str, tag: str | None, registry: str | None = None) -> Usage:
    return Usage(
        ecosystem="docker",
        name=repository,
        kind=Kind.IMAGE,
        role=Role.IMAGE,
        source_kind="Dockerfile",
        manifest_path="Dockerfile",
        registry=registry,
        repository=repository,
        tag=tag,
    )


def runtime(product: str, constraint: str) -> Usage:
    return Usage(
        ecosystem="runtime",
        name=product,
        kind=Kind.RUNTIME,
        role=Role.CONSTRAINT,
        product=product,
        source_kind="composer.json",
        constraint=constraint,
        manifest_path="composer.json",
    )


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (pkg("left-pad"), Bucket.CHECKED),
        (pkg("left-pad", None), Bucket.DECLARED_ONLY),
        (pkg("acme/sdk", ecosystem="Packagist", origin=OriginKind.VCS), Bucket.INTERNAL),
        (pkg("acme-local", origin=OriginKind.PATH), Bucket.INTERNAL),
        (pkg("@corp/x", origin=OriginKind.CUSTOM_REGISTRY), Bucket.UNRESOLVABLE),
        (pkg("secret-thing", origin=None), Bucket.UNRESOLVABLE),
        (pkg("secret-thing", origin=OriginKind.UNKNOWN), Bucket.UNRESOLVABLE),
        (pkg("acme/x", "dev-main", ecosystem="Packagist"), Bucket.UNRESOLVABLE),
        (image("php", "8.2-fpm"), Bucket.CHECKED),
        (image("php", None), Bucket.CHECKED),
        (image("grp/img", "1.0", registry="registry.gitlab.example.com"), Bucket.UNRESOLVABLE),
        (image("${BASE}", None).model_copy(update={"unresolved": True}), Bucket.UNRESOLVABLE),
        (runtime("php", "^8.1"), Bucket.CHECKED),
        (runtime("ruby", "3.2"), Bucket.UNRESOLVABLE),
    ],
)
def test_every_usage_lands_in_one_bucket(usage: Usage, expected: Bucket) -> None:
    assert bucket(usage, set()) == expected


def test_an_unknown_origin_is_checked_only_when_a_lockfile_shows_it_public() -> None:
    declared = pkg("left-pad", None, origin=None)
    locked = pkg("left-pad", "1.3.0")
    assert bucket(declared, public_packages([declared])) == Bucket.UNRESOLVABLE
    assert bucket(declared, public_packages([declared, locked])) == Bucket.DECLARED_ONLY


# A small world: two npm packages (one with an advisory), a Packagist 404, a PHP image.
EOL = {
    "result": [
        {
            "name": "php",
            "identifiers": [],
            "releases": [{"name": "8.1", "eolFrom": "2025-12-31", "isEol": True}],
        }
    ]
}


def _npm(name: str, *versions: str) -> dict[str, object]:
    return {"dist-tags": {"latest": versions[-1]}, "versions": {v: {} for v in versions}}


ADVISORY = {
    "id": "GHSA-left",
    "modified": "2025-06-01T00:00:00Z",
    "database_specific": {"severity": "HIGH"},
    "affected": [
        {
            "package": {"ecosystem": "npm", "name": "left-pad"},
            "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.3.0"}]}],
        }
    ],
}


def _osv(request: httpx.Request) -> httpx.Response:
    results = []
    for query in json.loads(request.content)["queries"]:
        hit = query["package"]["name"] == "left-pad" and query["version"] == "1.0.0"
        results.append(
            {"vulns": [{"id": "GHSA-left", "modified": ADVISORY["modified"]}]} if hit else {}
        )
    return httpx.Response(200, json={"results": results})


@pytest.fixture
def world() -> Iterator[respx.MockRouter]:
    with respx.mock as router:
        router.get(PRODUCTS_URL).respond(json=EOL)
        router.get("https://registry.npmjs.org/left-pad").respond(
            json=_npm("left-pad", "1.0.0", "1.3.0")
        )
        router.get("https://registry.npmjs.org/is-odd").respond(json=_npm("is-odd", "3.0.1"))
        router.get("https://repo.packagist.org/p2/acme/gone.json").respond(404)
        router.post(QUERYBATCH_URL).mock(side_effect=_osv)
        router.get(VULN_URL.format("GHSA-left")).respond(json=ADVISORY)
        router.get(
            url__startswith="https://hub.docker.com/v2/repositories/library/php/tags"
        ).respond(json={"results": [{"name": "8.1-fpm"}, {"name": "8.3-fpm"}], "next": None})
        yield router


USAGES = [
    pkg("left-pad"),
    pkg("left-pad", "1.0.0", manifest="sub/package.json"),
    pkg("is-odd", "3.0.1"),
    pkg("acme/gone", "1.0.0", ecosystem="Packagist"),
    pkg("acme/sdk", "2.0.0", ecosystem="Packagist", origin=OriginKind.VCS),
    pkg("secret-thing", None, origin=None),
    image("php", "8.1-fpm"),
    runtime("php", "^8.1"),
]


def _checker(tmp_path: Path, client: HttpClient) -> tuple[Checker, StateStore]:
    store = StateStore(open_engine(tmp_path / "d.db"))
    return Checker(store=store, client=client, workers=4, osv_ttl=TTL), store


def test_a_check_stores_state_for_every_target(
    tmp_path: Path, http_client: HttpClient, world: respx.MockRouter
) -> None:
    checker, store = _checker(tmp_path, http_client)
    report = checker.run(USAGES, now=T0)

    assert report.sources == {
        "eol": SourceStatus.OK,
        "registries": SourceStatus.OK,
        "osv": SourceStatus.OK,
        "images": SourceStatus.OK,
    }
    assert report.failed == []
    left = store.package("npm", "left-pad")
    assert left is not None
    assert left.latest_stable == "1.3.0"
    gone = store.package("Packagist", "acme/gone")
    assert gone is not None
    assert gone.status == TargetStatus.UNRESOLVABLE
    answer = store.version_advisories("npm", "left-pad", "1.0.0")
    assert answer is not None
    assert answer.osv_ids == ("GHSA-left",)
    clean = store.version_advisories("npm", "is-odd", "3.0.1")
    assert clean is not None
    assert clean.osv_ids == ()
    assert store.version_advisories("Packagist", "acme/gone", "1.0.0") is None  # 404: not sent
    assert store.advisories(["GHSA-left"])["GHSA-left"].severity == "high"
    php = store.image("docker.io", "library/php")
    assert php is not None
    assert php.tags == ("8.1-fpm", "8.3-fpm")
    assert [r.cycle for r in store.eol_releases("php")] == ["8.1"]
    assert report.coverage == {"checked": 5, "unresolvable": 2, "internal": 1}
    [run] = store.runs()
    assert (run.finished_at, run.counts["coverage_checked"]) == (T0, 5)


def test_names_that_might_be_internal_never_leave_the_machine(
    tmp_path: Path, http_client: HttpClient, world: respx.MockRouter
) -> None:
    checker, _ = _checker(tmp_path, http_client)
    checker.run(USAGES, now=T0)
    sent = " ".join(str(c.request.url) + c.request.content.decode() for c in world.calls)
    assert "left-pad" in sent
    assert "acme/sdk" not in sent
    assert "secret-thing" not in sent


def test_a_second_run_within_the_ttl_makes_no_requests(
    tmp_path: Path, http_client: HttpClient, world: respx.MockRouter
) -> None:
    checker, _ = _checker(tmp_path, http_client)
    checker.run(USAGES, now=T0)
    calls = world.calls.call_count
    report = checker.run(USAGES, now=T0 + timedelta(minutes=5))
    assert world.calls.call_count == calls
    assert report.sources["osv"] == SourceStatus.SKIPPED


def test_a_failed_lookup_keeps_the_last_good_state(
    tmp_path: Path, http_client: HttpClient, world: respx.MockRouter
) -> None:
    store = StateStore(open_engine(tmp_path / "d.db"))
    Checker(store=store, client=http_client, workers=1, osv_ttl=TTL).run(USAGES, now=T0)
    with HttpClient(
        cache_dir=tmp_path / "fresh-cache",
        ttl=TTL,
        timeout=5,
        user_agent="t",
        default_interval=0,
        max_retries=0,
        sleep=lambda _: None,
    ) as fresh:
        world.get("https://registry.npmjs.org/left-pad").respond(503)
        later = T0 + timedelta(days=1)
        report = Checker(store=store, client=fresh, workers=1, osv_ttl=TTL).run(USAGES, now=later)
    left = store.package("npm", "left-pad")
    assert left is not None
    assert (left.latest_stable, left.checked_at, left.error_at) == ("1.3.0", T0, later)
    assert left.error is not None
    assert report.sources["registries"] == SourceStatus.PARTIAL
    assert report.coverage["failed"] == 2


def test_an_interrupted_run_keeps_what_it_already_stored(
    tmp_path: Path,
    http_client: HttpClient,
    world: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = registries.fetch_package

    def interrupting(client: HttpClient, ecosystem: str, name: str, *, now: datetime) -> object:
        if name == "left-pad":
            raise KeyboardInterrupt
        return real(client, ecosystem, name, now=now)

    monkeypatch.setattr("dormouse.check.run.fetch_package", interrupting)
    store = StateStore(open_engine(tmp_path / "d.db"))
    checker = Checker(store=store, client=http_client, workers=1, osv_ttl=TTL)
    with pytest.raises(KeyboardInterrupt):
        checker.run(USAGES, now=T0)
    assert store.package("Packagist", "acme/gone") is not None  # sorted before left-pad
    assert store.eol_releases("php")
    [run] = store.runs()
    assert run.finished_at is None
