"""URL slugs for categories: their feed is served at ``/feed/<slug>.xml``."""

import re
from collections.abc import Collection

SYSTEM = "system"
UNCATEGORIZED = "uncategorized"
RESERVED = frozenset({SYSTEM, UNCATEGORIZED})
"""Feeds that are not categories; a category with one of these names gets a suffix."""
MAX_SLUG_LENGTH = 60

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    slug = _NOT_SLUG.sub("-", name.lower()).strip("-")[:MAX_SLUG_LENGTH].strip("-")
    return slug or "category"


def unique_slug(name: str, taken: Collection[str]) -> str:
    """``slugify(name)``, suffixed ``-2``, ``-3`` ... until it is neither taken nor reserved."""
    base = slugify(name)
    slug, n = base, 1
    while slug in taken or slug in RESERVED:
        n += 1
        slug = f"{base}-{n}"
    return slug
