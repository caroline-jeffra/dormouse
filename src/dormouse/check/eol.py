"""endoflife.date: release cycles per product, and which packages and images map to a product.

Products are matched by purl, using the identifiers endoflife.date publishes, plus a few
aliases it lacks (the official ``php`` image) and Dormouse's own runtime product names.
"""

from collections.abc import Iterable
from datetime import date, datetime
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

from dormouse.check.models import EolRelease
from dormouse.contract.snapshot import (
    ECOSYSTEM_NPM,
    ECOSYSTEM_PACKAGIST,
    ECOSYSTEM_PYPI,
)
from dormouse.http import HttpClient

PRODUCTS_URL = "https://endoflife.date/api/v1/products/full"

# Dormouse's runtime ``product`` names (contract) -> endoflife.date product names.
RUNTIME_PRODUCTS = {"php": "php", "node": "nodejs", "python": "python"}

# Purls endoflife.date does not list but that clearly mean one of its products.
PURL_ALIASES = {
    "pkg:docker/library/php": "php",
    "pkg:docker/php": "php",
}

DOCKER_HUB = "docker.io"


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _Identifier(_Model):
    type: str
    id: str


class _Latest(_Model):
    name: str


class _Release(_Model):
    name: str
    eolFrom: date | None = None  # noqa: N815 - the API's field name
    isEol: bool = False  # noqa: N815 - the API's field name
    latest: _Latest | None = None


class _Product(_Model):
    name: str
    identifiers: list[_Identifier] = []
    releases: list[_Release] = []


class _Products(_Model):
    result: list[_Product]


def parse_products(
    payload: object, *, fetched_at: datetime
) -> tuple[list[EolRelease], dict[str, str]]:
    """Releases of every product, and a purl -> product index (raises on a changed shape)."""
    products = _Products.model_validate(payload)
    releases = [
        EolRelease(
            product=product.name,
            cycle=release.name,
            eol_from=release.eolFrom,
            is_eol=release.isEol,
            latest=release.latest.name if release.latest else None,
            fetched_at=fetched_at,
        )
        for product in products.result
        for release in product.releases
    ]
    identifiers = {
        ident.id: product.name
        for product in products.result
        for ident in product.identifiers
        if ident.type == "purl"
    }
    for purl, product_name in PURL_ALIASES.items():
        identifiers.setdefault(purl, product_name)
    return releases, identifiers


def package_purl(ecosystem: str, name: str) -> str | None:
    """The purl endoflife.date would use for a registry package, if the ecosystem has one."""
    if ecosystem == ECOSYSTEM_NPM:
        return f"pkg:npm/{quote(name, safe='/')}"
    if ecosystem == ECOSYSTEM_PACKAGIST:
        return f"pkg:composer/{name}"
    if ecosystem == ECOSYSTEM_PYPI:
        return f"pkg:pypi/{name}"
    return None


def image_purl(registry: str, repository: str) -> str | None:
    """The purl of a Docker Hub image; images elsewhere are not matched by purl."""
    return f"pkg:docker/{repository}" if registry == DOCKER_HUB else None


def match_cycle(releases: Iterable[EolRelease], version: str) -> EolRelease | None:
    """The release cycle a version belongs to: the longest dotted prefix that names a cycle.

    ``20.15.1`` matches cycle ``20`` (Node), ``8.2.7`` matches ``8.2`` (PHP). Granularity
    differs per product, so the most specific cycle wins.
    """
    by_cycle = {r.cycle: r for r in releases}
    parts = version.strip().removeprefix("v").split(".")
    for length in range(len(parts), 0, -1):
        found = by_cycle.get(".".join(parts[:length]))
        if found is not None:
            return found
    return None


def fetch_eol(client: HttpClient, *, now: datetime) -> tuple[list[EolRelease], dict[str, str]]:
    """Download every product's release cycles; raises ``HttpError`` or ``ValidationError``."""
    return parse_products(client.get_json(PRODUCTS_URL), fetched_at=now)
