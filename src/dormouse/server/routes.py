"""Read-only routes. Every one is a sync ``def`` (run in the threadpool, as the database
access is synchronous) and allows GET and HEAD only."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Engine

from dormouse.config import Settings
from dormouse.db.catalog import Catalog
from dormouse.db.slugs import SYSTEM
from dormouse.notify.render import ENVIRONMENT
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
