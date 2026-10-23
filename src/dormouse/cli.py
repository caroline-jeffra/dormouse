"""Command line interface: a thin layer over ``dormouse.services``."""

import json
import logging
import os
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from sqlalchemy import Engine

from dormouse.check.models import SourceStatus
from dormouse.config import Settings, load_settings
from dormouse.contract.snapshot import Scope, Usage
from dormouse.db.catalog import Catalog, NotFoundError, RepoSummary
from dormouse.db.engine import NotMigratedError, open_engine, open_readonly
from dormouse.db.findings import (
    FindingStore,
    FindingView,
    SuppressionError,
    SuppressionKind,
)
from dormouse.db.findings import NotFoundError as FindingNotFoundError
from dormouse.db.slugs import UNCATEGORIZED
from dormouse.gitio import GitTooOldError, require_git_version
from dormouse.lock import LockHeldError
from dormouse.progress import DotProgress, NoProgress
from dormouse.render import describe
from dormouse.report import Reporter
from dormouse.scheduler import Scheduler
from dormouse.server.app import create_app
from dormouse.services import (
    CheckResult,
    InventoryEntry,
    db_path,
    inventory,
    preview_digests,
    scan_tracked,
)
from dormouse.services import check as check_repos
from dormouse.services import digest as publish_digest
from dormouse.services import discover as discover_repos

TRUST_WARNING = (
    "warning: only track repos you trust. Scans read their committed manifests and git "
    "objects, and a hostile repo can make a scan very slow or exhaust memory."
)

app = typer.Typer(no_args_is_help=True, add_completion=False)
repos_app = typer.Typer(no_args_is_help=True, help="Discover, list and track repos.")
categories_app = typer.Typer(no_args_is_help=True, help="Repo categories.")
ignore_app = typer.Typer(no_args_is_help=True, help="Hide a finding until something changes.")
app.add_typer(repos_app, name="repos")
app.add_typer(categories_app, name="categories")
app.add_typer(ignore_app, name="ignore")


@dataclass
class Runtime:
    """Settings and database, opened on first use so ``--help`` stays fast and side-effect free."""

    config_path: Path | None
    _settings: Settings | None = None
    _engine: Engine | None = None

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            try:
                self._settings = load_settings(self.config_path)
            except FileNotFoundError as exc:
                typer.echo(f"error: config file not found: {exc}", err=True)
                raise typer.Exit(2) from exc
        return self._settings

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            self._engine = open_engine(db_path(self.settings))
        return self._engine


def runtime(ctx: typer.Context) -> Runtime:
    obj = ctx.obj
    assert isinstance(obj, Runtime)  # noqa: S101
    return obj


@contextmanager
def _git_guard() -> Iterator[None]:
    try:
        yield
    except GitTooOldError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc


EXIT_BUSY = 75
"""EX_TEMPFAIL: another run holds the lock; trying again later will work."""


@contextmanager
def _lock_guard() -> Iterator[None]:
    try:
        yield
    except LockHeldError as exc:
        typer.echo(f"skipped: {exc}", err=True)
        raise typer.Exit(EXIT_BUSY) from exc


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(_pkg_version("dormouse"))
        raise typer.Exit


@app.callback()
def main(
    ctx: typer.Context,
    *,
    config: Annotated[
        Path | None, typer.Option("--config", help="Path to a dormouse YAML config file.")
    ] = None,
    show_version: Annotated[
        bool, typer.Option("--version", callback=_version_callback, is_eager=True)
    ] = False,
) -> None:
    """Dormouse: dependency inventory for dormant repos."""
    del show_version
    ctx.obj = Runtime(config_path=config)


def _status(repo: RepoSummary) -> str:
    if repo.missing:
        return "missing"
    return "tracked" if repo.tracked else "untracked"


def _print_repos(repos: list[RepoSummary]) -> None:
    if not repos:
        typer.echo("(no repos)")
        return
    for repo in repos:
        typer.echo(f"{repo.identity}\t{_status(repo)}\t{repo.category or '-'}\t{repo.path or '-'}")


