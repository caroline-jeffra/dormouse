"""Use cases shared by the CLI and, from M3, the HTTP API."""

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine

from dormouse.check.coverage import public_packages
from dormouse.check.models import TargetStatus
from dormouse.check.run import Checker, CheckReport
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.contract.snapshot import Snapshot, SnapshotWarning
from dormouse.db.catalog import Catalog, FoundRepo, RepoSummary
from dormouse.db.findings import Changes, FindingStore
from dormouse.db.snapshots import SnapshotStore
from dormouse.diff import diff_repo
from dormouse.diff.model import RepoContext
from dormouse.gitio import require_git_version
from dormouse.http import HttpClient
from dormouse.lock import run_lock
from dormouse.notify.render import Rendered
from dormouse.notify.service import Notifier
from dormouse.parallel import Failed, iter_isolated
from dormouse.policy import activity_mode, effective_policy
from dormouse.progress import NoProgress, Progress
from dormouse.sources.base import Discovery, RepoSource
from dormouse.sources.local import LocalMountSource


def db_path(settings: Settings) -> Path:
    return settings.data_dir / "dormouse.db"


def _source(settings: Settings, source: RepoSource | None) -> RepoSource:
    return source or LocalMountSource(
        settings.mounts,
        settings.exclude_dirs,
        limits=settings.limits,
        workers=settings.scan_workers,
    )


@dataclass
class DiscoverResult:
    repos: list[RepoSummary]
    duplicate_identities: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[SnapshotWarning] = field(default_factory=list)


def discover(
    host_path: str,
    *,
    settings: Settings,
    engine: Engine,
    source: RepoSource | None = None,
    now: datetime | None = None,
) -> DiscoverResult:
    """Find repos under ``host_path`` and record them in the catalog."""
    require_git_version()
    discovery = _source(settings, source).discover(host_path)
    return _record(host_path, discovery, engine=engine, now=now or datetime.now(UTC))


def _record(
    host_path: str,
    discovery: Discovery,
    *,
    engine: Engine,
    now: datetime,
    also_present: Collection[str] = (),
) -> DiscoverResult:
    found = discovery.repos
    catalog = Catalog(engine)
    warnings = catalog.record_discovery(
        host_path,
        [FoundRepo(f.identity, f.name, f.remote_url, f.host_path, f.last_fetch_at) for f in found],
        now=now,
        unreadable=[f.host_path for f in discovery.failed],
        also_present=also_present,
    )
    identities = {f.identity for f in found}
    counts = {i: sum(1 for f in found if f.identity == i) for i in identities}
    return DiscoverResult(
        repos=[r for r in catalog.list_repos() if r.identity in identities],
        duplicate_identities=sorted(i for i, n in counts.items() if n > 1),
        failed=[(f.host_path, f.error) for f in discovery.failed],
        warnings=warnings,
    )


def rediscover(*, settings: Settings, engine: Engine, now: datetime) -> list[DiscoverResult]:
    """Walk every stored scan directory, then record them all knowing what each one holds."""
    require_git_version()
    source = _source(settings, None)
    walks = [(d.host_path, source.discover(d.host_path)) for d in Catalog(engine).list_scan_dirs()]
    present = {f.identity for _, walk in walks for f in walk.repos}
    return [
        _record(path, walk, engine=engine, now=now, also_present=present) for path, walk in walks
    ]


@dataclass
class ScanReport:
    scanned: int = 0
    changed: int = 0
    missing: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


def scan_tracked(
    *,
    settings: Settings,
    engine: Engine,
    source: RepoSource | None = None,
    now: datetime | None = None,
    progress: Progress | None = None,
) -> ScanReport:
    """Scan every tracked repo; one repo's failure never stops the others."""
    progress = progress or NoProgress()
    require_git_version()
    now = now or datetime.now(UTC)
    src = _source(settings, source)
    catalog = Catalog(engine)
    store = SnapshotStore(engine)
    report = ScanReport()
    to_scan: list[tuple[RepoSummary, str]] = []
    for repo in catalog.list_repos(tracked=True):
        if repo.path is None:
            report.missing.append(repo.identity)
        elif not src.exists(repo.path):
            catalog.mark_missing(repo.path)
            report.missing.append(repo.identity)
        else:
            to_scan.append((repo, repo.path))

    progress.stage(f"scanning {len(to_scan)} repos", total=len(to_scan))
    # Git and parsing run on worker threads; every database write below stays on this one.
    # Each repo is saved as soon as it finishes, so an interrupted scan keeps what it did.
    outcomes = iter_isolated(
        lambda item: src.scan(item[1], identity=item[0].identity, now=now),
        to_scan,
        workers=settings.scan_workers,
    )
    for index, outcome in outcomes:
        repo = to_scan[index][0]
        try:
            if isinstance(outcome, Failed):
                raise outcome.error
            live = [loc for loc in repo.locations if not loc.missing]
            if len(live) > 1:
                outcome.warnings.append(
                    SnapshotWarning(
                        code="duplicate-checkout",
                        message=f"{len(live) - 1} other checkout(s) of this repo exist",
                    )
                )
            result = store.save(outcome, now=now)
        except Exception as exc:
            report.failed.append((repo.identity, f"{type(exc).__name__}: {exc}"))
        else:
            report.scanned += 1
            report.changed += int(result.changed)
        progress.advance()
    progress.done()
    report.failed.sort()
    return report


@dataclass
class InventoryEntry:
    repo: RepoSummary
    snapshot: Snapshot | None


