"""The one HTTP client for registry lookups: cached, rate-limited per host, retrying.

Responses are untrusted: bodies are capped by decoded size (so a gzip bomb cannot exhaust
memory) and redirects are followed only to https. The cache never keys on, or stores, auth
headers. Time, sleeping and jitter are injected so behaviour is deterministic under test.
"""

import base64
import hashlib
import json as jsonlib
import os
import random
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx

MAX_REDIRECTS = 5
BACKOFF_BASE = 0.5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CACHEABLE_STATUSES = frozenset({200, 404})
# Only these response headers are kept in a cache entry; anything else (cookies, auth
# challenges) is never written to disk.
_CACHED_HEADERS = ("content-type", "etag", "last-modified", "link")
# Dropped when a redirect leaves the original host.
_AUTH_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
_ENTRY_VERSION = 1


class HttpError(Exception):
    """A request failed: an error status after retries, a refused redirect, or bad JSON."""

    def __init__(self, message: str, *, url: str, status: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status = status


class TooLargeError(HttpError):
    """The decoded response body exceeded the size cap."""


class HttpTimeoutError(HttpError):
    """The request kept timing out after all retries."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]  # keys lower-cased
    content: bytes
    from_cache: bool

    def json(self) -> Any:
        return jsonlib.loads(self.content)


class _RateLimiter:
    """Per-host minimum spacing. A slot is reserved under the lock; the wait happens outside."""

    def __init__(
        self,
        intervals: Mapping[str, float],
        default: float,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self._intervals = dict(intervals)
        self._default = default
        self._monotonic = monotonic
        self._sleep = sleep
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        interval = self._intervals.get(host, self._default)
        with self._lock:
            now = self._monotonic()
            slot = max(now, self._next.get(host, now))
            self._next[host] = slot + interval
        if slot > now:
            self._sleep(slot - now)


class _Cache:
    """One JSON file per key, written atomically; anything unreadable is a miss."""

    def __init__(self, directory: Path) -> None:
        self._dir = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)

    def _path(self, key: str) -> Path:
        return self._dir / f"{key}.json"

    def load(self, key: str) -> tuple[float, int, dict[str, str], bytes] | None:
        try:
            entry = jsonlib.loads(self._path(key).read_bytes())
            fetched_at = entry["fetched_at"]
            status = entry["status"]
            headers = entry["headers"]
            body = base64.b64decode(entry["body"], validate=True)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if (
            entry.get("v") != _ENTRY_VERSION
            or not isinstance(fetched_at, int | float)
            or not isinstance(status, int)
            or not isinstance(headers, dict)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items())
        ):
            return None
        return float(fetched_at), status, headers, body

    def store(self, key: str, fetched_at: float, response: HttpResponse) -> None:
        entry = {
            "v": _ENTRY_VERSION,
            "fetched_at": fetched_at,
            "status": response.status,
            "headers": {k: v for k, v in response.headers.items() if k in _CACHED_HEADERS},
            "body": base64.b64encode(response.content).decode("ascii"),
        }
        # mkstemp creates the file 0600 with a unique name, so concurrent writers of one key
        # never share a temp file and the last os.replace wins with a complete entry.
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(jsonlib.dumps(entry).encode())
            Path(tmp).replace(self._path(key))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _cache_key(method: str, url: str, body: bytes, accept: str) -> str:
    parts = [method.upper(), url, hashlib.sha256(body).hexdigest(), accept]
    return hashlib.sha256(jsonlib.dumps(parts).encode()).hexdigest()


def _lower(headers: Mapping[str, str] | None) -> dict[str, str]:
    return {k.lower(): v for k, v in (headers or {}).items()}


class HttpClient:
    """Thread-safe: one instance is shared by all lookup worker threads."""

    def __init__(  # noqa: PLR0913  (keyword-only knobs, all injectable for tests)
        self,
        *,
        cache_dir: Path,
        ttl: timedelta,
        timeout: float,
        user_agent: str,
        max_bytes: int = 32 * 1024 * 1024,
        negative_ttl: timedelta = timedelta(hours=1),
        host_intervals: Mapping[str, float] | None = None,
        default_interval: float = 0.1,
        max_retries: int = 4,
        max_retry_after: float = 60.0,
        pool_size: int = 8,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._cache = _Cache(cache_dir)
        self._ttl = ttl.total_seconds()
        self._negative_ttl = negative_ttl.total_seconds()
        self._max_bytes = max_bytes
        self._max_retries = max_retries
        self._max_retry_after = max_retry_after
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        self._limiter = _RateLimiter(host_intervals or {}, default_interval, monotonic, sleep)
        self.pool_limits = httpx.Limits(
            max_connections=pool_size, max_keepalive_connections=pool_size
        )
        if transport is None:
            transport = httpx.HTTPTransport(limits=self.pool_limits)
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": user_agent},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json: Any = None,
        cache: bool = True,
    ) -> HttpResponse:
        """Send one request (with retries); non-retryable error statuses are returned.

        Raises ``HttpError`` once retries are exhausted or a redirect is refused,
        ``TooLargeError`` for an oversized body and ``HttpTimeoutError`` for timeouts.
        """
        method = method.upper()
        sent = _lower(headers)
        body = b""
        if json is not None:
            body = jsonlib.dumps(json, separators=(",", ":")).encode()
            sent.setdefault("content-type", "application/json")
        key = _cache_key(method, url, body, sent.get("accept", ""))
        if cache:
            hit = self._cached(key)
            if hit is not None:
                return hit
        response = self._with_retries(method, url, sent, body)
        # Every source Dormouse reads is a JSON API: a 200 that is not JSON (a captive portal,
        # a proxy error page) is passed on but never cached, so it cannot stick for a TTL.
        if cache and response.status in _CACHEABLE_STATUSES and _cacheable_body(response):
            self._cache.store(key, self._clock(), response)
        return response

    def get_json(
        self, url: str, *, headers: Mapping[str, str] | None = None, cache: bool = True
    ) -> Any:
        """GET and decode JSON; any non-2xx status (404 included) raises ``HttpError``."""
        return _decode(self.request("GET", url, headers=headers, cache=cache), url)

    def post_json(self, url: str, json: Any, *, headers: Mapping[str, str] | None = None) -> Any:
        """POST JSON and decode the reply; never cached, retried like a GET."""
        return _decode(self.request("POST", url, headers=headers, json=json, cache=False), url)

    def _cached(self, key: str) -> HttpResponse | None:
        entry = self._cache.load(key)
        if entry is None:
            return None
        fetched_at, status, headers, body = entry
        ttl = self._negative_ttl if status == 404 else self._ttl
        age = self._clock() - fetched_at
        if not 0 <= age < ttl:
            return None
        return HttpResponse(status, headers, body, from_cache=True)

    def _with_retries(
        self, method: str, url: str, headers: dict[str, str], body: bytes
    ) -> HttpResponse:
        attempt = 0
        while True:
            try:
                response = self._follow(method, url, headers, body)
            except httpx.TimeoutException as exc:
                if attempt >= self._max_retries:
                    raise HttpTimeoutError(f"timed out: {exc}", url=url) from exc
                delay = self._backoff(attempt)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise HttpError(f"transport error: {exc}", url=url) from exc
                delay = self._backoff(attempt)
            except httpx.HTTPError as exc:  # e.g. a corrupt compressed body: not retryable
                raise HttpError(f"bad response: {exc}", url=url) from exc
            else:
                if response.status != 429 and response.status < 500:
                    return response
                if attempt >= self._max_retries:
                    raise HttpError(
                        f"HTTP {response.status} after {attempt + 1} attempts",
                        url=url,
                        status=response.status,
                    )
                retry_after = self._retry_after(response.headers.get("retry-after"))
                delay = self._backoff(attempt) if retry_after is None else retry_after
            self._sleep(delay)
            attempt += 1

    def _backoff(self, attempt: int) -> float:
        capped = min(self._max_retry_after, BACKOFF_BASE * 2.0**attempt)
        return capped * (0.5 + 0.5 * self._rng())

    def _retry_after(self, value: str | None) -> float | None:
        if value is None:
            return None
        value = value.strip()
        if value.isdigit():
            seconds = float(value)
        else:
            try:
                when = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
            seconds = when.timestamp() - self._clock()
        return min(max(seconds, 0.0), self._max_retry_after)

    def _follow(self, method: str, url: str, headers: dict[str, str], body: bytes) -> HttpResponse:
        current = httpx.URL(url)
        for _ in range(MAX_REDIRECTS + 1):
            response = self._send(method, current, headers, body)
            location = response.headers.get("location")
            if response.status not in _REDIRECT_STATUSES or location is None:
                return response
            target = current.join(location)
            if target.scheme != "https":
                raise HttpError(f"refused non-https redirect ({target.scheme})", url=url)
            if target.host != current.host:
                headers = {k: v for k, v in headers.items() if k not in _AUTH_HEADERS}
            if response.status == 303 or (response.status in (301, 302) and method == "POST"):
                method, body = "GET", b""
                headers = {k: v for k, v in headers.items() if k != "content-type"}
            current = target
        raise HttpError(f"more than {MAX_REDIRECTS} redirects", url=url)

    def _send(
        self, method: str, url: httpx.URL, headers: dict[str, str], body: bytes
    ) -> HttpResponse:
        self._limiter.wait(url.host)
        with self._client.stream(method, url, headers=headers, content=body or None) as raw:
            chunks: list[bytes] = []
            total = 0
            for chunk in raw.iter_bytes():
                total += len(chunk)
                if total > self._max_bytes:
                    raise TooLargeError(
                        f"response body over {self._max_bytes} bytes",
                        url=str(url),
                        status=raw.status_code,
                    )
                chunks.append(chunk)
            return HttpResponse(
                raw.status_code,
                {k.lower(): v for k, v in raw.headers.items()},
                b"".join(chunks),
                from_cache=False,
            )


def _cacheable_body(response: HttpResponse) -> bool:
    if response.status != 200:
        return True
    try:
        jsonlib.loads(response.content)
    except ValueError:
        return False
    return True


def _decode(response: HttpResponse, url: str) -> Any:
    if not 200 <= response.status < 300:
        raise HttpError(f"HTTP {response.status}", url=url, status=response.status)
    try:
        return response.json()
    except ValueError as exc:
        raise HttpError(f"invalid JSON: {exc}", url=url, status=response.status) from exc
