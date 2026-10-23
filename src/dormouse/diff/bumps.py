"""Bumps: a newer release outside the declared constraint, or within it but not yet locked.

Only dormant repos get bump findings. A constraint bump needs a manifest edit and is listed
individually; a lockfile bump is a refresh (``composer update``) summarised per lockfile.
"""

from collections import defaultdict
from collections.abc import Iterator
from pathlib import PurePosixPath

from dormouse.check.coverage import Bucket, bucket, package_key
from dormouse.check.models import PackageState, Severity, TargetStatus
from dormouse.contract.snapshot import Usage
from dormouse.diff.model import Candidate, DiffResult, FindingType, RepoContext, subject_key
from dormouse.policy import ActivityMode, is_ignored
from dormouse.urls import safe_url
from dormouse.versions import Version, bump_level, parse_range, parse_version

REFRESH_COMMANDS = {
    "composer.lock": "composer update",
    "package-lock.json": "npm update",
    "uv.lock": "uv lock --upgrade",
}
REGISTRY_PAGES = {
    "npm": "https://www.npmjs.com/package/{}",
    "Packagist": "https://packagist.org/packages/{}",
    "PyPI": "https://pypi.org/project/{}/",
}


def _direct_registry_usages(ctx: RepoContext) -> Iterator[tuple[Usage, str, str]]:
    public = set(ctx.public)
    for usage in ctx.usages:
        if usage.kind != "package" or not usage.direct or not usage.constraint:
            continue
        if bucket(usage, public) not in {Bucket.CHECKED, Bucket.DECLARED_ONLY}:
            continue
        ecosystem, name = package_key(usage)
        if not is_ignored(ctx.policy, ecosystem, name, repo=ctx.identity):
            yield usage, ecosystem, name


def _usable(state: PackageState | None) -> bool | None:
    """True if the state can be diffed, False if the package is unresolvable, None if unknown."""
    if state is None or state.checked_at is None:
        return None
    return state.status == TargetStatus.OK


def constraint_bumps(ctx: RepoContext) -> DiffResult:
    result = DiffResult()
    if ctx.mode != ActivityMode.DORMANT or ctx.policy.bumps.constraint == "off":
        return result
    for usage, ecosystem, name in _direct_registry_usages(ctx):
        subject = subject_key(ecosystem, name, usage.manifest_path)
        state = ctx.state.package(ecosystem, name)
        usable = _usable(state)
        if usable is None:
            result.unknown.add((FindingType.BUMP_CONSTRAINT, subject))
            continue
        if not usable or state is None or state.latest_stable is None:
            continue
        declared = parse_range(ecosystem, usage.constraint or "")
        latest = parse_version(ecosystem, state.latest_stable)
        if declared is None or latest is None:
            result.unknown.add((FindingType.BUMP_CONSTRAINT, subject))
            result.notes.append(
                f"unparseable-constraint: {ecosystem} {name} {usage.constraint!r} in "
                f"{usage.manifest_path}"
            )
            continue
        if declared.contains(latest):
            continue
        current = (parse_version(ecosystem, usage.version) if usage.version else None) or (
            declared.minimum()
        )
        level = bump_level(current, latest) if current is not None else None
        if current is None or level is None or level == "patch":
            continue  # nothing newer, or only a patch: patches surface as vuln fixes only
        result.produced.append(
            Candidate(
                type=FindingType.BUMP_CONSTRAINT,
                key=subject,
                severity=Severity.LOW,
                ecosystem=ecosystem,
                name=name,
                details={
                    "constraint": usage.constraint,
                    "current": current.text,
                    "latest": latest.text,
                    "level": level,
                    "majors_behind": max(0, latest.major - current.major),
                    "manifest": usage.manifest_path,
                    "link": safe_url(state.repository_url)
                    or REGISTRY_PAGES[ecosystem].format(name),
                    "abandoned": state.abandoned,
                },
                material=frozenset({f"latest:{latest.text}"}),
            )
        )
    return result


def _newest_within(state: PackageState, ecosystem: str, constraint: str) -> Version | None:
    declared = parse_range(ecosystem, constraint)
    if declared is None:
        return None
    candidates = [
        parsed
        for info in state.versions
        if info.stable
        and not info.yanked
        and (parsed := parse_version(ecosystem, info.version)) is not None
        and declared.contains(parsed)
    ]
    return max(candidates, default=None)


def lockfile_bumps(ctx: RepoContext) -> DiffResult:
    result = DiffResult()
    if ctx.mode != ActivityMode.DORMANT or ctx.policy.bumps.lockfile == "off":
        return result
    stale: dict[str, list[dict[str, str]]] = defaultdict(list)
    unknown: set[str] = set()
    lockfiles: set[str] = set()
    for usage, ecosystem, name in _direct_registry_usages(ctx):
        if usage.lockfile_path is None or usage.version is None:
            continue
        lockfiles.add(usage.lockfile_path)
        state = ctx.state.package(ecosystem, name)
        usable = _usable(state)
        if usable is None:
            unknown.add(usage.lockfile_path)
            continue
        locked = parse_version(ecosystem, usage.version)
        if not usable or state is None or locked is None:
            continue
        newest = _newest_within(state, ecosystem, usage.constraint or "")
        if newest is not None and newest > locked:
            stale[usage.lockfile_path].append(
                {"name": name, "current": usage.version, "target": newest.text}
            )
    for lockfile in sorted(lockfiles):
        subject = subject_key(lockfile)
        if lockfile in unknown:
            result.unknown.add((FindingType.BUMP_LOCKFILE, subject))
            continue
        packages = sorted(stale.get(lockfile, []), key=lambda p: p["name"])
        if not packages:
            continue
        tool = REFRESH_COMMANDS.get(PurePosixPath(lockfile).name, "a lockfile refresh")
        result.produced.append(
            Candidate(
                type=FindingType.BUMP_LOCKFILE,
                key=subject,
                severity=Severity.LOW,
                details={
                    "lockfile": lockfile,
                    "command": tool,
                    "count": len(packages),
                    "packages": packages,
                },
                material=frozenset(p["name"] for p in packages),
            )
        )
    return result
