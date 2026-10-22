"""The diff stage: usages + check state + policy -> candidate findings for one repo."""

from dormouse.diff.bumps import constraint_bumps, lockfile_bumps
from dormouse.diff.drift import runtime_drift, unpinned_images
from dormouse.diff.eol import eol_findings
from dormouse.diff.images import image_bumps
from dormouse.diff.model import DiffResult, RepoContext
from dormouse.diff.vulns import vuln_findings

RULES = (
    vuln_findings,
    constraint_bumps,
    lockfile_bumps,
    eol_findings,
    runtime_drift,
    unpinned_images,
    image_bumps,
)


def diff_repo(ctx: RepoContext) -> DiffResult:
    """Every rule over one repo. Pure: reads ``ctx.state`` only."""
    result = DiffResult()
    for rule in RULES:
        result.extend(rule(ctx))
    return result