@repos_app.command("discover")
def repos_discover(ctx: typer.Context, host_path: str) -> None:
    """Find git repos under HOST_PATH and add them to the catalog (untracked)."""
    rt = runtime(ctx)
    root = os.path.abspath(Path(host_path).expanduser())  # noqa: PTH100
    with _git_guard():
        result = discover_repos(root, settings=rt.settings, engine=rt.engine, now=datetime.now(UTC))
    typer.echo(f"found {len(result.repos)} repos under {root}")
    for identity in result.duplicate_identities:
        typer.echo(f"warning: {identity} has several checkouts; the freshest is scanned", err=True)
    for warning in result.warnings:
        typer.echo(f"warning [{warning.code}] {warning.path}: {warning.message}", err=True)
    for path, error in result.failed:
        typer.echo(f"failed: {path}: {error}", err=True)
    _print_repos(result.repos)


@repos_app.command("list")
def repos_list(
    ctx: typer.Context,
    *,
    tracked: Annotated[bool, typer.Option("--tracked", help="Only tracked repos.")] = False,
    untracked: Annotated[bool, typer.Option("--untracked", help="Only untracked repos.")] = False,
) -> None:
    """List repos in the catalog."""
    if tracked and untracked:
        typer.echo("error: choose --tracked or --untracked, not both", err=True)
        raise typer.Exit(2)
    flag = True if tracked else (False if untracked else None)
    _print_repos(Catalog(runtime(ctx).engine).list_repos(tracked=flag))


def _resolve_ref(catalog: Catalog, ref: str) -> str:
    candidates = [ref, os.path.abspath(Path(ref).expanduser())]  # noqa: PTH100
    for candidate in candidates:
        try:
            return catalog.resolve_identity(candidate)
        except NotFoundError:
            continue
    typer.echo(f"error: no repo matches {ref!r}", err=True)
    raise typer.Exit(1)


@repos_app.command("track")
def repos_track(
    ctx: typer.Context,
    ref: str,
    category: Annotated[str, typer.Option("--category", help="Category name (created if new).")],
) -> None:
    """Track a repo (by identity or checkout path) under a category."""
    catalog = Catalog(runtime(ctx).engine)
    identity = _resolve_ref(catalog, ref)
    catalog.track(identity, category=category, now=datetime.now(UTC))
    typer.echo(TRUST_WARNING, err=True)
    typer.echo(f"tracking {identity} in {category}")


@repos_app.command("untrack")
def repos_untrack(ctx: typer.Context, ref: str) -> None:
    """Stop tracking a repo; its history is kept."""
    catalog = Catalog(runtime(ctx).engine)
    identity = _resolve_ref(catalog, ref)
    catalog.untrack(identity)
    typer.echo(f"untracked {identity}")


@categories_app.command("list")
def categories_list(ctx: typer.Context) -> None:
    """List categories with their repo counts."""
    categories = Catalog(runtime(ctx).engine).list_categories()
    if not categories:
        typer.echo("(no categories)")
    for category in categories:
        typer.echo(f"{category.name}\t{category.repo_count}\tfeed: {category.slug}")


@app.command("scan")
def scan(ctx: typer.Context) -> None:
    """Scan every tracked repo at its default-branch ref and store the snapshot.

    Only track and scan repos you trust: hostile repo content can make a scan very slow or
    exhaust memory.
    """
    rt = runtime(ctx)
    with _git_guard(), closing(_progress()) as progress:
        report = scan_tracked(
            settings=rt.settings, engine=rt.engine, now=datetime.now(UTC), progress=progress
        )
    typer.echo(
        f"scanned {report.scanned} repos ({report.changed} changed), "
        f"{len(report.missing)} missing, {len(report.failed)} failed"
    )
    for identity in report.missing:
        typer.echo(f"missing: {identity}", err=True)
    for identity, message in report.failed:
        typer.echo(f"failed: {identity}: {message}", err=True)
    if report.failed:
        raise typer.Exit(1)


