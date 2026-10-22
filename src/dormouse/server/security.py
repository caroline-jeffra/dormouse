"""Protection for a local server without a login.

One ASGI middleware handles three things:
- it adds the security headers to every response, its own refusals included
- it answers only Host headers on the allowlist, which blocks DNS rebinding (feeds are not
  exempt)
- it allows only GET and HEAD, because nothing in v1 changes state over HTTP

Every router also depends on ``require_viewer``, a no-op today, so hosted mode can add a
login and feed tokens without touching the routes.
"""

from collections.abc import Iterable

from starlette.datastructures import MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = (
    ("content-security-policy", CSP),
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "no-referrer"),
    ("cross-origin-resource-policy", "same-origin"),
)
ALLOWED_METHODS = ("GET", "HEAD")


def require_viewer() -> None:
    """Who may read: anyone who reaches the server in v1 (localhost only, Host-checked)."""


def add_security_headers(headers: MutableHeaders) -> None:
    for name, value in SECURITY_HEADERS:
        headers.setdefault(name, value)


def host_name(header: str) -> str | None:
    """The host part of a Host header, lowercased, or None if it is malformed."""
    value = header.strip().lower()
    if not value or any(c in value for c in "@/\\ \t?#"):
        return None
    if value.startswith("["):  # IPv6 literal, optionally with a port
        end = value.find("]")
        if end < 0:
            return None
        host, rest = value[: end + 1], value[end + 1 :]
    else:
        host, _, port = value.partition(":")
        rest = f":{port}" if port or value.endswith(":") else ""
    if rest and not (rest.startswith(":") and rest[1:].isdigit()):
        return None
    return host.rstrip(".") or None


def _normalise(hosts: Iterable[str]) -> frozenset[str]:
    return frozenset(h.strip().lower().rstrip(".") for h in hosts)


class SecurityMiddleware:
    def __init__(self, app: ASGIApp, *, allowed_hosts: Iterable[str]) -> None:
        self._app = app
        self._allowed = _normalise(allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                add_security_headers(MutableHeaders(scope=message))
            await send(message)

        hosts = [v.decode("latin-1") for k, v in scope["headers"] if k == b"host"]
        host = host_name(hosts[0]) if len(hosts) == 1 else None
        if host is None or host not in self._allowed:
            response = PlainTextResponse("Invalid host header", status_code=400)
            await response(scope, receive, send_with_headers)
            return
        if scope["method"] not in ALLOWED_METHODS:
            response = PlainTextResponse(
                "Method not allowed",
                status_code=405,
                headers={"allow": ", ".join(ALLOWED_METHODS)},
            )
            await response(scope, receive, send_with_headers)
            return
        await self._app(scope, receive, send_with_headers)
