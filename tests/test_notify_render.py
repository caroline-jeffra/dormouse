import re
from pathlib import Path

from dormouse.check.models import Severity
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import Block, DigestDraft, Line, Section
from dormouse.notify.render import render

GOLDEN = Path(__file__).parent / "golden"


def _draft(kind: DigestKind) -> DigestDraft:
    return DigestDraft(
        kind=kind,
        feed="work",
        feed_name="work",
        category_id=1,
        title="work: 1 critical, 1 constraint bump across 2 repos",
        blocks=[
            Block(
                None,
                sections=(
                    Section(
                        "Security",
                        (
                            Line(
                                "axios in 2 repos",
                                Severity.CRITICAL,
                                children=(
                                    Line("example-org/api: axios 0.21.1 -> 0.21.4"),
                                    Line("example-org/app: axios 0.21.1 -> 0.21.4"),
                                ),
                            ),
                        ),
                    ),
                    Section(
                        "Constraint bumps",
                        (
                            Line(
                                "example-org/app: vue 2.7.0 -> 3.5.0",
                                link="https://github.com/vuejs/core",
                            ),
                        ),
                    ),
                ),
            ),
            Block(
                "Health",
                sections=(Section("Last checked", (Line("2026-06-01 00:00 UTC"),), inline=True),),
            ),
        ],
    )


def test_rendering_matches_the_golden_files() -> None:
    # Rendering does not depend on the kind: the builders decide what each kind contains.
    rendered = render(_draft(DigestKind.DIGEST))
    assert rendered.html == (GOLDEN / "digest.html").read_text()
    assert rendered.text == (GOLDEN / "digest.txt").read_text()


def test_html_uses_inline_styles_only() -> None:
    html = render(_draft(DigestKind.DIGEST)).html
    assert "<style" not in html
    assert "class=" not in html
    assert "<script" not in html


def test_hostile_text_is_escaped_and_unsafe_links_are_dropped() -> None:
    draft = DigestDraft(
        kind=DigestKind.DIGEST,
        feed="work",
        feed_name="work",
        category_id=1,
        title='<img src=x onerror="alert(1)">',
        blocks=[
            Block(
                "<b>repo</b>",
                ("meta <i>x</i>",),
                (
                    Section(
                        "S",
                        (
                            Line("<script>alert(1)</script>", link="javascript:alert(1)"),
                            Line("ok", link='https://example.com/"onmouseover=x'),
                        ),
                    ),
                ),
            )
        ],
    )
    rendered = render(draft)
    assert "<script>" not in rendered.html
    assert "<img" not in rendered.html
    assert "<b>repo" not in rendered.html
    assert "javascript:" not in rendered.html
    assert "onmouseover" not in rendered.html
    assert re.search(r"&lt;script&gt;alert\(1\)&lt;/script&gt;", rendered.html)
    assert "javascript:" not in rendered.text
