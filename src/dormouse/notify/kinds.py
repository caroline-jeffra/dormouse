"""Digest kinds, shared by the settings (channel filters) and the notify stage."""

from enum import StrEnum


class DigestKind(StrEnum):
    BASELINE = "baseline"
    """The per-repo state report published right after a repo's first check."""
    DIGEST = "digest"
    """What changed in one category, on its schedule."""
    ALERT = "alert"
    """Findings at or above the immediate severity, right after a check."""
    SYSTEM = "system"
    """Dormouse's own news: new repos, failures, unresolvable packages, downtime."""
