"""Finding lifecycle and per-finding suppressions.

A finding is keyed by (repo, type, stable subject key). Each check, a repo's diff result is
applied: produced subjects are opened, refreshed or reopened; subjects the diff could not
evaluate (``unknown``) are left exactly as they are; every other open finding is resolved.
Suppressions never change findings: they filter what is shown, so removing one restores it.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from dormouse.check.models import Severity
from dormouse.db.models import FindingRow, RepoRow, SuppressionRow
from dormouse.diff.model import Candidate, DiffResult

_MATERIAL = "_material"
PENDING_BASELINE = timedelta(days=30)
"""How long a subject the baseline check could not evaluate still counts as baseline."""


class SuppressionKind(StrEnum):
    SNOOZE = "snooze"
    IGNORE_VERSION = "ignore-version"
    """Hidden until something new appears (a newer target, another advisory)."""
    IGNORE_PACKAGE = "ignore-package"
    """Every finding about this package in this repo, for good."""


class SuppressionError(ValueError):
    """The suppression cannot apply to that finding (e.g. ignore-package on a lockfile)."""


@dataclass(frozen=True)
class Changes:
    opened: int = 0
    reopened: int = 0
    changed: int = 0
    resolved: int = 0
    unchanged: int = 0


@dataclass(frozen=True)
class Suppression:
    id: int
    kind: SuppressionKind
    until: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class FindingView:
    id: int
    repo: str
    type: str
    key: str
    ecosystem: str | None
    name: str | None
    severity: Severity
    details: dict[str, Any]
    baseline: bool
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None
    changed_at: datetime
    change_summary: str | None
    suppressed_by: Suppression | None
    tracked: bool = True
    published_at: datetime | None = None
    """When a digest last carried it (set by the notify stage)."""
    resolution_published_at: datetime | None = None
    snooze_ended_at: datetime | None = None
    """The end of the latest snooze that has already run out: it is news again after that."""

    @property
    def open(self) -> bool:
        return self.resolved_at is None


class NotFoundError(LookupError):
    """No finding or suppression with that id."""


def _material(row: FindingRow) -> set[str]:
    return set(row.details.get(_MATERIAL, []))


def _aliases(details: dict[str, Any]) -> dict[str, set[str]]:
    """Each listed advisory id with every id it is also known by (vuln findings only)."""
    entries = details.get("advisories")
    if not isinstance(entries, list):
        return {}
    return {
        e["id"]: {e["id"], *e.get("aliases", [])}
        for e in entries
        if isinstance(e, dict) and isinstance(e.get("id"), str)
    }


def _known(material: set[str], details: dict[str, Any]) -> set[str]:
    """Every id the material already stands for, aliases included."""
    return material.union(*_aliases(details).values())


def _news(material: Iterable[str], details: dict[str, Any], known: set[str]) -> list[str]:
    """Material that is new: neither it nor any of its aliases was known before.

    OSV can list one vulnerability under several ids and the kept id can change between runs
    (a GHSA appearing next to a PYSEC), so a kept id counts as new only by alias overlap.
    """
    aliases = _aliases(details)
    return sorted(m for m in material if not aliases.get(m, {m}) & known)


def _subject(finding_type: str, key: str) -> str:
    return f"{finding_type} {key}"


def _live_pending(pending: dict[str, str], now: datetime) -> dict[str, str]:
    return {
        s: since
        for s, since in pending.items()
        if now - datetime.fromisoformat(since) <= PENDING_BASELINE
    }


def _details(candidate: Candidate) -> dict[str, Any]:
    return {**candidate.details, _MATERIAL: sorted(candidate.material)}


class FindingStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def apply(self, identity: str, result: DiffResult, *, now: datetime) -> Changes:
        """Apply one repo's diff result; idempotent for an identical result."""
        counts = dict.fromkeys(("opened", "reopened", "changed", "resolved", "unchanged"), 0)
        with Session(self._engine) as session, session.begin():
            repo = session.scalars(select(RepoRow).where(RepoRow.identity == identity)).one()
            first = repo.findings_checked_at is None
            pending = {} if first else _live_pending(repo.baseline_pending, now)
            rows = {
                (r.type, r.key): r
                for r in session.scalars(select(FindingRow).where(FindingRow.repo_id == repo.id))
            }
            produced = {c.subject: c for c in result.produced}
            for subject, candidate in produced.items():
                row = rows.get((str(subject[0]), subject[1]))
                if row is None:
                    baseline = first or _subject(*subject) in pending
                    session.add(self._new(repo.id, candidate, now, baseline=baseline))
                    counts["opened"] += 1
                else:
                    counts[self._refresh(row, candidate, now)] += 1
            unknown = {(str(t), k) for t, k in result.unknown}
            produced_keys = {(str(t), k) for t, k in produced}
            for row_subject, row in rows.items():
                if row.resolved_at is None and row_subject not in produced_keys | unknown:
                    row.resolved_at = now
                    row.resolution_published_at = None
                    counts["resolved"] += 1
            # Only subjects still unknown stay pending; the baseline check starts the list.
            unknown_subjects = {_subject(t, k) for t, k in unknown}
            if first:
                pending = dict.fromkeys(unknown_subjects, now.isoformat())
            repo.baseline_pending = {s: t for s, t in pending.items() if s in unknown_subjects}
            repo.findings_checked_at = now
        return Changes(**counts)

    @staticmethod
    def _new(repo_id: int, candidate: Candidate, now: datetime, *, baseline: bool) -> FindingRow:
        return FindingRow(
            repo_id=repo_id,
            type=str(candidate.type),
            key=candidate.key,
            ecosystem=candidate.ecosystem,
            name=candidate.name,
            severity=str(candidate.severity),
            details=_details(candidate),
            baseline=baseline,
            first_seen_at=now,
            last_seen_at=now,
            changed_at=now,
            change_summary="new",
        )

    @staticmethod
    def _refresh(row: FindingRow, candidate: Candidate, now: datetime) -> str:
        """Update a finding seen again; returns which counter it belongs to."""
        outcome = "unchanged"
        if row.resolved_at is not None:
            row.resolved_at = None
            row.resolution_published_at = None
            row.changed_at, row.change_summary = now, "reopened"
            outcome = "reopened"
        else:
            known = _known(_material(row), row.details)
            arrived = _news(candidate.material, dict(candidate.details), known)
            old = Severity(row.severity)
            if candidate.severity.rank > old.rank:
                row.changed_at, row.change_summary = now, f"severity {old} -> {candidate.severity}"
                outcome = "changed"
            elif arrived:
                row.changed_at, row.change_summary = now, "new: " + ", ".join(arrived)
                outcome = "changed"
        if candidate.severity != Severity(row.severity):
            row.severity_changed_at = now
        row.severity = str(candidate.severity)
        row.details = _details(candidate)
        row.last_seen_at = now
        return outcome

    # Suppressions

    def suppress(
        self,
        finding_id: int,
        kind: SuppressionKind,
        *,
        now: datetime,
        days: int | None = None,
    ) -> int:
        """Record a decision about one finding; replaces any earlier one of the same kind."""
        with Session(self._engine) as session, session.begin():
            finding = session.get(FindingRow, finding_id)
            if finding is None:
                raise NotFoundError(finding_id)
            row = SuppressionRow(repo_id=finding.repo_id, kind=str(kind), created_at=now)
            if kind == SuppressionKind.SNOOZE:
                if days is None or days <= 0:
                    raise SuppressionError("a snooze needs a positive number of days")
                row.until = now + timedelta(days=days)
            if kind == SuppressionKind.IGNORE_PACKAGE:
                if not finding.ecosystem or not finding.name:
                    raise SuppressionError(f"a {finding.type} finding is not about one package")
                row.ecosystem, row.name = finding.ecosystem, finding.name
            else:
                row.finding_type, row.finding_key = finding.type, finding.key
                row.version_snapshot = {
                    "material": sorted(_material(finding)),
                    "known": sorted(_known(_material(finding), finding.details)),
                    "severity": finding.severity,
                }
            for old in self._matching(session, finding, include_package=False):
                if old.kind == row.kind:
                    session.delete(old)
            session.add(row)
            session.flush()
            return row.id

    def unsuppress(self, finding_id: int) -> int:
        """Remove every suppression hiding this finding; returns how many were removed."""
        with Session(self._engine) as session, session.begin():
            finding = session.get(FindingRow, finding_id)
            if finding is None:
                raise NotFoundError(finding_id)
            removed = list(self._matching(session, finding, include_package=True))
            for row in removed:
                session.delete(row)
            return len(removed)

    @staticmethod
    def _matching(
        session: Session, finding: FindingRow, *, include_package: bool
    ) -> Iterable[SuppressionRow]:
        for row in session.scalars(
            select(SuppressionRow).where(SuppressionRow.repo_id == finding.repo_id)
        ):
            same_finding = (row.finding_type, row.finding_key) == (finding.type, finding.key)
            same_package = (
                include_package
                and row.kind == SuppressionKind.IGNORE_PACKAGE
                and (row.ecosystem, row.name) == (finding.ecosystem, finding.name)
            )
            if same_finding or same_package:
                yield row

    @staticmethod
    def _active(row: SuppressionRow, finding: FindingRow, now: datetime) -> bool:
        if row.kind == SuppressionKind.SNOOZE:
            return row.until is not None and row.until > now
        if row.kind == SuppressionKind.IGNORE_VERSION:
            # Resurfaces as soon as something arrives that was not there when it was ignored,
            # or the finding becomes more severe than it was (an EOL date passing, a re-score).
            snapshot = row.version_snapshot
            ignored_at = Severity(snapshot.get("severity", finding.severity))
            known = set(snapshot.get("material", [])) | set(snapshot.get("known", []))
            quiet = not _news(_material(finding), finding.details, known)
            return quiet and Severity(finding.severity).rank <= ignored_at.rank
        return True

    # Reading

    def findings(
        self, *, identity: str | None = None, include_resolved: bool = False, now: datetime
    ) -> list[FindingView]:
        """Findings with the suppression (if any) currently hiding each one.

        Untracked repos keep their findings (tracking again restores them) but are left out
        unless ``identity`` names one.
        """
        with Session(self._engine) as session:
            query = select(FindingRow, RepoRow.identity, RepoRow.tracked).join(
                RepoRow, RepoRow.id == FindingRow.repo_id
            )
            if identity is not None:
                query = query.where(RepoRow.identity == identity)
            else:
                query = query.where(RepoRow.tracked.is_(True))
            if not include_resolved:
                query = query.where(FindingRow.resolved_at.is_(None))
            views = []
            ordered = query.order_by(RepoRow.identity, FindingRow.id)
            for row, repo, tracked in session.execute(ordered):
                matching = list(self._matching(session, row, include_package=True))
                hiding = next((s for s in matching if self._active(s, row, now)), None)
                ended = [
                    s.until
                    for s in matching
                    if s.kind == SuppressionKind.SNOOZE and s.until is not None and s.until <= now
                ]
                view = _view(row, repo, hiding, tracked=tracked)
                views.append(replace(view, snooze_ended_at=max(ended, default=None)))
            return views


def _view(
    row: FindingRow, repo: str, hiding: SuppressionRow | None, *, tracked: bool
) -> FindingView:
    details = {k: v for k, v in row.details.items() if k != _MATERIAL}
    return FindingView(
        id=row.id,
        repo=repo,
        type=row.type,
        key=row.key,
        ecosystem=row.ecosystem,
        name=row.name,
        severity=Severity(row.severity),
        details=details,
        baseline=row.baseline,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        resolved_at=row.resolved_at,
        changed_at=row.changed_at,
        change_summary=row.change_summary,
        suppressed_by=(
            Suppression(hiding.id, SuppressionKind(hiding.kind), hiding.until, hiding.created_at)
            if hiding
            else None
        ),
        tracked=tracked,
        published_at=row.published_at,
        resolution_published_at=row.resolution_published_at,
    )