def _print_check(result: CheckResult) -> None:
    if result.scan is not None:
        scan = result.scan
        typer.echo(
            f"scanned {scan.scanned} repos ({scan.changed} changed), "
            f"{len(scan.missing)} missing, {len(scan.failed)} failed"
        )
        for identity, message in scan.failed:
            typer.echo(f"failed: {identity}: {message}", err=True)
    for path, error in result.discover_failed:
        typer.echo(f"failed: {path}: {error}", err=True)
    report = result.check
    counts = report.counts
    typer.echo(
        f"checked {counts['packages']} packages, {counts['versions_queried']} versions against "
        f"OSV, {counts['images']} images"
    )
    coverage = ", ".join(f"{k} {v}" for k, v in sorted(report.coverage.items()))
    typer.echo(f"coverage: {coverage or 'no usages'}")
    typer.echo("sources: " + ", ".join(f"{k} {v}" for k, v in report.sources.items()))
    totals: Counter[str] = Counter()
    for changes in result.findings.values():
        totals.update({k: v for k, v in vars(changes).items() if v})
    typer.echo(
        f"findings in {len(result.findings)} repos: {totals['opened']} new, "
        f"{totals['changed']} changed, {totals['reopened']} reopened, {totals['resolved']} resolved"
    )
    if result.published:
        kinds = ", ".join(f"{n} {kind}" for kind, n in sorted(result.published.items()))
        typer.echo(f"published: {kinds}")
    if result.notes:
        typer.echo(f"{len(result.notes)} notes (e.g. constraints Dormouse cannot read):", err=True)
        for note in result.notes:
            typer.echo(f"note: {note}", err=True)
    for target, message in report.failed:
        typer.echo(f"failed: {target}: {message}", err=True)


def _progress() -> DotProgress | NoProgress:
    """Stage-by-stage progress on stderr, only when a person is watching a terminal."""
    return DotProgress(sys.stderr) if sys.stderr.isatty() else NoProgress()


@app.command("check")
def check_command(
    ctx: typer.Context,
    *,
    no_scan: Annotated[
        bool, typer.Option("--no-scan", help="Check the stored snapshots without rescanning.")
    ] = False,
) -> None:
    """Rescan tracked repos, then look up their packages, advisories, images and runtimes.

    Only package names whose origin is the public registry are sent to registries and OSV.
    """
    rt = runtime(ctx)
    with _git_guard(), _lock_guard(), closing(_progress()) as progress:
        result = check_repos(
            settings=rt.settings,
            engine=rt.engine,
            scan=not no_scan,
            now=datetime.now(UTC),
            progress=progress,
        )
    _print_check(result)
    if not result.ok:
        raise typer.Exit(1)


def _counts(usages: list[Usage]) -> str:
    packages = [u for u in usages if u.kind == "package"]
    direct = [u for u in packages if u.direct]
    dev = sum(1 for u in direct if u.scope == Scope.DEV)
    return (
        f"{len(packages)} packages: {len(direct)} direct ({dev} dev), "
        f"{len(packages) - len(direct)} transitive"
    )


def _usage_line(usage: Usage) -> str:
    if usage.kind == "image":
        label = usage.raw if usage.unresolved else f"{usage.name}:{usage.tag or '-'}"
        return f"  image {label}"
    if usage.kind == "runtime":
        shown = usage.version or usage.constraint or usage.raw or "?"
        return f"  runtime {usage.name} {shown} ({usage.role})"
    shown = usage.version or "-"
    constraint = f" [{usage.constraint}]" if usage.constraint else ""
    flags = "" if usage.scope == Scope.RUNTIME else f" ({usage.scope})"
    return f"  {usage.ecosystem} {usage.name} {shown}{constraint}{flags}"


def _print_snapshot(entry: InventoryEntry, *, show_all: bool) -> None:
    repo, snap = entry.repo, entry.snapshot
    typer.echo(f"== {repo.identity} [{repo.category or '-'}]")
    if snap is None:
        typer.echo("  (not scanned yet)")
        return
    typer.echo(
        f"  ref {snap.repo.ref_name} ({snap.repo.ref_rung}) @ {snap.sha[:10]}, "
        f"last commit {snap.last_commit_at:%Y-%m-%d}, scanned {snap.scanned_at:%Y-%m-%d}"
    )
    typer.echo(f"  {_counts(snap.usages)}")
    for manifest in snap.manifests:
        usages = [u for u in snap.usages if u.manifest_path == manifest.path]
        lock = f", lock {manifest.lockfile_path}" if manifest.lockfile_path else ""
        typer.echo(f"- {manifest.path} ({manifest.kind}{lock}): {_counts(usages)}")
        for usage in usages:
            if show_all or usage.direct:
                typer.echo(_usage_line(usage))
    for warning in snap.warnings:
        typer.echo(f"  warning [{warning.code}] {warning.path or '-'}: {warning.message}")


