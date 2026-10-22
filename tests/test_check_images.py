from datetime import UTC, datetime

import httpx
import pytest
import respx

from dormouse.check.images import (
    MAX_PAGES,
    TokenCache,
    fetch_image,
    normalise_image,
    split_tag,
)
from dormouse.check.models import TargetStatus
from dormouse.http import HttpClient, HttpError


@pytest.mark.parametrize(
    ("tag", "numbers", "variant"),
    [
        ("8.2-fpm-alpine", (8, 2), "-fpm-alpine"),
        ("8.2.7", (8, 2, 7), ""),
        ("20-alpine3.19", (20,), "-alpine3.19"),
        ("3.12-slim-bookworm", (3, 12), "-slim-bookworm"),
        ("v1.2.3", (1, 2, 3), ""),
        ("1.25_build", (1, 25), "_build"),
    ],
)
def test_split_tag_reads_version_and_variant(
    tag: str, numbers: tuple[int, ...], variant: str
) -> None:
    split = split_tag(tag)
    assert split is not None
    assert (split.numbers, split.variant, split.tag) == (numbers, variant, tag)


@pytest.mark.parametrize("tag", ["latest", "alpine", "", "8.2fpm", "sha256-abc", "8..2"])
def test_tags_without_a_version_are_not_split(tag: str) -> None:
    assert split_tag(tag) is None


def test_same_variant_tags_order_by_numeric_version() -> None:
    tags = [split_tag(t) for t in ("8.10-fpm", "8.9-fpm", "8.2-fpm")]
    assert max(t for t in tags if t).tag == "8.10-fpm"


@pytest.mark.parametrize(
    ("registry", "repository", "key"),
    [
        (None, "php", ("docker.io", "library/php")),
        (None, "bitnami/redis", ("docker.io", "bitnami/redis")),
        ("index.docker.io", "PHP", ("docker.io", "library/php")),
        ("ghcr.io", "example/app", ("ghcr.io", "example/app")),
        ("registry.gitlab.example.com", "grp/img", ("registry.gitlab.example.com", "grp/img")),
    ],
)
def test_normalise_image(registry: str | None, repository: str, key: tuple[str, str]) -> None:
    assert normalise_image(registry, repository) == key


T0 = datetime(2026, 1, 1, tzinfo=UTC)
HUB = "https://hub.docker.com/v2/repositories/library/php/tags"


@respx.mock
def test_docker_hub_tags_are_paged_and_capped(http_client: HttpClient) -> None:
    pages = [
        httpx.Response(
            200,
            json={
                "results": [{"name": f"8.{i}-fpm"}],
                "next": f"{HUB}?page={i + 2}&page_size=100",
            },
        )
        for i in range(MAX_PAGES + 5)
    ]
    route = respx.get(url__startswith=HUB).mock(side_effect=pages)
    state = fetch_image(http_client, "docker.io", "library/php", now=T0, tokens=TokenCache())
    assert route.call_count == MAX_PAGES
    assert state.status == TargetStatus.OK
    assert len(state.tags) == MAX_PAGES
    assert (state.checked_at, state.last_attempt_at) == (T0, T0)


@respx.mock
def test_a_next_link_off_the_hub_api_is_not_followed(http_client: HttpClient) -> None:
    respx.get(url__startswith=HUB).respond(
        json={"results": [{"name": "8.3"}], "next": "https://evil.example.com/steal"}
    )
    state = fetch_image(http_client, "docker.io", "library/php", now=T0, tokens=TokenCache())
    assert state.tags == ("8.3",)


@respx.mock
def test_an_unknown_docker_hub_repo_is_unresolvable(http_client: HttpClient) -> None:
    respx.get(url__startswith="https://hub.docker.com/").respond(404)
    state = fetch_image(http_client, "docker.io", "nobody/none", now=T0, tokens=TokenCache())
    assert state.status == TargetStatus.UNRESOLVABLE


GHCR = "https://ghcr.io/v2/example/app/tags/list"
CHALLENGE = (
    'Bearer realm="https://ghcr.io/token",service="ghcr.io",scope="repository:example/app:pull"'
)


@respx.mock
def test_ghcr_uses_the_anonymous_token_flow_and_link_paging(http_client: HttpClient) -> None:
    def tags(request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != "Bearer tok":
            return httpx.Response(401, headers={"www-authenticate": CHALLENGE})
        if "last=" in str(request.url):
            return httpx.Response(200, json={"tags": ["1.1"]})
        link = '</v2/example/app/tags/list?n=1000&last=1.0>; rel="next"'
        return httpx.Response(200, json={"tags": ["1.0"]}, headers={"link": link})

    respx.get(url__startswith=GHCR).mock(side_effect=tags)
    token = respx.get(url__startswith="https://ghcr.io/token").respond(json={"token": "tok"})
    cache = TokenCache()
    state = fetch_image(http_client, "ghcr.io", "example/app", now=T0, tokens=cache)
    assert state.tags == ("1.0", "1.1")
    assert token.call_count == 1
    assert token.calls[0].request.url.params["scope"] == "repository:example/app:pull"
    assert cache.get(("ghcr.io", "repository:example/app:pull")) == "tok"


@respx.mock
def test_a_challenge_pointing_at_an_unknown_realm_is_not_followed(
    http_client: HttpClient,
) -> None:
    evil = 'Bearer realm="https://evil.example.com/token",service="x"'
    respx.get(url__startswith=GHCR).respond(401, headers={"www-authenticate": evil})
    other = respx.route(host="evil.example.com")
    state = fetch_image(http_client, "ghcr.io", "example/app", now=T0, tokens=TokenCache())
    assert state.status == TargetStatus.UNRESOLVABLE
    assert other.call_count == 0


@respx.mock
def test_a_private_image_is_unresolvable(http_client: HttpClient) -> None:
    respx.get(url__startswith=GHCR).respond(401, headers={"www-authenticate": CHALLENGE})
    respx.get(url__startswith="https://ghcr.io/token").respond(json={"token": "tok"})
    state = fetch_image(http_client, "ghcr.io", "example/app", now=T0, tokens=TokenCache())
    assert state.status == TargetStatus.UNRESOLVABLE


@respx.mock
def test_registries_outside_the_public_allowlist_are_never_contacted(
    http_client: HttpClient,
) -> None:
    state = fetch_image(
        http_client, "registry.gitlab.example.com", "grp/img", now=T0, tokens=TokenCache()
    )
    assert state.status == TargetStatus.UNRESOLVABLE
    assert not respx.calls


@respx.mock
def test_a_server_error_raises_so_the_last_state_is_kept(http_client: HttpClient) -> None:
    respx.get(url__startswith=HUB).respond(500)
    with pytest.raises(HttpError):
        fetch_image(http_client, "docker.io", "library/php", now=T0, tokens=TokenCache())
