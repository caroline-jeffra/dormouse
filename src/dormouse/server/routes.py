"""Read-only routes. Every one is a sync ``def`` (run in the threadpool, as the database
access is synchronous) and allows GET and HEAD only."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Engine

from dormouse.config import Settings
from dormouse.db.catalog import Catalog
from dormouse.db.slugs import SYSTEM, UNCATEGORIZED
from dormouse.notify.channels import feed_digests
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
