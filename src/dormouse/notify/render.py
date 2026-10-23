"""Render a digest draft once, as HTML (feeds and pages) and plain text (CLI, dry runs).

The HTML uses inline styles only, since feed readers drop stylesheets, and is autoescaped;
links are re-checked with ``safe_url`` at render time.
"""

from dataclasses import dataclass

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from dormouse.notify.model import DigestDraft
from dormouse.report import text_block
from dormouse.urls import safe_url

ENVIRONMENT = Environment(
    loader=PackageLoader("dormouse", "templates"),
    autoescape=select_autoescape(enabled_extensions=("html.j2",), default=False),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
ENVIRONMENT.filters["safe_link"] = safe_url


@dataclass(frozen=True)
class Rendered:
    html: str
    text: str


def render(draft: DigestDraft) -> Rendered:
    html = ENVIRONMENT.get_template("digest.html.j2").render(draft=draft)
    body = "\n".join(text_block(b) for b in draft.blocks)
    return Rendered(html=html, text=f"{draft.title}\n\n{body}")