def _inventory_json(entries: list[InventoryEntry]) -> str:
    payload = [
        {
            "identity": e.repo.identity,
            "category": e.repo.category,
            "snapshot": json.loads(e.snapshot.model_dump_json()) if e.snapshot else None,
        }
        for e in entries
    ]
    return json.dumps(payload, indent=2)


@app.command("inventory")
def inventory_command(
    ctx: typer.Context,
    *,
    repo: Annotated[str | None, typer.Option("--repo", help="One repo (identity or path).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
    show_all: Annotated[bool, typer.Option("--all", help="Include transitive packages.")] = False,
) -> None:
    """Show what the tracked repos contain, from the latest stored snapshots."""
    rt = runtime(ctx)
    identity = _resolve_ref(Catalog(rt.engine), repo) if repo else None
    entries = inventory(rt.engine, identity=identity)
    if as_json:
        typer.echo(_inventory_json(entries))
        return
    if not entries:
        typer.echo("(no tracked repos)")
    for entry in entries:
        _print_snapshot(entry, show_all=show_all)


def _finding_line(finding: FindingView) -> str:
    flags = []
    if finding.resolved_at is not None:
        flags.append(f"resolved {finding.resolved_at:%Y-%m-%d}")
    if finding.suppressed_by is not None:
        hidden = finding.suppressed_by
        until = f" until {hidden.until:%Y-%m-%d}" if hidden.until else ""
        flags.append(f"{hidden.kind}{until}")
    if not finding.tracked:
        flags.append("untracked")
    suffix = f" [{'; '.join(flags)}]" if flags else ""
    return (
        f"#{finding.id}\t{finding.severity}\t{finding.type}\t{finding.repo}\t"
        f"{describe(finding)}{suffix}"
    )


@app.command("findings")
def findings_command(
    ctx: typer.Context,
    *,
    repo: Annotated[str | None, typer.Option("--repo", help="One repo (identity or path).")] = None,
    suppressed: Annotated[
        bool, typer.Option("--suppressed", help="Only findings hidden by a suppression.")
    ] = False,
    show_all: Annotated[
        bool, typer.Option("--all", help="Include resolved findings and suppressed ones.")
    ] = False,
) -> None:
    """List open findings (suppressed ones are hidden unless asked for)."""
    rt = runtime(ctx)
    identity = _resolve_ref(Catalog(rt.engine), repo) if repo else None
    found = FindingStore(rt.engine).findings(
        identity=identity, include_resolved=show_all, now=datetime.now(UTC)
    )
    if suppressed:
        found = [f for f in found if f.suppressed_by is not None and f.open]
    elif not show_all:
        found = [f for f in found if f.suppressed_by is None]
    if not found:
        typer.echo("(no findings)")
    for finding in found:
        typer.echo(_finding_line(finding))


def _suppress(ctx: typer.Context, finding_id: int, kind: SuppressionKind, days: int | None) -> None:
    store = FindingStore(runtime(ctx).engine)
    try:
        store.suppress(finding_id, kind, now=datetime.now(UTC), days=days)
    except FindingNotFoundError as exc:
        typer.echo(f"error: no finding #{finding_id}", err=True)
        raise typer.Exit(1) from exc
    except SuppressionError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command("snooze")
def snooze_command(ctx: typer.Context, finding_id: int, days: int) -> None:
    """Hide a finding for DAYS days (30 or 90 are typical)."""
    _suppress(ctx, finding_id, SuppressionKind.SNOOZE, days)
    typer.echo(f"snoozed #{finding_id} for {days} days")


@ignore_app.command("version")
def ignore_version_command(ctx: typer.Context, finding_id: int) -> None:
    """Hide a finding until a newer target version or another advisory appears."""
    _suppress(ctx, finding_id, SuppressionKind.IGNORE_VERSION, None)
    typer.echo(f"ignoring #{finding_id} until something new appears")


@ignore_app.command("package")
def ignore_package_command(ctx: typer.Context, finding_id: int) -> None:
    """Hide every finding about this finding's package in its repo, for good."""
    _suppress(ctx, finding_id, SuppressionKind.IGNORE_PACKAGE, None)
    typer.echo(f"ignoring the package of #{finding_id} in its repo")


@app.command("unsuppress")
def unsuppress_command(ctx: typer.Context, finding_id: int) -> None:
    """Remove every suppression hiding a finding."""
    try:
        removed = FindingStore(runtime(ctx).engine).unsuppress(finding_id)
    except FindingNotFoundError as exc:
        typer.echo(f"error: no finding #{finding_id}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"removed {removed} suppression(s) from #{finding_id}")


@app.command("report")
def report_command(
    ctx: typer.Context,
    *,
    repo: Annotated[str | None, typer.Option("--repo", help="One repo (identity or path).")] = None,
) -> None:
    """Per-repo state: security, end of life and drift, outdated packages, coverage."""
    rt = runtime(ctx)
    identity = _resolve_ref(Catalog(rt.engine), repo) if repo else None
    typer.echo(Reporter(rt.engine, rt.settings).report(identity, now=datetime.now(UTC)), nl=False)


def _feed_slug(catalog: Catalog, category: str) -> str:
    for known in catalog.list_categories():
        if category in {known.name, known.slug}:
            return known.slug
    if category == UNCATEGORIZED:
        return category
    typer.echo(f"error: no category {category!r}", err=True)
    raise typer.Exit(1)


@app.command("digest")
def digest_command(
    ctx: typer.Context,
    *,
    category: Annotated[
        str | None, typer.Option("--category", help="One category (name or feed slug).")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the digests instead; change nothing.")
    ] = False,
) -> None:
    """Build and publish each category's digest of what changed since its last one, now."""
    rt = runtime(ctx)
    now = datetime.now(UTC)
    if dry_run:
        try:
            engine = open_readonly(db_path(rt.settings))
        except NotMigratedError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from exc
        feed = _feed_slug(Catalog(engine), category) if category else None
        previews = preview_digests(settings=rt.settings, engine=engine, feed=feed, now=now)
        engine.dispose()
        typer.echo("\n".join(p.text for p in previews) if previews else "(no feeds)")
        return
    feed = _feed_slug(Catalog(rt.engine), category) if category else None
    with _lock_guard():
        published = publish_digest(settings=rt.settings, engine=rt.engine, feed=feed, now=now)
    count = published.get("digest", 0)
    typer.echo(f"published {count} digest{'' if count == 1 else 's'}")


GRACEFUL_SHUTDOWN_SECONDS = 5


@app.command("serve")
def serve_command(
    ctx: typer.Context,
    *,
    host: Annotated[
        str | None, typer.Option("--host", help="Bind address (default: server.host, 127.0.0.1).")
    ] = None,
    port: Annotated[int | None, typer.Option("--port", help="Port (default: server.port).")] = None,
) -> None:
    """Serve the feeds and digest pages, and run checks and digests on their schedules.

    Keep it bound to 127.0.0.1: only Host headers in server.allowed_hosts are answered, and
    there is no login.
    """
    rt = runtime(ctx)
    settings, engine = rt.settings, rt.engine
    with _git_guard():
        require_git_version()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    def run_check(now: datetime) -> bool:
        # Retry only when a whole source failed: one unreadable repo or package would
        # otherwise make every slot run four checks.
        result = check_repos(settings=settings, engine=engine, now=now)
        return SourceStatus.FAILED not in result.check.sources.values()

    def run_digest(feed: str, now: datetime) -> None:
        publish_digest(settings=settings, engine=engine, feed=feed, now=now)

    scheduler = Scheduler(engine, settings, run_check=run_check, run_digest=run_digest)
    uvicorn.run(
        create_app(settings, engine, background=scheduler),
        host=host or settings.server.host,
        port=port or settings.server.port,
        workers=1,  # the scheduler lives in this process
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
