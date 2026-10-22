"""One-line, plain-text descriptions of findings, shared by the CLI and (later) digests."""

from collections import Counter
from collections.abc import Callable
from typing import Any

from dormouse.db.findings import FindingView


def _vuln(d: dict[str, Any], name: str) -> str:
    severities = Counter(a["severity"] for a in d["advisories"])
    order = ("critical", "high", "moderate", "low")
    breakdown = ", ".join(f"{severities[s]} {s}" for s in order if severities[s])
    count = len(d["advisories"])
    noun = "advisory" if count == 1 else "advisories"
    parts = []
    for version in d["versions"]:
        fix = d["fix"].get(version)
        parts.append(f"{version} -> {fix}" if fix else f"{version} (no fix yet)")
    label = " [dev only]" if d.get("dev_only") else ""
    return f"{name} {', '.join(parts)}: {count} {noun} ({breakdown}){label}"


def _eol(d: dict[str, Any]) -> str:
    when = d.get("eol_from") or "now"
    status = "EOL since" if d.get("past_eol") else "reaches EOL on"
    allowed = " (lowest allowed)" if d.get("range") else ""
    return (
        f"{d['product']} {d['cycle']} {status} {when}: {d['declared']}{allowed} "
        f"in {d['manifest']} ({d['source']})"
    )


def _bump(d: dict[str, Any], name: str) -> str:
    behind = d["majors_behind"]
    majors = f", {behind} major{'s' if behind != 1 else ''} behind" if behind else ""
    return (
        f"{name} {d['current']} -> {d['latest']} ({d['level']}{majors}); "
        f"constraint {d['constraint']} in {d['manifest']}"
    )


def _drift(d: dict[str, Any], _name: str) -> str:
    sources = ", ".join(f"{s['source']} {s['version']}" for s in d["sources"])
    return f"{d['product']} differs across sources: {sources}"


_FORMATS: dict[str, Callable[[dict[str, Any], str], str]] = {
    "vuln": _vuln,
    "bump-constraint": _bump,
    "bump-lockfile": lambda d, _: f"{d['count']} outdated via `{d['command']}` ({d['lockfile']})",
    "eol": lambda d, _: _eol(d),
    "runtime-drift": _drift,
    "unpinned": lambda d, _: f"{d['image']}:{d['tag'] or '(no tag)'} in {d['manifest']}",
    "bump-image": lambda d, _: (
        f"{d['image']} {d['current']} -> {d['latest']} ({d['level']}) in {d['manifest']}"
    ),
}


def describe(finding: FindingView) -> str:
    formatter = _FORMATS.get(finding.type)
    return formatter(finding.details, finding.name or "") if formatter else finding.key
