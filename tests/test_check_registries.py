from datetime import UTC, datetime

import pytest
import respx

from dormouse.check.models import TargetStatus
from dormouse.check.registries import (
    NPM_ABBREVIATED,
    RegistryShapeError,
    UnsupportedEcosystemError,
    expand_minified,
    fetch_package,
    normalise_name,
)
from dormouse.http import HttpClient, HttpError

T0 = datetime(2026, 1, 1, tzinfo=UTC)

# Shaped like repo.packagist.org/p2 (Composer 2 minified), public package, trimmed.
PACKAGIST = {
    "minified": "composer/2.0",
    "packages": {
        "monolog/monolog": [
            {
                "name": "monolog/monolog",
                "version": "3.1.0",
                "version_normalized": "3.1.0.0",
                "time": "2026-03-01T10:00:00+00:00",
                "source": {"url": "https://github.com/Seldaek/monolog.git", "type": "git"},
                "abandoned": False,
            },
            {
                "version": "3.1.0-RC1",
                "version_normalized": "3.1.0.0-RC1",
                "time": "2026-02-01T10:00:00+00:00",
            },
            {"version": "3.0.0", "version_normalized": "3.0.0.0", "time": "__unset"},
            {"version": "v2.9.9", "version_normalized": "2.9.9.0"},
        ]
    },
}


def test_expand_minified_inherits_and_unsets() -> None:
    expanded = expand_minified([{"a": 1, "b": 2}, {"b": 3}, {"a": "__unset"}])
    assert expanded == [{"a": 1, "b": 2}, {"a": 1, "b": 3}, {"b": 3}]


@respx.mock
def test_packagist_versions_latest_and_repository(http_client: HttpClient) -> None:
    respx.get("https://repo.packagist.org/p2/monolog/monolog.json").respond(json=PACKAGIST)
    state = fetch_package(http_client, "Packagist", "Monolog/Monolog", now=T0)
    assert (state.name, state.status, state.latest_stable) == (
        "monolog/monolog",
        TargetStatus.OK,
        "3.1.0",
    )
    # A leading "v" is dropped, as the lockfile parser does, so versions compare with usages.
    assert [v.version for v in state.versions] == ["2.9.9", "3.0.0", "3.1.0-RC1", "3.1.0"]
    by_version = {v.version: v for v in state.versions}
    assert by_version["3.1.0-RC1"].stable is False
    assert by_version["3.0.0"].released_at is None
    assert by_version["3.1.0"].released_at == datetime(2026, 3, 1, 10, tzinfo=UTC)
    assert state.repository_url == "https://github.com/Seldaek/monolog"
    assert (state.checked_at, state.abandoned) == (T0, False)


@respx.mock
def test_an_abandoned_packagist_package_is_flagged(http_client: HttpClient) -> None:
    doc = {"packages": {"acme/old": [{"version": "1.0.0", "abandoned": "acme/new"}]}}
    respx.get("https://repo.packagist.org/p2/acme/old.json").respond(json=doc)
    assert fetch_package(http_client, "Packagist", "acme/old", now=T0).abandoned is True


@respx.mock
def test_an_unknown_package_is_unresolvable_and_negative_cached(http_client: HttpClient) -> None:
    route = respx.get("https://repo.packagist.org/p2/acme/private-thing.json").respond(404)
    for _ in range(2):
        state = fetch_package(http_client, "Packagist", "acme/private-thing", now=T0)
        assert state.status == TargetStatus.UNRESOLVABLE
    assert route.call_count == 1


NPM = {
    "name": "@scope/pkg",
    "dist-tags": {"latest": "2.0.0", "next": "3.0.0-beta.1"},
    "versions": {
        "1.0.0": {"name": "@scope/pkg", "version": "1.0.0", "deprecated": "use 2"},
        "2.0.0": {"name": "@scope/pkg", "version": "2.0.0"},
        "2.1.0": {"name": "@scope/pkg", "version": "2.1.0"},
        "3.0.0-beta.1": {"name": "@scope/pkg", "version": "3.0.0-beta.1"},
    },
}


@respx.mock
def test_npm_uses_abbreviated_metadata_and_honours_the_latest_tag(http_client: HttpClient) -> None:
    route = respx.get("https://registry.npmjs.org/@scope%2Fpkg").respond(json=NPM)
    state = fetch_package(http_client, "npm", "@scope/pkg", now=T0)
    assert route.calls[0].request.headers["accept"] == NPM_ABBREVIATED
    assert state.latest_stable == "2.0.0"
    assert {v.version: v.deprecated for v in state.versions}["1.0.0"] is True
    assert [v.version for v in state.versions][-1] == "3.0.0-beta.1"


