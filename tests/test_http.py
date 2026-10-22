import gzip
import json
import stat
import threading
from collections.abc import Iterator
from datetime import timedelta
from email.utils import formatdate
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from dormouse.http import HttpClient, HttpError, HttpTimeoutError, TooLargeError

URL = "https://registry.example.com/pkg"
T0 = 1_700_000_000.0
UA = "dormouse-test/1"


class FakeTime:
    """Wall clock plus monotonic clock; ``sleep`` records the delay and advances both."""

    def __init__(self, *, advance: bool = True) -> None:
        self.wall = T0
        self.mono = 0.0
        self.advance = advance
        self.sleeps: list[float] = []
        self._lock = threading.Lock()

    def clock(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.sleeps.append(seconds)
            if self.advance:
                self.mono += seconds
                self.wall += seconds


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


def make_client(tmp_path: Path, fake_time: FakeTime, **overrides: Any) -> HttpClient:
    kwargs: dict[str, Any] = {
        "cache_dir": tmp_path / "cache",
        "ttl": timedelta(hours=6),
        "timeout": 5.0,
        "user_agent": UA,
        "default_interval": 0.0,
        "clock": fake_time.clock,
        "monotonic": fake_time.monotonic,
        "sleep": fake_time.sleep,
        "rng": lambda: 0.0,
    }
    kwargs.update(overrides)
    return HttpClient(**kwargs)


@pytest.fixture
def client(tmp_path: Path, fake_time: FakeTime) -> Iterator[HttpClient]:
    with make_client(tmp_path, fake_time) as http:
        yield http


def entries(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "cache").glob("*.json"))


# --- basics ---------------------------------------------------------------------------------


def test_get_json_sends_user_agent_and_returns_body(
    client: HttpClient, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).respond(200, json={"a": 1})
    assert client.get_json(URL) == {"a": 1}
    assert route.calls.last.request.headers["user-agent"] == UA


