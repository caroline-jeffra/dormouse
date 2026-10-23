"""The per-repo state view (the baseline report), as plain text.

Organised per repo: security first, then end of life and drift, then outdated packages and
images, then what could not be checked and any parse warnings.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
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
from dormouse.policy import activity_mode, effective_policy
from dormouse.render import describe
from dormouse.urls import safe_url

TOP_BUMPS = 5
_ORDER = ("critical", "high", "moderate", "low")


def _rank(finding: FindingView) -> int:
    return _ORDER.index(str(finding.severity))


def _staleness(snapshot: Snapshot, stale_days: int, now: datetime) -> str:
    fetched = snapshot.last_fetch_at
    if fetched is None:
        return "as of last fetch: never fetched ⚠"
    stale = now - fetched > timedelta(days=stale_days)
    return f"as of last fetch: {fetched:%Y-%m-%d}" + (" ⚠ stale" if stale else "")


def _eol_rollup(findings: list[FindingView]) -> list[str]:
    """One line per product, headlined by its worst source."""
    by_product: dict[str, list[FindingView]] = defaultdict(list)
    for finding in findings:
        by_product[finding.details["product"]].append(finding)
    lines = []
    for _product, group in sorted(by_product.items()):
        group.sort(key=lambda f: (_rank(f), f.details.get("eol_from") or ""))
        worst, others = group[0], group[1:]
        line = f"{str(worst.severity).upper():9}{describe(worst)}"
        if others:
            line += "; also " + "; ".join(
                f"{o.details['source']} {o.details['declared']}" for o in others
            )
        lines.append(line)
    return lines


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
        all_usages = [u for r in repos for u in self._snapshots.usages(r.identity)]
        packages = {(p.ecosystem, p.name): p for p in StateStore(self._engine).packages()}
        public = public_packages(all_usages) | {
            k for k, p in packages.items() if p.status == TargetStatus.OK
        }
        return "\n".join(self._repo(r, public, packages, now=now) for r in repos)

    def _repo(
        self,
        repo: RepoSummary,
        public: set[tuple[str, str]],
        packages: dict[tuple[str, str], PackageState],
        *,
        now: datetime,
    ) -> str:
        snapshot = self._snapshots.latest(repo.identity)
        lines = [f"== {repo.identity} [{repo.category or '-'}]"]
        if snapshot is None:
            return "\n".join([*lines, "  (not scanned yet)", ""])
        policy = effective_policy(self._settings, repo.identity)
        mode = activity_mode(policy, snapshot.last_commit_at, now=now)
        lines[0] += f" {mode}"
        lines.append(f"  {_staleness(snapshot, policy.stale_ref_days, now)}")
        lines.append(
            f"  ref {snapshot.repo.ref_name} @ {snapshot.sha[:10]}, "
            f"last commit {snapshot.last_commit_at:%Y-%m-%d}"
        )
        shown = [
            f
            for f in self._findings.findings(identity=repo.identity, now=now)
            if f.suppressed_by is None
        ]
        by_type: dict[str, list[FindingView]] = defaultdict(list)
        for finding in sorted(shown, key=lambda f: (_rank(f), f.name or "", f.key)):
            by_type[finding.type].append(finding)
        lines += self._section("Security", _lines(by_type["vuln"]))
        lines += self._section(
            "End of life and drift",
            _eol_rollup(by_type["eol"]) + _lines(by_type["runtime-drift"]),
        )
        bumps = by_type["bump-constraint"]
        outdated = [
            f"{len(bumps)} constraint bump{'' if len(bumps) == 1 else 's'}"
            + (f"; top {min(TOP_BUMPS, len(bumps))}:" if bumps else ""),
            *(
                f"  {describe(f)}"
                + (f" <{link}>" if (link := safe_url(f.details.get("link"))) else "")
                for f in sorted(bumps, key=lambda f: -f.details["majors_behind"])[:TOP_BUMPS]
            ),
            *(describe(f) for f in by_type["bump-lockfile"]),
        ]
        lines += self._section("Outdated", outdated if bumps or by_type["bump-lockfile"] else [])
        lines += self._section(
            "Images", _lines(by_type["unpinned"]) + _lines(by_type["bump-image"])
        )
        usages = self._snapshots.usages(repo.identity)
        lines.append(f"  Coverage: {_coverage(usages, public, packages)}")
        lines += self._section(
            "Warnings",
            [f"[{w.code}] {w.path or '-'}: {w.message}" for w in snapshot.warnings],
        )
        return "\n".join([*lines, ""])

    @staticmethod
    def _section(title: str, body: Iterable[str]) -> list[str]:
        items = list(body)
        if not items:
            return []
        return [f"  {title}:", *(f"    {item}" for item in items)]


def _lines(findings: list[FindingView]) -> list[str]:
    return [f"{str(f.severity).upper():9}{describe(f)}" for f in findings]
