"""What is due for publishing: findings a reader has not been told about yet.

A finding is news when no digest has carried it, when it changed materially after the last
one did, or when a snooze on it ran out after that. A resolution is news only for a finding
a reader was told about; others are marked quietly. Suppressed findings are never news and
never marked, so lifting the suppression brings them back.
"""

from dataclasses import dataclass, field

from dormouse.db.findings import FindingView


@dataclass(frozen=True)
class Due:
    new: list[FindingView] = field(default_factory=list)
    """Open findings to report: never published, changed since, or resurfaced."""
    resolved: list[FindingView] = field(default_factory=list)
    """Resolved findings a reader was told about, whose resolution is not yet reported."""
    quiet: list[FindingView] = field(default_factory=list)
    """Resolved findings never reported: their resolution is marked without being shown."""


def is_new(finding: FindingView) -> bool:
    if not finding.open or finding.suppressed_by is not None:
        return False
    published = finding.published_at
    if published is None or finding.changed_at > published:
        return True
    return finding.snooze_ended_at is not None and finding.snooze_ended_at > published


def due(findings: list[FindingView]) -> Due:
    result = Due()
    for finding in findings:
        if not finding.tracked:
            continue
        if is_new(finding):
            result.new.append(finding)
        elif not finding.open and finding.resolution_published_at is None:
            told = finding.published_at is not None and finding.suppressed_by is None
            (result.resolved if told else result.quiet).append(finding)
    return result
