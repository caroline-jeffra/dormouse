"""Digest content as structure, so one draft renders to HTML (feeds, pages) and plain text."""

from dataclasses import dataclass, field

from dormouse.check.models import Severity
from dormouse.notify.kinds import DigestKind


@dataclass(frozen=True)
class Line:
    text: str
    severity: Severity | None = None
    link: str | None = None
    """An http(s) URL already checked with ``safe_url``."""
    children: tuple["Line", ...] = ()


@dataclass(frozen=True)
class Section:
    title: str
    lines: tuple[Line, ...]
    inline: bool = False
    """A one-line section shown as ``Title: text`` (the coverage line)."""


@dataclass(frozen=True)
class Block:
    """One heading's worth of content: a repo in a baseline, a part of a digest."""

    heading: str | None
    meta: tuple[str, ...] = ()
    sections: tuple[Section, ...] = ()


@dataclass
class DigestDraft:
    kind: DigestKind
    feed: str
    """The category slug, ``system`` or ``uncategorized``."""
    feed_name: str
    category_id: int | None
    title: str
    blocks: list[Block] = field(default_factory=list)
    finding_ids: list[int] = field(default_factory=list)
    """Findings this digest reports: marked published with it."""
    resolved_ids: list[int] = field(default_factory=list)
    """Resolutions marked published with it (shown, or quiet ones never shown)."""
    introduced: list[str] = field(default_factory=list)
    """Repos whose baseline this is."""
    notices_started: list[int] = field(default_factory=list)
    notices_cleared: list[int] = field(default_factory=list)
    max_severity: Severity | None = None
    counts: dict[str, int] = field(default_factory=dict)
    empty: bool = False
