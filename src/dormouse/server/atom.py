"""Atom 1.0 documents for the digests a feed carries.

Entry ids are stable (``tag:dormouse,2026:digest/<id>``) and content is the stored HTML,
escaped as ``type="html"``. ``updated`` is the newest entry's, never the time of the request,
so a reader polling an unchanged feed sees no change.
"""

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime

from dormouse.notify.channels import StoredDigest

ATOM_NS = "http://www.w3.org/2005/Atom"
TAG = "tag:dormouse,2026:"
MAX_ENTRIES = 52
EMPTY_FEED_UPDATED = datetime(2026, 1, 1, tzinfo=UTC)
CONTENT_TYPE = "application/atom+xml; charset=utf-8"

ET.register_namespace("", ATOM_NS)
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def _clean(text: str) -> str:
    """Drop characters XML 1.0 cannot carry; serialising them would give unparseable output."""
    return _NOT_XML.sub("", text)


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _add(parent: ET.Element, tag: str, text: str | None = None, **attrs: str) -> ET.Element:
    element = ET.SubElement(parent, f"{{{ATOM_NS}}}{tag}", attrs)
    if text is not None:
        element.text = _clean(text)
    return element


def atom_feed(
    digests: Sequence[StoredDigest], *, feed_id: str, title: str, self_url: str, base_url: str
) -> bytes:
    """``digests`` newest first."""
    root = ET.Element(f"{{{ATOM_NS}}}feed")
    _add(root, "id", f"{TAG}feed/{feed_id}")
    _add(root, "title", title)
    updated = digests[0].created_at if digests else EMPTY_FEED_UPDATED
    _add(root, "updated", _rfc3339(updated))
    author = _add(root, "author")
    _add(author, "name", "dormouse")
    _add(root, "link", rel="self", type="application/atom+xml", href=self_url)
    _add(root, "link", rel="alternate", type="text/html", href=f"{base_url}/")
    for digest in digests[:MAX_ENTRIES]:
        entry = _add(root, "entry")
        _add(entry, "id", f"{TAG}digest/{digest.id}")
        _add(entry, "title", digest.title)
        _add(entry, "updated", _rfc3339(digest.created_at))
        _add(entry, "published", _rfc3339(digest.created_at))
        _add(entry, "category", term=str(digest.kind))
        _add(
            entry, "link", rel="alternate", type="text/html", href=f"{base_url}/digests/{digest.id}"
        )
        _add(entry, "content", digest.html, type="html")
    document: bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return document
