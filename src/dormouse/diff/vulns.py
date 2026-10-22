"""Vulnerability findings: one per package per repo, listing the advisories that affect it."""

from collections import defaultdict
from typing import Any

from dormouse.check.coverage import Bucket, PackageKey, bucket, package_key
from dormouse.check.models import Advisory, Severity, VersionAdvisories
from dormouse.check.osv import fixed_in
from dormouse.contract.snapshot import Scope, Usage
from dormouse.diff.model import Candidate, DiffResult, FindingType, RepoContext, subject_key
from dormouse.policy import Policy, is_ignored
from dormouse.versions import Version, parse_version

UNKNOWN_SEVERITY = Severity.MODERATE
"""What an advisory without a usable severity counts as (spec: unknown is moderate)."""


def _threshold(policy: Policy, usage: Usage) -> Severity:
    if usage.scope == Scope.DEV:
        return policy.cve.dev
    return policy.cve.direct if usage.direct else policy.cve.transitive


def _severity(advisory: Advisory | None) -> Severity:
    return advisory.severity if advisory and advisory.severity else UNKNOWN_SEVERITY


def vuln_findings(ctx: RepoContext) -> DiffResult:
    """Security findings; reported in every activity mode."""
    state, policy = ctx.state, ctx.policy
    result = DiffResult()
    by_package: dict[PackageKey, list[Usage]] = defaultdict(list)
    for usage in ctx.usages:
        if usage.kind == "package" and bucket(usage, set(ctx.public)) == Bucket.CHECKED:
            by_package[package_key(usage)].append(usage)
    for (ecosystem, name), group in sorted(by_package.items()):
        subject = subject_key(ecosystem, name)
        if is_ignored(policy, ecosystem, name, repo=ctx.identity):
            continue
        answers: dict[str, VersionAdvisories] = {}
        for usage in group:
            answer = state.version_advisories(ecosystem, name, usage.version or "")
            if answer is None:
                result.unknown.add((FindingType.VULN, subject))
                break
            answers[usage.version or ""] = answer
        else:
            if any(a.osv_ids for a in answers.values()):
                candidate = _candidate((ecosystem, name), group, answers, ctx)
                if candidate is not None:
                    result.produced.append(candidate)
    return result


def _candidate(
    package_id: PackageKey,
    group: list[Usage],
    answers: dict[str, VersionAdvisories],
    ctx: RepoContext,
) -> Candidate | None:
    ecosystem, name = package_id
    policy = ctx.policy
    details = ctx.state.advisories({i for a in answers.values() for i in a.osv_ids})
    package = ctx.state.package(ecosystem, name)
    known = {v.version for v in package.versions} if package and package.versions else None
    reported: dict[str, dict[str, Any]] = {}
    reporters: set[int] = set()
    for index, usage in enumerate(group):
        version = usage.version or ""
        answer = answers[version]
        for osv_id in answer.osv_ids:
            advisory = details.get(osv_id)
            if advisory is not None and advisory.withdrawn is not None:
                continue
            severity = _severity(advisory)
            if severity.rank < _threshold(policy, usage).rank:
                continue
            reporters.add(index)
            entry = reported.setdefault(
                osv_id,
                {
                    "id": osv_id,
                    "severity": str(severity),
                    "severity_known": bool(advisory and advisory.severity),
                    "aliases": list(advisory.aliases) if advisory else [],
                    "summary": advisory.summary if advisory else None,
                    "fixed_in": {},
                },
            )
            fix = (
                fixed_in(advisory, ecosystem, name, version, known_versions=known)
                if advisory
                else None
            )
            entry["fixed_in"][version] = fix
    if not reported:
        return None
    using = [group[i] for i in sorted(reporters)]
    worst = max((Severity(e["severity"]) for e in reported.values()), key=lambda s: s.rank)
    versions = sorted({u.version or "" for u in using})
    return Candidate(
        type=FindingType.VULN,
        key=subject_key(ecosystem, name),
        severity=worst,
        ecosystem=ecosystem,
        name=name,
        details={
            "versions": versions,
            "advisories": sorted(reported.values(), key=lambda e: e["id"]),
            "fix": {v: _fix_for(v, reported, ecosystem) for v in versions},
            "dev_only": all(u.scope == Scope.DEV for u in using),
            "direct": any(u.direct for u in using),
            "manifests": sorted({u.manifest_path for u in using}),
        },
        material=frozenset(reported) | {f"severity:{worst}"},
    )


def _fix_for(version: str, reported: dict[str, dict[str, Any]], ecosystem: str) -> str | None:
    """The version that fixes every reported advisory affecting ``version``, if all have one."""
    fixes = [e["fixed_in"].get(version) for e in reported.values() if version in e["fixed_in"]]
    if not fixes or any(f is None for f in fixes):
        return None
    ordered: list[tuple[Version, str]] = []
    for fix in fixes:
        parsed = parse_version(ecosystem, str(fix))
        if parsed is not None:
            ordered.append((parsed, str(fix)))
    return max(ordered)[1] if ordered else None
