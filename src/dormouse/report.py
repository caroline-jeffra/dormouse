"""The per-repo state view (the baseline report): plain text, or blocks for a digest.

Organised per repo: security first, then end of life and drift, then outdated packages and
images, then what could not be checked and any parse warnings.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Engine

from dormouse.check.coverage import Bucket, bucket, package_key, public_packages
from dormouse.check.models import PackageState, TargetStatus
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.contract.snapshot import Snapshot, Usage
from dormouse.db.catalog import Catalog, RepoSummary
from dormouse.db.findings import FindingStore, FindingView
from dormouse.db.snapshots import SnapshotStore
from dormouse.notify.model import Block, Line, Section
from dormouse.policy import activity_mode, effective_policy
from dormouse.render import describe
from dormouse.urls import safe_url

TOP_BUMPS = 5
_ORDER = ("critical", "high", "moderate", "low")


def _rank(finding: FindingView) -> int:
    return _ORDER.index(str(finding.severity))


def staleness(snapshot: Snapshot, stale_days: int, now: datetime) -> tuple[str, bool]:
    """The "as of last fetch" label, and whether the ref is stale."""
    fetched = snapshot.last_fetch_at
    if fetched is None:
        return "as of last fetch: never fetched ⚠", True
    stale = now - fetched > timedelta(days=stale_days)
    return f"as of last fetch: {fetched:%Y-%m-%d}" + (" ⚠ stale" if stale else ""), stale


def eol_rollup(findings: list[FindingView]) -> list[Line]:
    """One line per product, headlined by its worst source."""
    by_product: dict[str, list[FindingView]] = defaultdict(list)
    for finding in findings:
        by_product[finding.details["product"]].append(finding)
    lines = []
    for _product, group in sorted(by_product.items()):
        group.sort(key=lambda f: (_rank(f), f.details.get("eol_from") or ""))
        worst, others = group[0], group[1:]
        text = describe(worst)
        if others:
            text += "; also " + "; ".join(
                f"{o.details['source']} {o.details['declared']}" for o in others
            )
        lines.append(Line(text, worst.severity))
    return lines


def severity_lines(findings: Iterable[FindingView]) -> list[Line]:
    return [Line(describe(f), f.severity) for f in findings]


def bump_line(finding: FindingView) -> Line:
    return Line(describe(finding), link=safe_url(finding.details.get("link")))


def _coverage(
    usages: list[Usage], public: set[tuple[str, str]], packages: dict[tuple[str, str], PackageState]
) -> str:
    counts: Counter[str] = Counter()
    for usage in usages:
        where = bucket(usage, public)
        if usage.kind == "package" and where in {Bucket.CHECKED, Bucket.DECLARED_ONLY}:
            state = packages.get(package_key(usage))
            if state is not None and state.status == TargetStatus.UNRESOLVABLE:
                where = Bucket.UNRESOLVABLE
            elif (
                state is None
                or state.checked_at is None
                or (state.error_at is not None and state.error_at > state.checked_at)
            ):
                where = Bucket.FAILED  # never looked up, or the last lookup failed
        counts[str(where)] += 1
    order = [str(b) for b in Bucket]
    return ", ".join(f"{k} {counts[k]}" for k in order if counts[k]) or "nothing to check"


@dataclass(frozen=True)
class RepoReport:
    identity: str
    block: Block
    shown: list[FindingView]
    """The open, unsuppressed findings the block lists or counts."""


class Reporter:
    def __init__(self, engine: Engine, settings: Settings) -> None:
        self._engine = engine
        self._settings = settings
        self._snapshots = SnapshotStore(engine)
        self._findings = FindingStore(engine)

    def report(self, identity: str | None, *, now: datetime) -> str:
        repos = [
            r
            for r in Catalog(self._engine).list_repos()
            if (r.identity == identity if identity else r.tracked)
        ]
        if not repos:
            return "(no tracked repos)\n"
        return "\n".join(text_block(r.block) for r in self.repo_reports(repos, now=now))

    def repo_reports(self, repos: list[RepoSummary], *, now: datetime) -> list[RepoReport]:
        all_usages = [u for r in repos for u in self._snapshots.usages(r.identity)]
        packages = {(p.ecosystem, p.name): p for p in StateStore(self._engine).packages()}
        public = public_packages(all_usages) | {
            k for k, p in packages.items() if p.status == TargetStatus.OK
        }
        return [self._repo(r, public, packages, now=now) for r in repos]

    def _repo(
        self,
        repo: RepoSummary,
        public: set[tuple[str, str]],
        packages: dict[tuple[str, str], PackageState],
        *,
        now: datetime,
    ) -> RepoReport:
        snapshot = self._snapshots.latest(repo.identity)
        heading = f"{repo.identity} [{repo.category or '-'}]"
        if snapshot is None:
            return RepoReport(repo.identity, Block(heading, ("(not scanned yet)",)), [])
        policy = effective_policy(self._settings, repo.identity)
        mode = activity_mode(policy, snapshot.last_commit_at, now=now)
        meta = (
            staleness(snapshot, policy.stale_ref_days, now)[0],
            f"ref {snapshot.repo.ref_name} @ {snapshot.sha[:10]}, "
            f"last commit {snapshot.last_commit_at:%Y-%m-%d}",
        )
        shown = [
            f
            for f in self._findings.findings(identity=repo.identity, now=now)
            if f.suppressed_by is None
        ]
        by_type: dict[str, list[FindingView]] = defaultdict(list)
        for finding in sorted(shown, key=lambda f: (_rank(f), f.name or "", f.key)):
            by_type[finding.type].append(finding)
        bumps = by_type["bump-constraint"]
        lockfiles = by_type["bump-lockfile"]
        outdated = []
        if bumps or lockfiles:
            top = sorted(bumps, key=lambda f: -f.details["majors_behind"])[:TOP_BUMPS]
            outdated = [
                Line(
                    f"{len(bumps)} constraint bump{'' if len(bumps) == 1 else 's'}"
                    + (f"; top {len(top)}:" if bumps else ""),
                    children=tuple(bump_line(f) for f in top),
                ),
                *(Line(describe(f)) for f in lockfiles),
            ]
        usages = self._snapshots.usages(repo.identity)
        sections = [
            Section("Security", tuple(severity_lines(by_type["vuln"]))),
            Section(
                "End of life and drift",
                (*eol_rollup(by_type["eol"]), *severity_lines(by_type["runtime-drift"])),
            ),
            Section("Outdated", tuple(outdated)),
            Section(
                "Images",
                (*severity_lines(by_type["unpinned"]), *severity_lines(by_type["bump-image"])),
            ),
            Section("Coverage", (Line(_coverage(usages, public, packages)),), inline=True),
            Section(
                "Warnings",
                tuple(Line(f"[{w.code}] {w.path or '-'}: {w.message}") for w in snapshot.warnings),
            ),
        ]
        block = Block(f"{heading} {mode}", meta, tuple(s for s in sections if s.lines))
        return RepoReport(repo.identity, block, shown)


def _text_line(line: Line, indent: str) -> list[str]:
    severity = f"{str(line.severity).upper():9}" if line.severity else ""
    link = f" <{url}>" if (url := safe_url(line.link)) else ""
    lines = [f"{indent}{severity}{line.text}{link}"]
    for child in line.children:
        lines += _text_line(child, indent + "  ")
    return lines


def text_block(block: Block) -> str:
    lines = [f"== {block.heading}"] if block.heading else []
    lines += [f"  {m}" for m in block.meta]
    for section in block.sections:
        if section.inline:
            lines.append(f"  {section.title}: " + "; ".join(x.text for x in section.lines))
            continue
        lines.append(f"  {section.title}:")
        for line in section.lines:
            lines += _text_line(line, "    ")
    return "\n".join([*lines, ""])
