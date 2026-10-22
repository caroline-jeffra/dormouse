"""End-of-life findings for runtimes, frameworks and images.

Every declaration is checked on its own: a range at its lowest allowed version (the
manifest still permits an EOL runtime), a concrete version as it is. The report rolls the
findings of one runtime up into a single line headlined by the worst source.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

from dormouse.check.coverage import Bucket, bucket, package_key
from dormouse.check.eol import RUNTIME_PRODUCTS, image_purl, match_cycle, package_purl
from dormouse.check.images import normalise_image, split_tag
from dormouse.check.models import EolRelease, Severity
from dormouse.contract.snapshot import (
    ECOSYSTEM_NPM,
    ECOSYSTEM_PACKAGIST,
    ECOSYSTEM_PYPI,
    Role,
    Usage,
)
from dormouse.diff.model import Candidate, DiffResult, FindingType, RepoContext, subject_key
from dormouse.versions import parse_range

# The grammar each runtime's constraints are written in (composer.json, engines, requires-python).
CONSTRAINT_GRAMMAR = {"php": ECOSYSTEM_PACKAGIST, "node": ECOSYSTEM_NPM, "python": ECOSYSTEM_PYPI}


@dataclass(frozen=True)
class _Declaration:
    usage: Usage
    product: str
    version: str
    """The version checked: the concrete one, or a range's lowest allowed version."""
    is_range: bool
    kind: str
    """``runtime``, ``framework`` or ``image``."""


def _runtime_declarations(ctx: RepoContext) -> Iterator[_Declaration]:
    for usage in ctx.usages:
        if usage.kind != "runtime" or usage.product not in RUNTIME_PRODUCTS:
            continue
        product = RUNTIME_PRODUCTS[usage.product]
        if usage.role == Role.CONSTRAINT and usage.constraint:
            declared = parse_range(CONSTRAINT_GRAMMAR[usage.product], usage.constraint)
            lowest = declared.minimum() if declared else None
            if lowest is not None and lowest.major > 0:
                version = f"{lowest.major}.{lowest.minor}.{lowest.patch}"
                yield _Declaration(usage, product, version, is_range=True, kind="runtime")
        elif usage.version:
            yield _Declaration(usage, product, usage.version, is_range=False, kind="runtime")


def _framework_declarations(
    ctx: RepoContext, identifiers: dict[str, str]
) -> Iterator[_Declaration]:
    public = set(ctx.public)
    for usage in ctx.usages:
        if usage.kind != "package" or not usage.direct or usage.version is None:
            continue
        if bucket(usage, public) != Bucket.CHECKED:
            continue
        purl = package_purl(*package_key(usage))
        if purl and purl in identifiers:
            yield _Declaration(
                usage, identifiers[purl], usage.version, is_range=False, kind="framework"
            )


def _image_declarations(ctx: RepoContext, identifiers: dict[str, str]) -> Iterator[_Declaration]:
    runtimes = set(RUNTIME_PRODUCTS.values())  # covered by the runtime usage the image also yields
    for usage in ctx.usages:
        if usage.kind != "image" or usage.unresolved or not usage.tag:
            continue
        purl = image_purl(*normalise_image(usage.registry, usage.repository or usage.name))
        product = identifiers.get(purl or "")
        split = split_tag(usage.tag)
        if product and product not in runtimes and split is not None:
            yield _Declaration(usage, product, split.version, is_range=False, kind="image")


def _severity(release: EolRelease, decl: _Declaration, ctx: RepoContext) -> Severity | None:
    past = release.is_eol or (release.eol_from is not None and release.eol_from <= ctx.today)
    if past:
        return Severity.MODERATE if decl.is_range else Severity.HIGH
    warn = timedelta(days=ctx.policy.eol_warn_days)
    if release.eol_from is not None and release.eol_from - ctx.today <= warn:
        return Severity.LOW
    return None


def eol_findings(ctx: RepoContext) -> DiffResult:
    """EOL findings; reported in every activity mode."""
    result = DiffResult()
    identifiers = ctx.state.eol_identifiers()
    declarations = [
        *_runtime_declarations(ctx),
        *_framework_declarations(ctx, identifiers),
        *_image_declarations(ctx, identifiers),
    ]
    # Several declarations can share a subject (a Dockerfile with two php stages): keep the worst.
    worst: dict[str, Candidate] = {}
    for decl in declarations:
        usage = decl.usage
        role = "range" if decl.is_range else "concrete"
        subject = subject_key(decl.product, decl.kind, usage.source_kind, usage.manifest_path, role)
        releases = ctx.state.eol_releases(decl.product)
        if not releases:
            if not identifiers:  # endoflife.date never fetched: cannot tell
                result.unknown.add((FindingType.EOL, subject))
            continue
        release = match_cycle(releases, decl.version)
        severity = _severity(release, decl, ctx) if release else None
        if release is None or severity is None:
            continue
        candidate = Candidate(
            type=FindingType.EOL,
            key=subject,
            severity=severity,
            name=decl.product,
            details={
                "product": decl.product,
                "kind": decl.kind,
                "cycle": release.cycle,
                "eol_from": release.eol_from.isoformat() if release.eol_from else None,
                "past_eol": severity != Severity.LOW,
                "declared": usage.constraint
                if decl.is_range
                else (usage.version_raw or usage.version),
                "checked_version": decl.version,
                "range": decl.is_range,
                "source": usage.source_kind,
                "manifest": usage.manifest_path,
                "latest_in_cycle": release.latest,
            },
            # Severity is not material: a raise is news via the finding store's rank check.
            material=frozenset({f"cycle:{release.cycle}"}),
        )
        if subject not in worst or candidate.severity.rank > worst[subject].severity.rank:
            worst[subject] = candidate
    result.produced.extend(worst[k] for k in sorted(worst))
    return result
