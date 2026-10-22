"""Read-only routes. Every one is a sync ``def`` (run in the threadpool, as the database
access is synchronous) and allows GET and HEAD only."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Engine

from dormouse.check.models import SourceStatus
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.db.catalog import Catalog
from dormouse.db.slugs import SYSTEM, UNCATEGORIZED
from dormouse.notify.channels import feed_digests, stored_digest
from dormouse.notify.render import ENVIRONMENT
from dormouse.server.atom import CONTENT_TYPE, MAX_ENTRIES, atom_feed
from dormouse.server.security import ALLOWED_METHODS, require_viewer

router = APIRouter(dependencies=[Depends(require_viewer)])
_METHODS = list(ALLOWED_METHODS)


def _engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


@router.api_route("/livez", methods=_METHODS)
def livez() -> JSONResponse:
    """Liveness only (the container healthcheck); ``/healthz`` reports check health."""
    return JSONResponse({"status": "ok"})


@router.api_route("/", methods=_METHODS, response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    categories = Catalog(_engine(request)).list_categories()
    feeds = [("Everything", "/feed.xml"), ("System", f"/feed/{SYSTEM}.xml")] + [
        (c.name, f"/feed/{c.slug}.xml") for c in categories
    ]
    html = ENVIRONMENT.get_template("index.html.j2").render(
        feeds=feeds, base_url=_settings(request).server.base_url
    )
    return HTMLResponse(html)


def _feed(request: Request, slug: str | None, title: str) -> Response:
    settings = _settings(request)
    digests = feed_digests(_engine(request), feed=slug, limit=MAX_ENTRIES)
    etag = f'"{digests[0].id if digests else 0}-{len(digests)}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"etag": etag})
    base = settings.server.base_url
    path = "/feed.xml" if slug is None else f"/feed/{slug}.xml"
    body = atom_feed(
        digests, feed_id=slug or "all", title=title, self_url=f"{base}{path}", base_url=base
    )
    return Response(body, media_type=CONTENT_TYPE, headers={"etag": etag})


@router.api_route("/feed.xml", methods=_METHODS)
def all_feed(request: Request) -> Response:
    return _feed(request, None, "dormouse")


@router.api_route("/feed/{slug}.xml", methods=_METHODS)
def category_feed(request: Request, slug: str) -> Response:
    known = {c.slug: c.name for c in Catalog(_engine(request)).list_categories()}
    if slug in {SYSTEM, UNCATEGORIZED}:
        return _feed(request, slug, f"dormouse: {slug}")
    if slug not in known:
        raise HTTPException(status_code=404)
    return _feed(request, slug, f"dormouse: {known[slug]}")


@router.api_route("/digests/{digest_id}", methods=_METHODS, response_class=HTMLResponse)
def digest_page(request: Request, digest_id: int) -> HTMLResponse:
    digest = stored_digest(_engine(request), digest_id)
    if digest is None:
        raise HTTPException(status_code=404)
    return HTMLResponse(ENVIRONMENT.get_template("digest_page.html.j2").render(digest=digest))


@router.api_route("/healthz", methods=_METHODS)
def healthz(request: Request) -> JSONResponse:
    """Check health: 503 before any check finished or while a whole source failed in the
    latest one; ``degraded`` (still 200) when only some lookups failed.

    Failures are reported as source names, never as messages, which can carry paths or URLs.
    """
    runs = [r for r in StateStore(_engine(request)).runs(limit=50) if r.finished_at]
    last = runs[0] if runs else None
    failed = sorted(k for k, v in last.sources.items() if v == SourceStatus.FAILED) if last else []
    clean = next(
        (r for r in runs if not r.error and SourceStatus.FAILED not in r.sources.values()), None
    )
    if last is None:
        status = "never-checked"
    elif failed:
        status = "failing"
    else:
        status = "degraded" if last.error else "ok"
    body = {
        "status": status,
        "last_check": last.finished_at.isoformat() if last and last.finished_at else None,
        "last_success": clean.finished_at.isoformat() if clean and clean.finished_at else None,
        "failed": failed,
    }
    healthy = status in {"ok", "degraded"}
    return JSONResponse(
        body, status_code=200 if healthy else 503, headers={"cache-control": "no-store"}
    )