@respx.mock
def test_npm_latest_tag_on_a_prerelease_falls_back_to_the_newest_stable(
    http_client: HttpClient,
) -> None:
    doc = {**NPM, "dist-tags": {"latest": "3.0.0-beta.1"}}
    respx.get("https://registry.npmjs.org/@scope%2Fpkg").respond(json=doc)
    assert fetch_package(http_client, "npm", "@scope/pkg", now=T0).latest_stable == "2.1.0"


PYPI = {
    "info": {"project_urls": {"Source": "https://github.com/psf/requests"}, "home_page": None},
    "releases": {
        "2.31.0": [{"yanked": False, "upload_time_iso_8601": "2023-05-22T15:12:44.175Z"}],
        "2.32.0": [{"yanked": True, "upload_time_iso_8601": "2024-05-20T15:12:44Z"}],
        "2.32.1": [],
        "3.0.0rc1": [{"yanked": False}],
        "not a version": [{"yanked": False}],
    },
}


@respx.mock
def test_pypi_excludes_yanked_fileless_and_prereleases_from_latest(
    http_client: HttpClient,
) -> None:
    respx.get("https://pypi.org/pypi/requests/json").respond(json=PYPI)
    state = fetch_package(http_client, "PyPI", "Requests", now=T0)
    assert state.name == "requests"
    assert state.latest_stable == "2.31.0"
    yanked = {v.version: v.yanked for v in state.versions}
    assert yanked == {"2.31.0": False, "2.32.0": True, "2.32.1": True, "3.0.0rc1": False}
    assert state.repository_url == "https://github.com/psf/requests"


@pytest.mark.parametrize(
    ("ecosystem", "url", "body"),
    [
        ("PyPI", "https://pypi.org/pypi/requests/json", {"unexpected": True}),
        ("Packagist", "https://repo.packagist.org/p2/acme/x.json", {"packages": {}}),
        ("npm", "https://registry.npmjs.org/requests", {"versions": ["1.0.0"]}),
    ],
)
@respx.mock
def test_a_changed_response_shape_is_a_typed_error(
    http_client: HttpClient, ecosystem: str, url: str, body: object
) -> None:
    respx.get(url).respond(json=body)
    name = "acme/x" if ecosystem == "Packagist" else "requests"
    with pytest.raises(RegistryShapeError):
        fetch_package(http_client, ecosystem, name, now=T0)


@respx.mock
def test_a_server_error_raises(http_client: HttpClient) -> None:
    respx.get("https://pypi.org/pypi/requests/json").respond(500)
    with pytest.raises(HttpError):
        fetch_package(http_client, "PyPI", "requests", now=T0)


def test_unsupported_ecosystems_raise(http_client: HttpClient) -> None:
    with pytest.raises(UnsupportedEcosystemError):
        fetch_package(http_client, "docker", "php", now=T0)


@pytest.mark.parametrize(
    ("ecosystem", "name", "key"),
    [
        ("PyPI", "Foo_Bar.baz", "foo-bar-baz"),
        ("Packagist", "Acme/X", "acme/x"),
        ("npm", "Left-Pad", "Left-Pad"),
    ],
)
def test_normalise_name(ecosystem: str, name: str, key: str) -> None:
    assert normalise_name(ecosystem, name) == key


@respx.mock
def test_packagist_drops_a_non_http_source_url(http_client: HttpClient) -> None:
    doc = {
        "packages": {
            "acme/x": [{"version": "1.0.0", "source": {"url": "git@github.com:acme/x.git"}}]
        }
    }
    respx.get("https://repo.packagist.org/p2/acme/x.json").respond(json=doc)
    assert fetch_package(http_client, "Packagist", "acme/x", now=T0).repository_url is None


@respx.mock
def test_pypi_skips_unsafe_project_urls(http_client: HttpClient) -> None:
    doc = {
        **PYPI,
        "info": {
            "project_urls": {
                "Source": "javascript:alert(1)",
                "Repository": "https://example.com/\x1b[2Jx",
                "Code": "https://github.com/example/x",
            },
            "home_page": None,
        },
    }
    respx.get("https://pypi.org/pypi/x/json").respond(json=doc)
    assert fetch_package(http_client, "PyPI", "x", now=T0).repository_url == (
        "https://github.com/example/x"
    )


@respx.mock
def test_pypi_unsafe_home_page_is_dropped(http_client: HttpClient) -> None:
    doc = {**PYPI, "info": {"project_urls": None, "home_page": "file:///etc/passwd"}}
    respx.get("https://pypi.org/pypi/x/json").respond(json=doc)
    assert fetch_package(http_client, "PyPI", "x", now=T0).repository_url is None
