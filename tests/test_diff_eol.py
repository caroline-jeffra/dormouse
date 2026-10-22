from datetime import date

import pytest

from dormouse.check.models import EolRelease, Severity
from dormouse.contract.snapshot import Usage
from dormouse.diff.eol import eol_findings
from dormouse.diff.model import FindingType
from dormouse.policy import ActivityMode
from tests.fake_state import T0, FakeState, context, image, package, runtime


def _release(product: str, cycle: str, eol: date | None, *, is_eol: bool = False) -> EolRelease:
    return EolRelease(product=product, cycle=cycle, eol_from=eol, is_eol=is_eol, fetched_at=T0)


def _state() -> FakeState:
    state = FakeState()
    state.releases["php"] = [
        _release("php", "7.4", date(2022, 11, 28), is_eol=True),
        _release("php", "8.1", date(2025, 12, 31)),
        _release("php", "8.2", date(2026, 8, 1)),  # within 90 days of TODAY (2026-06-01)
        _release("php", "8.3", date(2027, 12, 31)),
    ]
    state.releases["nodejs"] = [
        _release("nodejs", "18", date(2025, 4, 30)),
        _release("nodejs", "22", None),
    ]
    state.releases["laravel"] = [_release("laravel", "9", date(2024, 2, 6))]
    state.releases["postgresql"] = [_release("postgresql", "12", date(2024, 11, 21))]
    state.identifiers = {
        "pkg:composer/laravel/framework": "laravel",
        "pkg:docker/library/postgres": "postgresql",
        "pkg:docker/library/php": "php",
    }
    return state


@pytest.mark.parametrize(
    ("usage", "severity", "cycle"),
    [
        (
            runtime("php", version="7.4.33", source_kind="Dockerfile", manifest="Dockerfile"),
            Severity.HIGH,
            "7.4",
        ),
        (runtime("php", constraint="^8.1"), Severity.MODERATE, "8.1"),
        (runtime("php", constraint=">=7.4 <9"), Severity.MODERATE, "7.4"),
        (runtime("php", version="8.2"), Severity.LOW, "8.2"),
        (
            runtime("node", constraint=">=18", source_kind="package.json", manifest="package.json"),
            Severity.MODERATE,
            "18",
        ),
        (
            runtime("node", version="18.20.1", source_kind=".nvmrc", manifest=".nvmrc"),
            Severity.HIGH,
            "18",
        ),
    ],
)
def test_runtime_declarations(usage: Usage, severity: Severity, cycle: str) -> None:
    [finding] = eol_findings(context([usage], _state())).produced
    assert (finding.type, finding.severity, finding.details["cycle"]) == (
        FindingType.EOL,
        severity,
        cycle,
    )


@pytest.mark.parametrize(
    "usage",
    [
        runtime("php", version="8.3.1"),  # supported for a while yet
        runtime("php", constraint="*"),  # minimum 0: no cycle
        runtime("php", version="5.6"),  # no matching cycle
        runtime("node", version="22.1.0", source_kind=".nvmrc", manifest=".nvmrc"),  # no EOL date
        runtime("ruby", version="2.7"),
    ],
)
def test_supported_or_unmatched_declarations_produce_nothing(usage: Usage) -> None:
    result = eol_findings(context([usage], _state()))
    assert (result.produced, result.unknown) == ([], set())


def test_each_declaration_is_a_separate_subject() -> None:
    usages = [runtime("php", constraint="^7.4"), runtime("php", version="7.4.0")]
    findings = eol_findings(context(usages, _state())).produced
    assert sorted(f.key for f in findings) == [
        "php|runtime|composer.json|composer.json|concrete",
        "php|runtime|composer.json|composer.json|range",
    ]


def test_frameworks_match_via_purl() -> None:
    usage = package("laravel/framework", "9.52.0", ecosystem="Packagist", constraint="^9.0")
    [finding] = eol_findings(context([usage], _state())).produced
    assert (finding.details["product"], finding.details["kind"], finding.severity) == (
        "laravel",
        "framework",
        Severity.HIGH,
    )


def test_images_match_via_purl_but_runtime_images_are_left_to_their_runtime_usage() -> None:
    usages = [image("postgres", "12-alpine"), image("php", "7.4-fpm")]
    [finding] = eol_findings(context(usages, _state())).produced
    assert (finding.details["product"], finding.details["kind"], finding.details["cycle"]) == (
        "postgresql",
        "image",
        "12",
    )


def test_eol_is_unknown_until_endoflife_data_exists_and_reported_in_active_repos() -> None:
    usage = runtime("php", version="7.4")
    result = eol_findings(context([usage], FakeState()))
    assert result.unknown == {(FindingType.EOL, "php|runtime|composer.json|composer.json|concrete")}
    assert eol_findings(context([usage], _state(), mode=ActivityMode.ACTIVE)).produced