def test_response_headers_are_lower_cased(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.get(URL).respond(200, headers={"X-Thing": "v"}, content=b"raw")
    response = client.request("GET", URL)
    assert response.status == 200
    assert response.headers["x-thing"] == "v"
    assert response.content == b"raw"
    assert response.from_cache is False


def test_get_json_raises_on_404_with_status(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.get(URL).respond(404)
    with pytest.raises(HttpError) as info:
        client.get_json(URL)
    assert info.value.status == 404
    assert info.value.url == URL


def test_get_json_rejects_invalid_json(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.get(URL).respond(200, content=b"<html>")
    with pytest.raises(HttpError):
        client.get_json(URL)


def test_auth_challenge_is_returned_not_raised(client: HttpClient, mock: respx.MockRouter) -> None:
    route = mock.get(URL).respond(401, headers={"WWW-Authenticate": 'Bearer realm="x"'})
    response = client.request("GET", URL)
    assert response.status == 401
    assert response.headers["www-authenticate"] == 'Bearer realm="x"'
    assert route.call_count == 1


def test_pool_limits_cover_pool_size(tmp_path: Path, fake_time: FakeTime) -> None:
    with make_client(tmp_path, fake_time, pool_size=16) as http:
        assert http.pool_limits.max_connections is not None
        assert http.pool_limits.max_connections >= 16
        assert http.pool_limits.max_keepalive_connections is not None
        assert http.pool_limits.max_keepalive_connections >= 16


# --- cache ----------------------------------------------------------------------------------


def test_second_get_is_served_from_cache(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path
) -> None:
    route = mock.get(URL).respond(200, json={"a": 1})
    assert client.request("GET", URL).from_cache is False
    cached = client.request("GET", URL)
    assert cached.from_cache is True
    assert cached.json() == {"a": 1}
    assert cached.headers["content-type"] == "application/json"
    assert route.call_count == 1
    assert len(entries(tmp_path)) == 1


def test_cache_survives_a_new_client(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).respond(200, json={"a": 1})
    with make_client(tmp_path, fake_time) as first:
        first.get_json(URL)
    with make_client(tmp_path, fake_time) as second:
        assert second.get_json(URL) == {"a": 1}
    assert route.call_count == 1


def test_cache_false_bypasses_read_and_write(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path
) -> None:
    route = mock.get(URL).respond(200, json={})
    client.get_json(URL, cache=False)
    client.get_json(URL, cache=False)
    assert route.call_count == 2
    assert entries(tmp_path) == []


def test_expired_entry_is_refetched(
    client: HttpClient, mock: respx.MockRouter, fake_time: FakeTime
) -> None:
    route = mock.get(URL).respond(200, json={})
    client.get_json(URL)
    fake_time.wall += timedelta(hours=6).total_seconds() - 1
    client.get_json(URL)
    assert route.call_count == 1
    fake_time.wall += 2
    client.get_json(URL)
    assert route.call_count == 2


def test_404_is_cached_for_the_negative_ttl(
    client: HttpClient, mock: respx.MockRouter, fake_time: FakeTime
) -> None:
    route = mock.get(URL).respond(404)
    assert client.request("GET", URL).status == 404
    cached = client.request("GET", URL)
    assert (cached.status, cached.from_cache) == (404, True)
    with pytest.raises(HttpError):
        client.get_json(URL)
    assert route.call_count == 1
    fake_time.wall += 3601
    client.request("GET", URL)
    assert route.call_count == 2


@pytest.mark.parametrize("status", [201, 204, 401, 403, 410])
def test_only_200_and_404_are_cached(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path, status: int
) -> None:
    route = mock.get(URL).respond(status)
    client.request("GET", URL)
    client.request("GET", URL)
    assert route.call_count == 2
    assert entries(tmp_path) == []


def test_cache_key_ignores_auth_but_not_accept(client: HttpClient, mock: respx.MockRouter) -> None:
    route = mock.get(URL).respond(200, json={})
    client.get_json(URL, headers={"Authorization": "Bearer one"})
    client.get_json(URL, headers={"Authorization": "Bearer two"})
    assert route.call_count == 1
    client.get_json(URL, headers={"Accept": "application/vnd.x+json"})
    assert route.call_count == 2
    client.get_json(URL, headers={"accept": "application/vnd.x+json"})
    assert route.call_count == 2


def test_cache_key_includes_method_and_body(client: HttpClient, mock: respx.MockRouter) -> None:
    route = mock.post(URL).respond(200, json={})
    client.request("POST", URL, json={"q": 1})
    client.request("POST", URL, json={"q": 1})
    assert route.call_count == 1
    client.request("POST", URL, json={"q": 2})
    assert route.call_count == 2
    get_route = mock.get(URL).respond(200, json={})
    client.request("GET", URL)
    assert get_route.call_count == 1


def test_cache_files_are_private(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path
) -> None:
    mock.get(URL).respond(200, json={})
    client.get_json(URL)
    assert stat.S_IMODE((tmp_path / "cache").stat().st_mode) == 0o700
    [entry] = entries(tmp_path)
    assert stat.S_IMODE(entry.stat().st_mode) == 0o600
    assert b"Authorization" not in entry.read_bytes()
    assert list((tmp_path / "cache").iterdir()) == [entry]


@pytest.mark.parametrize("garbage", [b"", b"{not json", b'{"status": 200}', b"[]"])
def test_corrupt_entry_is_a_miss(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path, garbage: bytes
) -> None:
    route = mock.get(URL).respond(200, json={"a": 1})
    client.get_json(URL)
    [entry] = entries(tmp_path)
    entry.write_bytes(garbage)
    assert client.get_json(URL) == {"a": 1}
    assert route.call_count == 2
    assert json.loads(entry.read_bytes())["status"] == 200


def test_partial_entry_is_a_miss(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path
) -> None:
    route = mock.get(URL).respond(200, json={"a": 1})
    client.get_json(URL)
    [entry] = entries(tmp_path)
    raw = entry.read_bytes()
    entry.write_bytes(raw[: len(raw) // 2])
    assert client.get_json(URL) == {"a": 1}
    assert route.call_count == 2


def test_concurrent_writers_leave_a_readable_entry(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    workers = 8
    barrier = threading.Barrier(workers)
    counter = iter(range(1000))
    lock = threading.Lock()

    def respond(request: httpx.Request) -> httpx.Response:
        with lock:
            n = next(counter)
        barrier.wait(timeout=10)
        return httpx.Response(200, json={"n": n, "pad": "x" * 50_000})

    mock.get(URL).mock(side_effect=respond)
    with make_client(tmp_path, fake_time, pool_size=workers) as http:
        results: list[Any] = []

        def work() -> None:
            results.append(http.get_json(URL))

        threads = [threading.Thread(target=work) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert len(results) == workers
    assert list((tmp_path / "cache").iterdir()) == entries(tmp_path)
    assert len(entries(tmp_path)) == 1
    with make_client(tmp_path, fake_time) as fresh:
        response = fresh.request("GET", URL)
    assert response.from_cache is True
    assert response.json()["n"] in range(workers)


# --- rate limiting --------------------------------------------------------------------------


def test_requests_to_one_host_are_spaced(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).respond(200, json={})
    with make_client(tmp_path, fake_time, host_intervals={"registry.example.com": 2.0}) as http:
        http.get_json(URL, cache=False)
        http.get_json(URL, cache=False)
        http.get_json(URL, cache=False)
    assert fake_time.sleeps == [2.0, 2.0]


def test_rate_limit_spacing_across_threads(tmp_path: Path, mock: respx.MockRouter) -> None:
    frozen = FakeTime(advance=False)
    mock.get(URL).respond(200, json={})
    other = "https://other.example.com/x"
    mock.get(other).respond(200, json={})
    workers = 6
    with make_client(
        tmp_path, frozen, host_intervals={"registry.example.com": 1.0}, default_interval=0.0
    ) as http:
        threads = [
            threading.Thread(target=http.get_json, args=(URL,), kwargs={"cache": False})
            for _ in range(workers)
        ] + [threading.Thread(target=http.get_json, args=(other,), kwargs={"cache": False})]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    # Each thread reserved a distinct slot (0, 1, ..., 5); the first one needs no sleep and the
    # other host is not held back.
    assert sorted(frozen.sleeps) == [1.0, 2.0, 3.0, 4.0, 5.0]


def test_limiter_sleeps_outside_its_lock(tmp_path: Path, mock: respx.MockRouter) -> None:
    frozen = FakeTime(advance=False)
    mock.get(URL).respond(200, json={})
    other = "https://other.example.com/x"
    mock.get(other).respond(200, json={})
    blocked = threading.Event()
    release = threading.Event()

    def sleep(seconds: float) -> None:
        blocked.set()
        assert release.wait(timeout=10)

    with make_client(
        tmp_path, frozen, host_intervals={"registry.example.com": 5.0}, sleep=sleep
    ) as http:
        http.get_json(URL, cache=False)
        waiter = threading.Thread(target=http.get_json, args=(URL,), kwargs={"cache": False})
        waiter.start()
        assert blocked.wait(timeout=10)
        # While one thread sleeps for its slot, another host is still served.
        assert http.get_json(other, cache=False) == {}
        release.set()
        waiter.join()


def test_retries_pass_back_through_the_limiter(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json={})])
    with make_client(tmp_path, fake_time, host_intervals={"registry.example.com": 1.0}) as http:
        assert http.get_json(URL) == {}
    # backoff 0.25s (base 0.5 with jitter at its floor), then the limiter waits out the rest of
    # the 1s slot.
    assert fake_time.sleeps == [0.25, 0.75]


# --- retries --------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retryable_statuses_are_retried(
    client: HttpClient, mock: respx.MockRouter, status: int
) -> None:
    route = mock.get(URL).mock(side_effect=[httpx.Response(status), httpx.Response(200, json=1)])
    assert client.get_json(URL) == 1
    assert route.call_count == 2


def test_backoff_is_exponential_jittered_and_capped(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).respond(500)
    with (
        make_client(
            tmp_path, fake_time, max_retries=6, max_retry_after=4.0, rng=lambda: 1.0
        ) as http,
        pytest.raises(HttpError) as info,
    ):
        http.get_json(URL)
    assert info.value.status == 500
    assert route.call_count == 7
    assert fake_time.sleeps == [0.5, 1.0, 2.0, 4.0, 4.0, 4.0]


def test_jitter_scales_the_backoff(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).respond(500)
    with (
        make_client(tmp_path, fake_time, max_retries=2, rng=lambda: 0.5) as http,
        pytest.raises(HttpError),
    ):
        http.get_json(URL)
    assert fake_time.sleeps == [0.375, 0.75]


def test_retry_after_seconds_is_honoured_and_capped(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(429, headers={"Retry-After": "3600"}),
            httpx.Response(200, json={}),
        ]
    )
    with make_client(tmp_path, fake_time, max_retry_after=60.0) as http:
        http.get_json(URL)
    assert fake_time.sleeps == [7.0, 60.0]


def test_retry_after_http_date_is_honoured(
    client: HttpClient, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": formatdate(T0 + 12, usegmt=True)}),
            httpx.Response(503, headers={"Retry-After": formatdate(T0 - 100, usegmt=True)}),
            httpx.Response(200, json={}),
        ]
    )
    client.get_json(URL)
    # A date in the past means retry now.
    assert fake_time.sleeps == [12.0, 0.0]


def test_unparseable_retry_after_falls_back_to_backoff(
    client: HttpClient, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).mock(
        side_effect=[
            httpx.Response(503, headers={"Retry-After": "soon"}),
            httpx.Response(200, json={}),
        ]
    )
    client.get_json(URL)
    assert fake_time.sleeps == [0.25]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
def test_client_errors_are_not_retried(
    client: HttpClient, mock: respx.MockRouter, status: int
) -> None:
    route = mock.get(URL).respond(status)
    assert client.request("GET", URL).status == status
    assert route.call_count == 1


def test_transport_errors_are_retried(client: HttpClient, mock: respx.MockRouter) -> None:
    route = mock.get(URL).mock(
        side_effect=[httpx.ConnectError("refused"), httpx.Response(200, json={})]
    )
    assert client.get_json(URL) == {}
    assert route.call_count == 2


def test_exhausted_transport_errors_raise_http_error(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).mock(side_effect=httpx.ConnectError("refused"))
    with make_client(tmp_path, fake_time, max_retries=2) as http, pytest.raises(HttpError) as info:
        http.get_json(URL)
    assert not isinstance(info.value, HttpTimeoutError)
    assert info.value.status is None
    assert route.call_count == 3


@pytest.mark.parametrize("error", [httpx.ConnectTimeout, httpx.ReadTimeout])
def test_timeouts_raise_after_retries(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter, error: type[Exception]
) -> None:
    route = mock.get(URL).mock(side_effect=error("slow"))
    with (
        make_client(tmp_path, fake_time, max_retries=3) as http,
        pytest.raises(HttpTimeoutError) as info,
    ):
        http.get_json(URL)
    assert info.value.url == URL
    assert route.call_count == 4


def test_post_json_is_retried_and_never_cached(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path
) -> None:
    route = mock.post(URL).mock(
        side_effect=[
            httpx.Response(502),
            httpx.Response(200, json={"r": 1}),
            httpx.Response(200, json={"r": 2}),
        ]
    )
    assert client.post_json(URL, {"q": 1}) == {"r": 1}
    assert client.post_json(URL, {"q": 1}) == {"r": 2}
    assert route.call_count == 3
    sent = route.calls.last.request
    assert json.loads(sent.content) == {"q": 1}
    assert sent.headers["content-type"] == "application/json"
    assert entries(tmp_path) == []


def test_post_json_raises_on_error_status(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.post(URL).respond(400)
    with pytest.raises(HttpError) as info:
        client.post_json(URL, {})
    assert info.value.status == 400


# --- size cap -------------------------------------------------------------------------------


def test_body_over_the_cap_is_refused(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).respond(200, content=b"x" * 2048)
    with make_client(tmp_path, fake_time, max_bytes=1024) as http, pytest.raises(TooLargeError):
        http.get_json(URL)
    assert route.call_count == 1
    assert entries(tmp_path) == []


def test_body_at_the_cap_is_accepted(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    mock.get(URL).respond(200, content=b"x" * 1024)
    with make_client(tmp_path, fake_time, max_bytes=1024) as http:
        assert len(http.request("GET", URL).content) == 1024


def test_gzip_bomb_hits_the_decoded_size_cap(
    tmp_path: Path, fake_time: FakeTime, mock: respx.MockRouter
) -> None:
    bomb = gzip.compress(b"0" * 5_000_000)
    assert len(bomb) < 10_000
    mock.get(URL).respond(200, content=bomb, headers={"Content-Encoding": "gzip"})
    with (
        make_client(tmp_path, fake_time, max_bytes=1_000_000) as http,
        pytest.raises(TooLargeError),
    ):
        http.request("GET", URL)


def test_corrupt_compressed_body_is_an_http_error(
    client: HttpClient, mock: respx.MockRouter
) -> None:
    route = mock.get(URL).mock(
        return_value=httpx.Response(
            200, stream=httpx.ByteStream(b"not gzip at all"), headers={"Content-Encoding": "gzip"}
        )
    )
    with pytest.raises(HttpError):
        client.request("GET", URL)
    assert route.call_count == 1


# --- redirects ------------------------------------------------------------------------------


def test_https_redirects_are_followed(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.get(URL).respond(301, headers={"Location": "/moved"})
    mock.get("https://registry.example.com/moved").respond(
        302, headers={"Location": "https://cdn.example.com/final"}
    )
    mock.get("https://cdn.example.com/final").respond(200, json={"ok": True})
    assert client.get_json(URL) == {"ok": True}


def test_redirect_to_http_is_refused(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.get(URL).respond(302, headers={"Location": "http://registry.example.com/plain"})
    plain = mock.get("http://registry.example.com/plain").respond(200, json={})
    with pytest.raises(HttpError):
        client.get_json(URL)
    assert plain.call_count == 0


def test_too_many_redirects_are_refused(client: HttpClient, mock: respx.MockRouter) -> None:
    for i in range(10):
        mock.get(f"https://registry.example.com/r{i}").respond(
            302, headers={"Location": f"/r{i + 1}"}
        )
    with pytest.raises(HttpError):
        client.get_json("https://registry.example.com/r0")


def test_five_redirects_are_allowed(client: HttpClient, mock: respx.MockRouter) -> None:
    for i in range(5):
        mock.get(f"https://registry.example.com/r{i}").respond(
            302, headers={"Location": f"/r{i + 1}"}
        )
    mock.get("https://registry.example.com/r5").respond(200, json=5)
    assert client.get_json("https://registry.example.com/r0") == 5


def test_auth_is_dropped_on_cross_host_redirect(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.get(URL).respond(307, headers={"Location": "https://cdn.example.com/blob"})
    final = mock.get("https://cdn.example.com/blob").respond(200, json={})
    client.get_json(URL, headers={"Authorization": "Bearer secret"})
    assert "authorization" not in final.calls.last.request.headers


def test_303_switches_post_to_get(client: HttpClient, mock: respx.MockRouter) -> None:
    mock.post(URL).respond(303, headers={"Location": "/result"})
    result = mock.get("https://registry.example.com/result").respond(200, json={"done": 1})
    assert client.post_json(URL, {"q": 1}) == {"done": 1}
    assert result.calls.last.request.content == b""


def test_a_200_that_is_not_json_is_never_cached(
    client: HttpClient, mock: respx.MockRouter, tmp_path: Path
) -> None:
    portal = "<html>Sign in to the hotel wifi</html>"
    route = mock.get(URL).mock(
        side_effect=[httpx.Response(200, text=portal), httpx.Response(200, json={"a": 1})]
    )
    with pytest.raises(HttpError):
        client.get_json(URL)
    assert entries(tmp_path) == []
    assert client.get_json(URL) == {"a": 1}
    assert route.call_count == 2
