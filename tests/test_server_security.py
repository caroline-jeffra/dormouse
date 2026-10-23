from collections.abc import Mapping
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from dormouse.server.routes import router
from dormouse.server.security import CSP, host_name, require_viewer
from tests.server_helpers import client, make_app


@pytest.fixture
def web(tmp_path: Path) -> TestClient:
    app = make_app(tmp_path)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("secret detail")

    return client(app)


ROUTES = ["/", "/livez"]


def _has_security_headers(headers: Mapping[str, str]) -> bool:
    expected = {
        "content-security-policy": CSP,
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "no-referrer",
        "cross-origin-resource-policy": "same-origin",
    }
    return all(headers.get(k) == v for k, v in expected.items())


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize(
    "host",
    ["evil.example", "localhost.evil.example", "localhost:80@evil", "localhost:", "[::1", ""],
)
def test_foreign_or_malformed_hosts_are_refused(web: TestClient, path: str, host: str) -> None:
    response = web.get(path, headers={"host": host})
    assert response.status_code == 400
    assert _has_security_headers(response.headers)


@pytest.mark.parametrize(
    "host", ["localhost", "localhost:8080", "LOCALHOST.", "127.0.0.1:9", "[::1]:8080"]
)
def test_allowed_hosts_with_any_port(web: TestClient, host: str) -> None:
    assert web.get("/livez", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_only_get_and_head_are_allowed(web: TestClient, method: str) -> None:
    response = web.request(method, "/livez")
    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD"
    assert _has_security_headers(response.headers)


def test_head_answers_without_a_body(web: TestClient) -> None:
    response = web.head("/livez")
    assert (response.status_code, response.content) == (200, b"")


@pytest.mark.parametrize(
    ("path", "status"), [("/livez", 200), ("/", 200), ("/nope", 404), ("/boom", 500)]
)
def test_security_headers_on_every_response(web: TestClient, path: str, status: int) -> None:
    response = web.get(path)
    assert response.status_code == status
    assert _has_security_headers(response.headers)
    assert "secret detail" not in response.text


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_no_api_docs(web: TestClient, path: str) -> None:
    assert web.get(path).status_code == 404


def test_every_route_depends_on_require_viewer() -> None:
    routes = [r for r in router.routes if isinstance(r, APIRoute)]
    assert routes
    for route in routes:
        calls = {d.call for d in route.dependant.dependencies}
        assert require_viewer in calls, route.path


def test_host_name_parsing() -> None:
    assert host_name("Example.COM:8080") == "example.com"
    assert host_name("[::1]:8080") == "[::1]"
    assert host_name("[::1]") == "[::1]"
    assert host_name("a:b:c") is None
    assert host_name("[::1]x") is None