def inventory(engine: Engine, *, identity: str | None = None) -> list[InventoryEntry]:
    """The latest snapshot of every tracked repo (or of one repo, tracked or not)."""
    store = SnapshotStore(engine)
    repos = Catalog(engine).list_repos()
    chosen = (
        [r for r in repos if r.identity == identity]
        if identity
        else [r for r in repos if r.tracked]
    )
    return [InventoryEntry(repo=r, snapshot=store.latest(r.identity)) for r in chosen]


def http_client(settings: Settings) -> HttpClient:
    return HttpClient(
        cache_dir=settings.http_cache_dir,
        ttl=settings.check_cache_ttl,
        timeout=settings.check_timeout,
        user_agent=settings.check_user_agent,
        pool_size=settings.check_workers,
    )


@dataclass
class CheckResult:
    check: CheckReport
    scan: ScanReport | None = None
    discover_failed: list[tuple[str, str]] = field(default_factory=list)
    findings: dict[str, Changes] = field(default_factory=dict)
    """Lifecycle changes per repo diffed this run."""
    notes: list[str] = field(default_factory=list)
    published: dict[str, int] = field(default_factory=dict)
    """Digests published after the check, by kind (baseline, alert, system)."""

    @property
    def ok(self) -> bool:
        scan_failed = bool(self.scan and self.scan.failed)
        return not (scan_failed or self.discover_failed or self.check.failed)


def check(  # noqa: PLR0913  (keyword-only knobs, all injectable for tests)
    *,
    settings: Settings,
    engine: Engine,
    scan: bool = True,
    client: HttpClient | None = None,
    now: datetime | None = None,
    progress: Progress | None = None,
) -> CheckResult:
    """Re-discover the scan directories, scan tracked repos, look up their dependencies, diff
    them into findings and publish what is new (baselines, alerts, system news).

    With ``scan=False`` the latest stored snapshots are checked as they are. Raises
    ``LockHeldError`` when another check or digest run is in progress.
    """
    now = now or datetime.now(UTC)
    progress = progress or NoProgress()
    with run_lock(settings.data_dir):
        catalog = Catalog(engine)
        discover_failed: list[tuple[str, str]] = []
        scan_report = None
        if scan:
            progress.stage("discovering repos")
            for found in rediscover(settings=settings, engine=engine, now=now):
                discover_failed.extend(found.failed)
            progress.done()
            scan_report = scan_tracked(settings=settings, engine=engine, now=now, progress=progress)
        snapshots = SnapshotStore(engine)
        usages = [u for r in catalog.list_repos(tracked=True) for u in snapshots.usages(r.identity)]
        owned = client is None
        client = client or http_client(settings)
        try:
            checker = Checker(
                store=StateStore(engine),
                client=client,
                workers=settings.check_workers,
                osv_ttl=settings.check_cache_ttl,
            )
            report = checker.run(usages, now=now, progress=progress)
        finally:
            if owned:
                client.close()
        result = CheckResult(check=report, scan=scan_report, discover_failed=discover_failed)
        _diff_tracked(result, settings=settings, engine=engine, now=now, progress=progress)
        progress.stage("publishing")
        result.published = dict(Notifier(engine, settings).after_check(now=now).counts)
        progress.done()
        return result


def digest(
    *, settings: Settings, engine: Engine, feed: str | None = None, now: datetime | None = None
) -> dict[str, int]:
    """Publish the scheduled digest of one feed (by slug), or of every feed, now."""
    now = now or datetime.now(UTC)
    with run_lock(settings.data_dir):
        return dict(Notifier(engine, settings).digests(feed=feed, now=now, dry_run=False).counts)


def preview_digests(
    *, settings: Settings, engine: Engine, feed: str | None = None, now: datetime | None = None
) -> list[Rendered]:
    """What ``digest`` would publish, changing nothing."""
    now = now or datetime.now(UTC)
    return Notifier(engine, settings).digests(feed=feed, now=now, dry_run=True).previews


def _diff_tracked(
    result: CheckResult,
    *,
    settings: Settings,
    engine: Engine,
    now: datetime,
    progress: Progress,
) -> None:
    """Diff each tracked repo with a snapshot; a repo that failed or vanished keeps its findings."""
    scanned = result.scan
    skip = set(scanned.missing) | {i for i, _ in scanned.failed} if scanned else set()
    state = StateStore(engine)
    snapshots = SnapshotStore(engine)
    findings = FindingStore(engine)
    tracked = Catalog(engine).list_repos(tracked=True)
    usages = [u for r in tracked for u in snapshots.usages(r.identity)]
    public = public_packages(usages) | {
        (p.ecosystem, p.name) for p in state.packages() if p.status == TargetStatus.OK
    }
    progress.stage(f"diffing {len(tracked)} repos", total=len(tracked))
    for repo in tracked:
        snapshot = snapshots.latest(repo.identity)
        if snapshot is None or repo.identity in skip:
            progress.advance()
            continue
        policy = effective_policy(settings, repo.identity)
        ctx = RepoContext(
            identity=repo.identity,
            usages=snapshots.usages(repo.identity),
            state=state,
            policy=policy,
            mode=activity_mode(policy, snapshot.last_commit_at, now=now),
            today=now.date(),
            public=frozenset(public),
        )
        diff = diff_repo(ctx)
        result.notes.extend(f"{repo.identity}: {note}" for note in diff.notes)
        result.findings[repo.identity] = findings.apply(repo.identity, diff, now=now)
        progress.advance()
    progress.done()
