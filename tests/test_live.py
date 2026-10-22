"""Live smoke test against the real public APIs, with public packages only.

Run before finishing a change to the check stage: ``DORMOUSE_NETWORK=1 uv run pytest -m network``.
It catches drift between the respx fixtures and what the services really return.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dormouse.check.eol import fetch_eol
from dormouse.check.images import TokenCache, fetch_image
from dormouse.check.models import TargetStatus
from dormouse.check.osv import fetch_advisory, fixed_in, query_versions
from dormouse.check.registries import fetch_package
from dormouse.http import HttpClient

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(os.environ.get("DORMOUSE_NETWORK") != "1", reason="DORMOUSE_NETWORK unset"),
]
NOW = datetime.now(UTC)


@pytest.fixture
def live(tmp_path: Path) -> Iterator[HttpClient]:
    with HttpClient(
        cache_dir=tmp_path / "cache",
        ttl=timedelta(hours=1),
        timeout=30,
        user_agent="dormouse-smoke",
    ) as client:
        yield client


@pytest.mark.parametrize(
    ("ecosystem", "name"),
    [
        ("npm", "left-pad"),
        ("npm", "@types/node"),
        ("Packagist", "monolog/monolog"),
        ("PyPI", "requests"),
    ],
)
def test_registries(live: HttpClient, ecosystem: str, name: str) -> None:
    state = fetch_package(live, ecosystem, name, now=NOW)
    assert state.status == TargetStatus.OK
    assert state.latest_stable
    assert len(state.versions) > 5


def test_osv_and_fixed_in(live: HttpClient) -> None:
    answers = query_versions(live, [("npm", "axios", "0.21.1"), ("PyPI", "django", "3.2.0")])
    axios = answers[("npm", "axios", "0.21.1")]
    assert axios
    advisory = fetch_advisory(live, sorted(axios)[0])
    assert advisory.affected
    assert any(fixed_in(fetch_advisory(live, i), "npm", "axios", "0.21.1") for i in axios)


def test_endoflife(live: HttpClient) -> None:
    releases, identifiers = fetch_eol(live, now=NOW)
    assert {"php", "nodejs", "python"} <= {r.product for r in releases}
    assert identifiers["pkg:composer/laravel/framework"] == "laravel"


@pytest.mark.parametrize(
    ("registry", "repository"), [("docker.io", "library/php"), ("ghcr.io", "linuxserver/nginx")]
)
def test_image_tags(live: HttpClient, registry: str, repository: str) -> None:
    state = fetch_image(live, registry, repository, now=NOW, tokens=TokenCache())
    assert state.status == TargetStatus.OK
    assert state.tags
