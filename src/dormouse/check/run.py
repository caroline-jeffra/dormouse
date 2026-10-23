"""The check stage: look up every unique target of the tracked repos once, persisting as it goes.

Lookups run on worker threads; every database write stays on the calling thread. A target
whose lookup fails keeps its last good state, with the error recorded beside it.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from dormouse.check import osv
from dormouse.check.coverage import (
    Bucket,
    ImageKey,
    PackageKey,
    VersionKey,
    bucket,
    image_key,
    package_key,
    public_packages,
    version_key,
)
from dormouse.check.eol import fetch_eol
from dormouse.check.images import TokenCache, fetch_image
from dormouse.check.models import (
    Advisory,
    ImageState,
    PackageState,
    SourceStatus,
    TargetStatus,
    VersionAdvisories,
)
from dormouse.check.registries import fetch_package
from dormouse.check.store import StateStore
from dormouse.contract.snapshot import Usage
from dormouse.http import HttpClient
from dormouse.parallel import Failed, iter_isolated
from dormouse.progress import NoProgress, Progress


@dataclass
class CheckReport:
    run_id: int
    sources: dict[str, SourceStatus] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    coverage: dict[str, int] = field(default_factory=dict)
    failed: list[tuple[str, str]] = field(default_factory=list)
    """(target, error) for every lookup that failed this run."""


@dataclass
class _Targets:
    packages: list[PackageKey]
    versions: list[VersionKey]
    images: list[ImageKey]
    buckets: list[tuple[Usage, Bucket]]


def _targets(usages: Sequence[Usage], known_public: Iterable[PackageKey]) -> _Targets:
    public = public_packages(usages) | set(known_public)
    buckets = [(u, bucket(u, public)) for u in usages]
    packages: dict[PackageKey, None] = {}
    versions: dict[VersionKey, None] = {}
    images: dict[ImageKey, None] = {}
    for usage, where in buckets:
        if where not in {Bucket.CHECKED, Bucket.DECLARED_ONLY}:
            continue
        if usage.kind == "package":
            packages[package_key(usage)] = None
            if where == Bucket.CHECKED:
                versions[version_key(usage)] = None
        elif usage.kind == "image":
            images[image_key(usage)] = None
    return _Targets(sorted(packages), sorted(versions), sorted(images), buckets)


def _status(attempted: int, failures: int) -> SourceStatus:
    if attempted == 0:
        return SourceStatus.SKIPPED
    if failures == 0:
        return SourceStatus.OK
    return SourceStatus.FAILED if failures == attempted else SourceStatus.PARTIAL


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


class Checker:
    """Runs the check stage against one store, through one HTTP client."""

    def __init__(
        self,
        *,
        store: StateStore,
        client: HttpClient,
        workers: int,
        osv_ttl: timedelta,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._client = client
        self._workers = workers
        self._osv_ttl = osv_ttl
        self._clock = clock

    def run(
        self, usages: Sequence[Usage], *, now: datetime, progress: Progress | None = None
    ) -> CheckReport:
        """Look up every target of ``usages`` (the tracked repos' latest usages)."""
        store, client, workers = self._store, self._client, self._workers
        progress = progress or NoProgress()
        stored = store.packages()
        known_public = [(p.ecosystem, p.name) for p in stored if p.status == TargetStatus.OK]
        targets = _targets(usages, known_public)
        report = CheckReport(run_id=store.start_run(now))
        failed_targets: set[object] = set()

        def failure(target: object, label: str, exc: Exception) -> None:
            failed_targets.add(target)
            report.failed.append((label, _describe(exc)))

        report.sources["eol"] = self._check_eol(now=now, failure=failure, progress=progress)

        # Registries.
        previous = {(p.ecosystem, p.name): p for p in stored}
        package_failures = 0
        states: dict[PackageKey, PackageState] = {}
        progress.stage(f"looking up {len(targets.packages)} packages", total=len(targets.packages))
        for index, outcome in iter_isolated(
            lambda key: fetch_package(client, key[0], key[1], now=now),
            targets.packages,
            workers=workers,
        ):
            key = targets.packages[index]
            if isinstance(outcome, Failed):
                package_failures += 1
                failure(key, f"{key[0]} {key[1]}", outcome.error)
                store.save_package(_failed_package(previous.get(key), key, outcome.error, now))
            else:
                states[key] = outcome
                store.save_package(outcome)
            progress.advance()
        progress.done()
        report.sources["registries"] = _status(len(targets.packages), package_failures)

        # Advisories: only versions OSV has not been asked about within the TTL. A package
        # the registry does not know is never sent to OSV either.
        def resolvable(key: VersionKey) -> bool:
            state = states.get(key[:2]) or previous.get(key[:2])
            return state is None or state.status == TargetStatus.OK

        stale = [
            key
            for key in targets.versions
            if resolvable(key) and _needs_osv(store, key, now - self._osv_ttl)
        ]
        report.sources["osv"] = self._check_advisories(
            stale, now=now, failure=failure, progress=progress
        )
        report.sources["images"] = self._check_images(
            targets.images, now=now, failure=failure, progress=progress
        )

        report.coverage = dict(
            Counter(str(b) for b in _final_buckets(targets, store, failed_targets))
        )
        report.counts = {
            "packages": len(targets.packages),
            "versions_queried": len(stale),
            "images": len(targets.images),
            "failed": len(report.failed),
        }
        store.finish_run(
            report.run_id,
            finished_at=self._now(now),
            sources=report.sources,
            counts={**report.counts, **{f"coverage_{k}": v for k, v in report.coverage.items()}},
            error=f"{len(report.failed)} lookups failed" if report.failed else None,
        )
        return report

    def _now(self, default: datetime) -> datetime:
        return self._clock() if self._clock else default

    def _check_eol(
        self,
        *,
        now: datetime,
        failure: Callable[[object, str, Exception], None],
        progress: Progress,
    ) -> SourceStatus:
        """End of life: one download covering every product."""
        progress.stage("looking up end of life")
        try:
            releases, identifiers = fetch_eol(self._client, now=now)
        except Exception as exc:
            failure("eol", "endoflife.date", exc)
            status = SourceStatus.FAILED
        else:
            self._store.replace_eol(releases, identifiers)
            status = SourceStatus.OK
        progress.done()
        return status

    def _check_images(
        self,
        images: list[ImageKey],
        *,
        now: datetime,
        failure: Callable[[object, str, Exception], None],
        progress: Progress,
    ) -> SourceStatus:
        store, client = self._store, self._client
        tokens = TokenCache()
        failures = 0
        progress.stage(f"looking up {len(images)} images", total=len(images))
        for index, outcome in iter_isolated(
            lambda key: fetch_image(client, key[0], key[1], now=now, tokens=tokens),
            images,
            workers=self._workers,
        ):
            key = images[index]
            if isinstance(outcome, Failed):
                failures += 1
                failure(key, f"image {key[0]}/{key[1]}", outcome.error)
                store.save_image(_failed_image(store.image(*key), key, outcome.error, now))
            else:
                store.save_image(outcome)
            progress.advance()
        progress.done()
        return _status(len(images), failures)

    def _check_advisories(
        self,
        keys: list[VersionKey],
        *,
        now: datetime,
        failure: Callable[[object, str, Exception], None],
        progress: Progress,
    ) -> SourceStatus:
        """Ask OSV about ``keys`` a batch at a time, storing each version's answer as it lands."""
        store, client = self._store, self._client
        failures = 0
        if not keys:
            progress.stage("checking 0 versions against OSV")
            progress.done()
        for start in range(0, len(keys), osv.BATCH_SIZE):
            chunk = keys[start : start + osv.BATCH_SIZE]
            progress.stage(f"checking {len(chunk)} versions against OSV", total=len(chunk))
            try:
                answers = osv.query_versions(client, chunk)
            except Exception as exc:
                failures += len(chunk)
                for key in chunk:
                    failure(key, f"OSV {' '.join(key)}", exc)
                progress.close()
                continue
            for _ in chunk:
                progress.advance()
            progress.done()
            fetched, broken = self._fetch_advisories(answers, failure, progress)
            for key in chunk:
                ids = answers[key]
                if broken & ids.keys():
                    failures += 1  # keep the previous answer rather than store a partial set
                    failure(key, f"OSV {' '.join(key)}", RuntimeError("advisory details missing"))
                    continue
                store.save_version_advisories(
                    VersionAdvisories(
                        ecosystem=key[0],
                        name=key[1],
                        version=key[2],
                        checked_at=self._now(now),
                        osv_ids=tuple(sorted(ids)),
                    ),
                    [fetched[i] for i in ids if i in fetched],
                )
        return _status(len(keys), failures)

    def _fetch_advisories(
        self,
        answers: Mapping[VersionKey, Mapping[str, datetime]],
        failure: Callable[[object, str, Exception], None],
        progress: Progress,
    ) -> tuple[dict[str, Advisory], set[str]]:
        """Details of advisories not stored yet or changed since; returns (fetched, failed ids)."""
        wanted = {i: m for found in answers.values() for i, m in found.items()}
        known = self._store.advisories(wanted)
        to_fetch = sorted(i for i, m in wanted.items() if i not in known or known[i].modified < m)
        fetched: dict[str, Advisory] = {}
        broken: set[str] = set()
        progress.stage(f"fetching {len(to_fetch)} advisories", total=len(to_fetch))
        for index, outcome in iter_isolated(
            lambda osv_id: osv.fetch_advisory(self._client, osv_id), to_fetch, workers=self._workers
        ):
            if isinstance(outcome, Failed):
                broken.add(to_fetch[index])
                failure(to_fetch[index], f"advisory {to_fetch[index]}", outcome.error)
            else:
                fetched[outcome.osv_id] = outcome
            progress.advance()
        progress.done()
        return fetched, broken


def _needs_osv(store: StateStore, key: VersionKey, fresh_after: datetime) -> bool:
    answer = store.version_advisories(*key)
    return answer is None or answer.checked_at < fresh_after


def _failed_package(
    previous: PackageState | None, key: PackageKey, exc: Exception, now: datetime
) -> PackageState:
    base = previous or PackageState(ecosystem=key[0], name=key[1], status=TargetStatus.OK)
    return base.model_copy(
        update={"last_attempt_at": now, "error": _describe(exc), "error_at": now}
    )


def _failed_image(
    previous: ImageState | None, key: ImageKey, exc: Exception, now: datetime
) -> ImageState:
    base = previous or ImageState(registry=key[0], repository=key[1], status=TargetStatus.OK)
    return base.model_copy(
        update={"last_attempt_at": now, "error": _describe(exc), "error_at": now}
    )


def _final_buckets(targets: _Targets, store: StateStore, failed: set[object]) -> Iterable[Bucket]:
    """Each usage's bucket after this run's lookups."""
    unresolvable_packages = {
        (p.ecosystem, p.name) for p in store.packages() if p.status == TargetStatus.UNRESOLVABLE
    }
    images: Mapping[ImageKey, ImageState | None] = {k: store.image(*k) for k in targets.images}
    for usage, where in targets.buckets:
        if where in {Bucket.CHECKED, Bucket.DECLARED_ONLY}:
            if usage.kind == "package":
                key = package_key(usage)
                if key in failed or (where == Bucket.CHECKED and version_key(usage) in failed):
                    yield Bucket.FAILED
                    continue
                if key in unresolvable_packages:
                    yield Bucket.UNRESOLVABLE
                    continue
            elif usage.kind == "image":
                ikey = image_key(usage)
                state = images.get(ikey)
                if ikey in failed:
                    yield Bucket.FAILED
                    continue
                if state is not None and state.status == TargetStatus.UNRESOLVABLE:
                    yield Bucket.UNRESOLVABLE
                    continue
            elif "eol" in failed:
                yield Bucket.FAILED
                continue
        yield where
