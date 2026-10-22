"""The FastAPI application: one engine, read-only routes, the scheduler in its lifespan."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import Engine
from starlette.datastructures import MutableHeaders

from dormouse.config import Settings
from dormouse.server.routes import router
from dormouse.server.security import SecurityMiddleware, add_security_headers

log = logging.getLogger(__name__)


class Background(Protocol):
    """Something that runs alongside the server (the scheduler)."""

    def start(self) -> None: ...

    def stop(self) -> None: ...


def create_app(
    settings: Settings, engine: Engine, *, background: Background | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if background is not None:
            background.start()
        try:
            yield
        finally:
            if background is not None:
                background.stop()

    app = FastAPI(
        title="dormouse", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings
    app.state.engine = engine
    app.include_router(router)
    app.add_middleware(SecurityMiddleware, allowed_hosts=settings.server.allowed_hosts)

    @app.exception_handler(Exception)
    async def server_error(_request: Request, exc: Exception) -> PlainTextResponse:
        # Starlette sends this from outside every middleware, so add the headers here too.
        log.error("unhandled error", exc_info=exc)
        response = PlainTextResponse("Internal server error", status_code=500)
        add_security_headers(MutableHeaders(raw=response.raw_headers))
        return response

    return app
