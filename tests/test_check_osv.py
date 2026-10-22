import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from dormouse.check import osv
from dormouse.check.models import Advisory, Severity
from dormouse.check.osv import (
    QUERYBATCH_URL,
    VULN_URL,
    fetch_advisory,
    fixed_in,
    query_versions,
)
from dormouse.http import HttpClient, HttpError

MOD = "2026-01-02T03:04:05Z"
MOD_DT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _vulns(*ids: str) -> list[dict[str, str]]:
    return [{"id": i, "modified": MOD} for i in ids]


@respx.mock
def test_query_versions_maps_each_version_to_its_advisories(http_client: HttpClient) -> None:
    route = respx.post(QUERYBATCH_URL).respond(
        json={"results": [{"vulns": _vulns("GHSA-1", "GHSA-2")}, {}]}
    )
    answers = query_versions(
        http_client,
        [("npm", "axios", "0.21.1"), ("npm", "axios", "1.7.0"), ("npm", "axios", "0.21.1")],
    )
    assert answers == {
        ("npm", "axios", "0.21.1"): {"GHSA-1": MOD_DT, "GHSA-2": MOD_DT},
        ("npm", "axios", "1.7.0"): {},
    }
    sent = json.loads(route.calls[0].request.content)
    assert sent["queries"][0] == {
        "package": {"ecosystem": "npm", "name": "axios"},
        "version": "0.21.1",
    }


@respx.mock
def test_query_versions_splits_large_batches(
    http_client: HttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(osv, "BATCH_SIZE", 2)

    def answer(request: httpx.Request) -> httpx.Response:
        queries = json.loads(request.content)["queries"]
        return httpx.Response(200, json={"results": [{} for _ in queries]})

    route = respx.post(QUERYBATCH_URL).mock(side_effect=answer)
    keys = [("PyPI", "requests", f"2.{i}.0") for i in range(5)]
    assert set(query_versions(http_client, keys)) == set(keys)
    assert [len(json.loads(c.request.content)["queries"]) for c in route.calls] == [2, 2, 1]


@respx.mock
def test_query_versions_follows_per_query_page_tokens(http_client: HttpClient) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        [query] = json.loads(request.content)["queries"]
        if query.get("page_token") == "p2":
            return httpx.Response(200, json={"results": [{"vulns": _vulns("GHSA-3")}]})
        return httpx.Response(
            200, json={"results": [{"vulns": _vulns("GHSA-1"), "next_page_token": "p2"}]}
        )

    respx.post(QUERYBATCH_URL).mock(side_effect=answer)
    answers = query_versions(http_client, [("npm", "lodash", "4.17.0")])
    assert set(answers[("npm", "lodash", "4.17.0")]) == {"GHSA-1", "GHSA-3"}


@respx.mock
def test_a_short_answer_is_rejected(http_client: HttpClient) -> None:
    respx.post(QUERYBATCH_URL).respond(json={"results": []})
    with pytest.raises(ValueError, match="answered 0 of 1"):
        query_versions(http_client, [("npm", "x", "1.0.0")])


@respx.mock
def test_an_osv_outage_raises(http_client: HttpClient) -> None:
    respx.post(QUERYBATCH_URL).respond(503)
    with pytest.raises(HttpError):
        query_versions(http_client, [("npm", "x", "1.0.0")])


@respx.mock
def test_fetch_advisory_parses_details_and_severity(http_client: HttpClient) -> None:
    record = {
        "id": "GHSA-abcd",
        "modified": MOD,
        "withdrawn": MOD,
        "aliases": ["CVE-2026-1"],
        "summary": "Prototype pollution",
        "database_specific": {"severity": "HIGH"},
        "affected": [
            {
                "package": {"ecosystem": "npm", "name": "axios"},
                "ranges": [
                    {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "0.21.2"}]}
                ],
            }
        ],
    }
    respx.get(VULN_URL.format("GHSA-abcd")).respond(json=record)
    advisory = fetch_advisory(http_client, "GHSA-abcd")
    assert (advisory.osv_id, advisory.modified, advisory.withdrawn) == ("GHSA-abcd", MOD_DT, MOD_DT)
    assert (advisory.aliases, advisory.summary, advisory.severity) == (
        ("CVE-2026-1",),
        "Prototype pollution",
        Severity.HIGH,
    )
    assert advisory.affected == tuple(record["affected"])


def _advisory(*affected: dict[str, Any]) -> Advisory:
    return Advisory(osv_id="GHSA-x", modified=MOD_DT, affected=affected)


def _affected(
    ecosystem: str, name: str, *events: dict[str, str], kind: str = "ECOSYSTEM"
) -> dict[str, Any]:
    return {
        "package": {"ecosystem": ecosystem, "name": name},
        "ranges": [{"type": kind, "events": list(events)}],
    }


TWO_LINES = _advisory(
    _affected("npm", "axios", {"introduced": "0"}, {"fixed": "0.21.2"}, kind="SEMVER"),
    _affected("npm", "axios", {"introduced": "1.0.0"}, {"fixed": "1.6.0"}, kind="SEMVER"),
)


@pytest.mark.parametrize(
    ("version", "fix"),
    [
        ("0.21.1", "0.21.2"),
        ("1.5.0", "1.6.0"),
        ("1.6.0", None),  # not in any affected range
        ("not-a-version", None),
    ],
)
def test_fixed_in_uses_the_range_containing_the_current_version(
    version: str, fix: str | None
) -> None:
    assert fixed_in(TWO_LINES, "npm", "axios", version) == fix


def test_fixed_in_handles_several_intervals_in_one_range() -> None:
    advisory = _advisory(
        _affected(
            "PyPI",
            "Django",
            {"introduced": "4.2"},
            {"fixed": "4.2.16"},
            {"introduced": "5.0"},
            {"fixed": "5.0.9"},
        )
    )
    assert fixed_in(advisory, "PyPI", "django", "5.0.1") == "5.0.9"
    assert fixed_in(advisory, "PyPI", "django", "4.2.3") == "4.2.16"
    assert fixed_in(advisory, "PyPI", "django", "4.1") is None


def test_last_affected_means_no_fix_yet() -> None:
    advisory = _advisory(
        _affected("Packagist", "Acme/Widgets", {"introduced": "0"}, {"last_affected": "2.3.0"})
    )
    assert fixed_in(advisory, "Packagist", "acme/widgets", "2.0.0") is None


def test_an_unlisted_fix_is_dropped_and_other_packages_ignored() -> None:
    advisory = _advisory(
        _affected("npm", "other", {"introduced": "0"}, {"fixed": "0.0.1"}),
        _affected("npm", "axios", {"introduced": "0"}, {"fixed": "0.21.2"}),
    )
    assert fixed_in(advisory, "npm", "axios", "0.21.1", known_versions={"0.21.3"}) is None
    assert fixed_in(advisory, "npm", "axios", "0.21.1", known_versions={"0.21.2"}) == "0.21.2"


def test_git_ranges_and_garbage_events_are_ignored() -> None:
    advisory = _advisory(
        {
            "package": {"ecosystem": "npm", "name": "axios"},
            "ranges": [
                {"type": "GIT", "events": [{"introduced": "0"}, {"fixed": "abc123"}]},
                {"type": "SEMVER", "events": "nonsense"},
                {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "zzz"}]},
            ],
        }
    )
    assert fixed_in(advisory, "npm", "axios", "0.1.0") is None
