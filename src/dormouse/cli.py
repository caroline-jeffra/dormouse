"""Command line interface: a thin layer over ``dormouse.services``."""

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import Engine

from dormouse.config import Settings, load_settings
from dormouse.db.catalog import Catalog, NotFoundError, RepoSummary
from dormouse.db.engine import open_engine
from dormouse.services import db_path
from dormouse.services import discover as discover_repos

app = typer.Typer(no_args_is_help=True, add_completion=False)
repos_app = typer.Typer(no_args_is_help=True, help="Discover, list and track repos.")
categories_app = typer.Typer(no_args_is_help=True, help="Repo categories.")
app.add_typer(repos_app, name="repos")
app.add_typer(categories_app, name="categories")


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
    result = discover_repos(root, settings=rt.settings, engine=rt.engine, now=datetime.now(UTC))
    typer.echo(f"found {len(result.repos)} repos under {root}")
    for identity in result.duplicate_identities:
        typer.echo(f"warning: {identity} has several checkouts; the freshest is scanned", err=True)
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
        typer.echo(f"{category.name}\t{category.repo_count}")
