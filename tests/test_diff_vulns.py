import pytest

from dormouse.check.models import Severity
from dormouse.contract.snapshot import OriginKind, Scope
from dormouse.diff.model import FindingType
from dormouse.diff.vulns import vuln_findings
from dormouse.policy import ActivityMode, Policy
from tests.fake_state import FakeState, context, package


def _state(severity: Severity | None, *, fixed: str | None = "1.2.0") -> FakeState:
    state = FakeState()
    state.add_package("npm", "axios", "1.0.0", "1.2.0", "2.0.0")
    state.add_answer("npm", "axios", "1.0.0", "GHSA-1")
    state.add_advisory("GHSA-1", severity, fixed=fixed)
    return state


# (direct, scope, severity) -> reported?  Spec: direct all, transitive moderate+, dev high+.
@pytest.mark.parametrize(
    ("direct", "scope", "severity", "reported"),
    [
        (True, Scope.RUNTIME, Severity.LOW, True),
        (False, Scope.RUNTIME, Severity.LOW, False),
        (False, Scope.RUNTIME, Severity.MODERATE, True),
        (True, Scope.DEV, Severity.MODERATE, False),
        (False, Scope.DEV, Severity.HIGH, True),
        (False, Scope.RUNTIME, None, True),  # unknown counts as moderate
        (True, Scope.DEV, None, False),
    ],
)
def test_cve_thresholds(
    direct: bool, scope: Scope, severity: Severity | None, reported: bool
) -> None:
    usage = package("axios", direct=direct, scope=scope)
    result = vuln_findings(context([usage], _state(severity)))
    assert bool(result.produced) == reported
    assert not result.unknown


def test_one_finding_per_package_listing_its_advisories_and_fix() -> None:
    state = _state(Severity.HIGH)
    state.add_package("npm", "axios", "1.0.0", "1.1.0", "1.2.0", "2.0.0")
    state.add_answer("npm", "axios", "1.0.0", "GHSA-1", "GHSA-2")
    state.add_advisory("GHSA-2", Severity.MODERATE, fixed="1.1.0")
    usages = [package("axios"), package("axios", manifest="sub/package.json", direct=False)]
    [finding] = vuln_findings(context(usages, state)).produced
    assert (finding.type, finding.key, finding.severity) == (
        FindingType.VULN,
        "npm|axios",
        Severity.HIGH,
    )
    assert [a["id"] for a in finding.details["advisories"]] == ["GHSA-1", "GHSA-2"]
    assert finding.details["fix"] == {"1.0.0": "1.2.0"}
    assert finding.details["manifests"] == ["package.json", "sub/package.json"]
    assert finding.material == {"GHSA-1", "GHSA-2", "severity:high"}
    assert finding.details["dev_only"] is False


def test_several_versions_in_use_are_listed_with_their_own_fix() -> None:
    state = _state(Severity.HIGH)
    state.add_answer("npm", "axios", "1.1.0", "GHSA-1")
    usages = [package("axios"), package("axios", "1.1.0", manifest="b/package.json")]
    [finding] = vuln_findings(context(usages, state)).produced
    assert finding.details["versions"] == ["1.0.0", "1.1.0"]
    assert finding.details["fix"] == {"1.0.0": "1.2.0", "1.1.0": "1.2.0"}


def test_no_fix_yet_and_unlisted_fixes_say_so() -> None:
    [finding] = vuln_findings(
        context([package("axios")], _state(Severity.HIGH, fixed=None))
    ).produced
    assert finding.details["fix"] == {"1.0.0": None}
    [finding] = vuln_findings(
        context([package("axios")], _state(Severity.HIGH, fixed="1.1.5"))
    ).produced
    assert finding.details["fix"] == {"1.0.0": None}  # 1.1.5 was never published


def test_dev_only_usages_are_labelled() -> None:
    usage = package("axios", scope=Scope.DEV)
    [finding] = vuln_findings(context([usage], _state(Severity.CRITICAL))).produced
    assert finding.details["dev_only"] is True


def test_a_version_never_checked_makes_the_subject_unknown() -> None:
    state = _state(Severity.HIGH)
    usages = [package("axios"), package("axios", "1.1.0", manifest="b/package.json")]
    result = vuln_findings(context(usages, state))
    assert result.produced == []
    assert result.unknown == {(FindingType.VULN, "npm|axios")}


def test_clean_versions_withdrawn_advisories_and_ignored_packages_produce_nothing() -> None:
    clean = FakeState()
    clean.add_answer("npm", "axios", "1.0.0")
    assert vuln_findings(context([package("axios")], clean)).produced == []
    withdrawn = _state(Severity.HIGH)
    withdrawn.add_advisory("GHSA-1", Severity.HIGH, withdrawn=True)
    assert vuln_findings(context([package("axios")], withdrawn)).produced == []
    ignoring = Policy.model_validate({"ignore": [{"package": "npm:axios"}]})
    assert (
        vuln_findings(context([package("axios")], _state(Severity.HIGH), policy=ignoring)).produced
        == []
    )


def test_vulns_are_reported_for_active_repos_too() -> None:
    ctx = context([package("axios")], _state(Severity.HIGH), mode=ActivityMode.ACTIVE)
    assert vuln_findings(ctx).produced


def test_internal_and_declared_only_usages_are_not_considered() -> None:
    usages = [package("axios", origin=OriginKind.VCS), package("axios", None)]
    result = vuln_findings(context(usages, _state(Severity.HIGH)))
    assert (result.produced, result.unknown) == ([], set())


def test_an_advisory_published_under_several_ids_counts_once() -> None:
    state = _state(Severity.CRITICAL)
    state.add_answer("npm", "axios", "1.0.0", "GHSA-1", "PYSEC-1", "GHSA-other")
    state.add_advisory("PYSEC-1", None, fixed="1.2.0")
    state.add_advisory("GHSA-other", Severity.LOW, fixed="1.2.0")
    pysec = state.advisory_details["PYSEC-1"]
    state.advisory_details["PYSEC-1"] = pysec.model_copy(update={"aliases": ("GHSA-1",)})
    [finding] = vuln_findings(context([package("axios")], state)).produced
    advisories = {a["id"]: a for a in finding.details["advisories"]}
    assert set(advisories) == {"GHSA-1", "GHSA-other"}
    assert advisories["GHSA-1"]["aliases"] == ["PYSEC-1"]
    assert advisories["GHSA-1"]["severity"] == "critical"
    assert finding.material == {"GHSA-1", "GHSA-other", "severity:critical"}


def test_packagist_fixes_match_registry_versions_published_with_a_v_prefix() -> None:
    state = FakeState()
    state.add_package("Packagist", "symfony/http-kernel", "6.4.1", "6.4.2")
    state.add_answer("Packagist", "symfony/http-kernel", "6.4.1", "GHSA-s")
    state.add_advisory(
        "GHSA-s", Severity.HIGH, package=("Packagist", "symfony/http-kernel"), fixed="6.4.2"
    )
    usage = package("symfony/http-kernel", "6.4.1", ecosystem="Packagist")
    [finding] = vuln_findings(context([usage], state)).produced
    assert finding.details["fix"] == {"6.4.1": "6.4.2"}
