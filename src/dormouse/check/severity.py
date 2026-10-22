"""Advisory severity from an OSV record: reviewed label, then CVSS score, then unknown."""

from collections.abc import Mapping
from typing import Any

from cvss import CVSS3, CVSS4
from cvss.exceptions import CVSSError

from dormouse.check.models import Severity

_LABELS = {
    "critical": Severity.CRITICAL,
    "high": Severity.HIGH,
    "moderate": Severity.MODERATE,
    "medium": Severity.MODERATE,
    "low": Severity.LOW,
}


def _from_label(value: object) -> Severity | None:
    return _LABELS.get(value.strip().lower()) if isinstance(value, str) else None


def _from_score(score: float) -> Severity | None:
    if score >= 9.0:
        return Severity.CRITICAL
    if score >= 7.0:
        return Severity.HIGH
    if score >= 4.0:
        return Severity.MODERATE
    if score > 0:
        return Severity.LOW
    return None


def _from_vector(kind: object, vector: object) -> Severity | None:
    if not isinstance(vector, str):
        return None
    try:
        if kind == "CVSS_V4":
            return _from_score(float(CVSS4(vector).base_score))
        if kind == "CVSS_V3":
            return _from_score(float(CVSS3(vector).base_score))
    except (CVSSError, ValueError, KeyError, IndexError):
        return None
    return None


def advisory_severity(record: Mapping[str, Any]) -> Severity | None:
    """Severity of an OSV vulnerability record, or None when it cannot be told.

    Precedence: malicious-package advisories (``MAL-``) are critical; a reviewed label
    (GHSA's ``database_specific.severity``); the highest CVSS v4/v3 base score; unknown.
    """
    if str(record.get("id", "")).startswith("MAL-"):
        return Severity.CRITICAL
    specific = record.get("database_specific")
    if isinstance(specific, Mapping) and (label := _from_label(specific.get("severity"))):
        return label
    scored = [
        severity
        for entry in record.get("severity") or []
        if isinstance(entry, Mapping)
        and (severity := _from_vector(entry.get("type"), entry.get("score")))
    ]
    return max(scored, key=lambda s: s.rank, default=None)
