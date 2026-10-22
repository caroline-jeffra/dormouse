"""Runtime drift (concrete sources disagree) and unpinned images (``latest`` or no tag)."""

import re
from collections import defaultdict

from dormouse.check.models import Severity
from dormouse.contract.snapshot import Role, Usage
from dormouse.diff.model import Candidate, DiffResult, FindingType, RepoContext, subject_key

_MAJOR_MINOR = re.compile(r"v?(\d+)(?:\.(\d+))?")


def _major_minor(version: str) -> str | None:
    """``8.2.7`` -> ``8.2``; a major-only declaration (``node:20``) stays ``20``."""
    match = _MAJOR_MINOR.match(version.strip())
    if match is None:
        return None
    return f"{match[1]}.{match[2]}" if match[2] is not None else match[1]


def _conflict(a: str, b: str) -> bool:
    """Two lines disagree if they differ on anything both specify (``20`` agrees with ``20.15``)."""
    return any(x != y for x, y in zip(a.split("."), b.split("."), strict=False))


def runtime_drift(ctx: RepoContext) -> DiffResult:
    """One finding per runtime whose concrete declarations disagree on major.minor."""
    result = DiffResult()
    sources: dict[str, list[tuple[str, Usage]]] = defaultdict(list)
    for usage in ctx.usages:
        if (
            usage.kind == "runtime"
            and usage.role == Role.CONCRETE
            and usage.product
            and usage.version
        ):
            line = _major_minor(usage.version)
            if line is not None:
                sources[usage.product].append((line, usage))
    for product, found in sorted(sources.items()):
        lines = sorted({line for line, _ in found})
        if not any(_conflict(a, b) for a in lines for b in lines):
            continue
        result.produced.append(
            Candidate(
                type=FindingType.RUNTIME_DRIFT,
                key=subject_key(product),
                severity=Severity.MODERATE,
                name=product,
                details={
                    "product": product,
                    "versions": lines,
                    "sources": sorted(
                        (
                            {
                                "source": u.source_kind,
                                "manifest": u.manifest_path,
                                "version": u.version,
                            }
                            for _, u in found
                        ),
                        key=lambda s: (s["manifest"], s["source"]),
                    ),
                },
                material=frozenset(lines),
            )
        )
    return result


def unpinned_images(ctx: RepoContext) -> DiffResult:
    result = DiffResult()
    seen: set[str] = set()
    for usage in ctx.usages:
        if usage.kind != "image" or usage.unresolved or usage.digest:
            continue
        if usage.tag not in {None, "", "latest"}:
            continue
        repository = usage.repository or usage.name
        key = subject_key(repository, usage.manifest_path)
        if key in seen:
            continue
        seen.add(key)
        result.produced.append(
            Candidate(
                type=FindingType.UNPINNED,
                key=key,
                severity=Severity.LOW,
                name=repository,
                details={"image": repository, "tag": usage.tag, "manifest": usage.manifest_path},
            )
        )
    return result
