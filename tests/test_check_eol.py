from datetime import UTC, date, datetime

import pytest
import respx
from pydantic import ValidationError

from dormouse.check.eol import (
    PRODUCTS_URL,
    fetch_eol,
    image_purl,
    match_cycle,
    package_purl,
    parse_products,
)
from dormouse.check.models import EolRelease
from dormouse.http import HttpClient, HttpError

T0 = datetime(2026, 1, 1, tzinfo=UTC)

# Shaped like endoflife.date's v1 /products/full response (trimmed, public data).
PAYLOAD = {
    "schema_version": "1.2.1",
    "total": 2,
    "result": [
        {
            "name": "nodejs",
            "label": "Node.js",
            "identifiers": [
                {"type": "purl", "id": "pkg:docker/library/node"},
                {"type": "repology", "id": "nodejs"},
            ],
            "releases": [
                {
                    "name": "20",
                    "eolFrom": "2026-04-30",
                    "isEol": True,
                    "latest": {"name": "20.19.5", "date": "2025-09-03"},
                },
                {"name": "24", "eolFrom": "2028-04-30", "isEol": False, "latest": None},
            ],
        },
        {
            "name": "laravel",
            "identifiers": [{"type": "purl", "id": "pkg:composer/laravel/framework"}],
            "releases": [{"name": "12", "eolFrom": None, "isEol": False}],
        },
    ],
}


def test_parse_products_flattens_releases_and_indexes_purls() -> None:
    releases, identifiers = parse_products(PAYLOAD, fetched_at=T0)
    assert releases[0] == EolRelease(
        product="nodejs",
        cycle="20",
        eol_from=date(2026, 4, 30),
        is_eol=True,
        latest="20.19.5",
        fetched_at=T0,
    )
    assert [(r.product, r.cycle, r.eol_from) for r in releases[1:]] == [
        ("nodejs", "24", date(2028, 4, 30)),
        ("laravel", "12", None),
    ]
    assert identifiers["pkg:docker/library/node"] == "nodejs"
    assert identifiers["pkg:composer/laravel/framework"] == "laravel"
    assert identifiers["pkg:docker/library/php"] == "php"
    assert "nodejs" not in identifiers


def test_a_changed_response_shape_raises() -> None:
    with pytest.raises(ValidationError):
        parse_products({"products": []}, fetched_at=T0)


@pytest.mark.parametrize(
    ("ecosystem", "name", "purl"),
    [
        ("npm", "vue", "pkg:npm/vue"),
        ("npm", "@angular/core", "pkg:npm/%40angular/core"),
        ("Packagist", "laravel/framework", "pkg:composer/laravel/framework"),
        ("PyPI", "django", "pkg:pypi/django"),
        ("docker", "php", None),
    ],
)
def test_package_purls_match_endoflife_identifiers(
    ecosystem: str, name: str, purl: str | None
) -> None:
    assert package_purl(ecosystem, name) == purl


def test_only_docker_hub_images_have_purls() -> None:
    assert image_purl("docker.io", "library/node") == "pkg:docker/library/node"
    assert image_purl("ghcr.io", "example/app") is None


def _release(product: str, cycle: str) -> EolRelease:
    return EolRelease(product=product, cycle=cycle, fetched_at=T0)


@pytest.mark.parametrize(
    ("version", "cycle"),
    [
        ("20.15.1", "20"),
        ("v20", "20"),
        ("8.2", "8.2"),
        ("8.2.7", "8.2"),
        ("8", None),
        ("7.4.33", None),
        ("", None),
    ],
)
def test_match_cycle_uses_the_longest_dotted_prefix(version: str, cycle: str | None) -> None:
    releases = [_release("x", "20"), _release("x", "8.2"), _release("x", "8.3")]
    found = match_cycle(releases, version)
    assert (found.cycle if found else None) == cycle


@respx.mock
def test_fetch_eol_downloads_and_parses_every_product(http_client: HttpClient) -> None:
    respx.get(PRODUCTS_URL).respond(json=PAYLOAD)
    releases, identifiers = fetch_eol(http_client, now=T0)
    assert len(releases) == 3
    assert identifiers["pkg:composer/laravel/framework"] == "laravel"


@respx.mock
def test_fetch_eol_raises_on_failure(http_client: HttpClient) -> None:
    respx.get(PRODUCTS_URL).respond(404)
    with pytest.raises(HttpError):
        fetch_eol(http_client, now=T0)
