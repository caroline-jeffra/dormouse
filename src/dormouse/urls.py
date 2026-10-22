"""Checks for URLs that come from third parties (registry metadata) before they are shown."""

import unicodedata
from urllib.parse import urlsplit

MAX_URL_LENGTH = 2048


def safe_url(raw: object) -> str | None:
    """``raw`` if it is a plain http(s) URL safe to print or link, else None.

    Publishers set repository URLs freely, so a value may carry another scheme
    (``javascript:``), credentials, terminal escapes or bidi overrides that disguise the text.
    """
    if not isinstance(raw, str) or not raw or len(raw) > MAX_URL_LENGTH:
        return None
    if any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} or c.isspace() for c in raw):
        return None
    try:
        parts = urlsplit(raw)
        port = parts.port  # raises on a malformed port
    except ValueError:
        return None
    del port
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return raw
