"""OSV.dev: which advisories affect each concrete version, and the advisory details.

OSV does the range matching: Dormouse asks about exact versions and never evaluates OSV
ranges itself, except to find the version that fixes an advisory.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote

from packaging.utils import canonicalize_name
from pydantic import BaseModel, ConfigDict

from dormouse.check.models import Advisory
from dormouse.check.severity import advisory_severity
from dormouse.contract.snapshot import ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI
from dormouse.http import HttpClient
from dormouse.versions import Version, parse_version

QUERYBATCH_URL = "https://api.osv.dev/v1/querybatch"
VULN_URL = "https://api.osv.dev/v1/vulns/{}"
BATCH_SIZE = 1000
MAX_PAGES_PER_QUERY = 20

VersionKey = tuple[str, str, str]
"""(ecosystem, name, version) as OSV knows them."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _VulnRef(_Model):
    id: str
    modified: datetime


class _Result(_Model):
    vulns: list[_VulnRef] = []
    next_page_token: str | None = None


class _Batch(_Model):
    results: list[_Result]


class _Vuln(_Model):
    id: str
    modified: datetime
    withdrawn: datetime | None = None
    aliases: list[str] = []
    summary: str | None = None
    affected: list[dict[str, Any]] = []


def _query(key: VersionKey, page_token: str | None = None) -> dict[str, Any]:
    ecosystem, name, version = key
    query: dict[str, Any] = {"package": {"ecosystem": ecosystem, "name": name}, "version": version}
    if page_token:
        query["page_token"] = page_token
    return query


def _batch(client: HttpClient, queries: list[dict[str, Any]]) -> list[_Result]:
    batch = _Batch.model_validate(client.post_json(QUERYBATCH_URL, {"queries": queries}))
    if len(batch.results) != len(queries):
        raise ValueError(f"OSV answered {len(batch.results)} of {len(queries)} queries")
    return batch.results


def query_versions(
    client: HttpClient, keys: Sequence[VersionKey]
) -> dict[VersionKey, dict[str, datetime]]:
    """For each version, the ids (with last-modified times) of the advisories affecting it.

    Raises ``HttpError`` or ``ValueError``/``ValidationError`` if OSV fails or changes shape;
    a failure loses the whole batch, so callers keep the previous answers.
    """
    answers: dict[VersionKey, dict[str, datetime]] = {}
    unique = list(dict.fromkeys(keys))
    for start in range(0, len(unique), BATCH_SIZE):
        chunk = unique[start : start + BATCH_SIZE]
        for key, result in zip(chunk, _batch(client, [_query(k) for k in chunk]), strict=True):
            found = {v.id: v.modified for v in result.vulns}
            token = result.next_page_token
            for _ in range(MAX_PAGES_PER_QUERY):
                if not token:
                    break
                [more] = _batch(client, [_query(key, token)])
                found.update({v.id: v.modified for v in more.vulns})
                token = more.next_page_token
            answers[key] = found
    return answers


def fetch_advisory(client: HttpClient, osv_id: str) -> Advisory:
    """Full details of one advisory; raises ``HttpError`` or ``ValidationError``."""
    record = client.get_json(VULN_URL.format(quote(osv_id, safe="")))
    vuln = _Vuln.model_validate(record)
    return Advisory(
        osv_id=vuln.id,
        modified=vuln.modified,
        withdrawn=vuln.withdrawn,
        aliases=tuple(vuln.aliases),
        summary=vuln.summary,
        severity=advisory_severity(record),
        affected=tuple(vuln.affected),
    )


def _same_package(affected: Mapping[str, Any], ecosystem: str, name: str) -> bool:
    package = affected.get("package")
    if not isinstance(package, Mapping) or package.get("ecosystem") != ecosystem:
        return False
    their = str(package.get("name", ""))
    if ecosystem == ECOSYSTEM_PYPI:
        return canonicalize_name(their) == canonicalize_name(name)
    return their.lower() == name.lower() if ecosystem == ECOSYSTEM_PACKAGIST else their == name


def _event_version(ecosystem: str, text: object) -> Version | None:
    return parse_version(ecosystem, text) if isinstance(text, str) else None


def _range_fix(ecosystem: str, events: object, current: Version) -> tuple[bool, str | None]:
    """Walk one OSV range: (does it contain ``current``, the fixing version if it has one)."""
    if not isinstance(events, list):
        return False, None
    parsed: list[tuple[str, str, Version | None]] = []
    for event in events:
        if not isinstance(event, Mapping) or len(event) != 1:
            continue
        [(kind, text)] = event.items()
        version = None if text == "0" else _event_version(ecosystem, text)
        if text != "0" and version is None:
            return False, None  # a version we cannot order: give up on this range
        parsed.append((kind, str(text), version))
    # "0" sorts first; the spec orders events by version.
    parsed.sort(key=lambda e: (e[2] is not None, e[2] or current))
    start: Version | None = None
    open_from_zero = False
    for kind, text, version in parsed:
        if kind == "introduced":
            start, open_from_zero = version, version is None
        elif kind in {"fixed", "last_affected"} and (open_from_zero or start is not None):
            inside = (open_from_zero or (start is not None and start <= current)) and (
                version is not None
                and (current < version if kind == "fixed" else current <= version)
            )
            if inside:
                return True, text if kind == "fixed" else None
            start, open_from_zero = None, False
    if open_from_zero or (start is not None and start <= current):
        return True, None
    return False, None


def fixed_in(
    advisory: Advisory,
    ecosystem: str,
    name: str,
    version: str,
    *,
    known_versions: Collection[str] | None = None,
) -> str | None:
    """The lowest version that fixes ``advisory`` for ``version``, or None if there is none.

    Only ranges that contain ``version`` count, so a fix on an older line is never offered.
    A fix the registry does not list (``known_versions``) is dropped.
    """
    current = parse_version(ecosystem, version)
    if current is None:
        return None
    fixes: list[tuple[Version, str]] = []
    for affected in advisory.affected:
        if not _same_package(affected, ecosystem, name):
            continue
        for osv_range in affected.get("ranges") or []:
            if not isinstance(osv_range, Mapping) or osv_range.get("type") not in {
                "SEMVER",
                "ECOSYSTEM",
            }:
                continue
            contains, fix = _range_fix(ecosystem, osv_range.get("events"), current)
            if not contains or fix is None:
                continue
            if known_versions is not None and fix not in known_versions:
                continue
            fixed_version = parse_version(ecosystem, fix)
            if fixed_version is not None:
                fixes.append((fixed_version, fix))
    return min(fixes)[1] if fixes else None
