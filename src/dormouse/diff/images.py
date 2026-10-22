"""Image bumps: a newer tag with the same variant (``8.2-fpm-alpine`` -> ``8.3-fpm-alpine``)."""

from dormouse.check.images import PUBLIC_REGISTRIES, TagVersion, normalise_image, split_tag
from dormouse.check.models import Severity, TargetStatus
from dormouse.diff.model import Candidate, DiffResult, FindingType, RepoContext, subject_key
from dormouse.policy import ActivityMode

_LEVELS = ("major", "minor")


def _newer(current: TagVersion, tags: tuple[str, ...]) -> TagVersion | None:
    """The newest tag with the same variant and the same number of version parts."""
    candidates = [
        split
        for tag in tags
        if (split := split_tag(tag)) is not None
        and split.variant == current.variant
        and len(split.numbers) == len(current.numbers)
        and split.numbers > current.numbers
    ]
    return max(candidates, key=lambda s: s.numbers, default=None)


def image_bumps(ctx: RepoContext) -> DiffResult:
    """Dormant repos only, like package bumps; a patch-level tag move is not reported."""
    result = DiffResult()
    if ctx.mode != ActivityMode.DORMANT or ctx.policy.bumps.constraint == "off":
        return result
    found: dict[str, Candidate] = {}
    for usage in ctx.usages:
        if usage.kind != "image" or usage.unresolved or not usage.tag:
            continue
        current = split_tag(usage.tag)
        if current is None:
            continue
        registry, repository = normalise_image(usage.registry, usage.repository or usage.name)
        if registry not in PUBLIC_REGISTRIES:
            continue  # never looked up: private registries stay unresolvable
        key = subject_key(repository, current.variant, usage.manifest_path)
        state = ctx.state.image(registry, repository)
        if state is None or state.checked_at is None:
            if state is None or state.status != TargetStatus.UNRESOLVABLE:
                result.unknown.add((FindingType.BUMP_IMAGE, key))
            continue
        newer = _newer(current, state.tags) if state.status == TargetStatus.OK else None
        if newer is None:
            continue
        changed = next(
            i for i, (a, b) in enumerate(zip(current.numbers, newer.numbers, strict=True)) if a != b
        )
        if changed >= len(_LEVELS):
            continue
        candidate = Candidate(
            type=FindingType.BUMP_IMAGE,
            key=key,
            severity=Severity.LOW,
            name=repository,
            details={
                "image": repository,
                "registry": registry,
                "current": usage.tag,
                "latest": newer.tag,
                "level": _LEVELS[changed],
                "manifest": usage.manifest_path,
            },
            material=frozenset({f"latest:{newer.tag}"}),
        )
        found.setdefault(key, candidate)  # two stages on one image line share the newest tag
    result.produced.extend(found[k] for k in sorted(found))
    return result
