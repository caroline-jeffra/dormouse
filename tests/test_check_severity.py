from typing import Any

import pytest

from dormouse.check.models import Severity
from dormouse.check.severity import advisory_severity

V3_HIGH = "CVSS:3.1/AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:L/A:L"  # 7.0
V3_MEDIUM = "CVSS:3.1/AV:N/AC:H/PR:L/UI:R/S:U/C:L/I:L/A:L"
V4_CRITICAL = "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"  # 9.3


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"id": "MAL-2024-1", "database_specific": {"severity": "LOW"}}, Severity.CRITICAL),
        (
            {
                "id": "GHSA-x",
                "database_specific": {"severity": "MODERATE"},
                "severity": [{"type": "CVSS_V3", "score": V3_HIGH}],
            },
            Severity.MODERATE,
        ),
        ({"id": "GHSA-x", "database_specific": {"severity": "medium"}}, Severity.MODERATE),
        ({"id": "PYSEC-x", "severity": [{"type": "CVSS_V3", "score": V3_HIGH}]}, Severity.HIGH),
        ({"id": "x", "severity": [{"type": "CVSS_V4", "score": V4_CRITICAL}]}, Severity.CRITICAL),
        (
            {
                "id": "x",
                "severity": [
                    {"type": "CVSS_V3", "score": V3_MEDIUM},
                    {"type": "CVSS_V4", "score": V4_CRITICAL},
                ],
            },
            Severity.CRITICAL,
        ),
        ({"id": "x", "severity": [{"type": "CVSS_V3", "score": "garbage"}]}, None),
        (
            {"id": "x", "severity": [{"type": "CVSS_V2", "score": "AV:N/AC:L/Au:N/C:P/I:P/A:P"}]},
            None,
        ),
        ({"id": "x", "database_specific": {"severity": "UNKNOWN"}}, None),
        ({"id": "x"}, None),
        ({"id": "x", "severity": "not-a-list", "database_specific": "nope"}, None),
    ],
)
def test_advisory_severity_precedence(record: dict[str, Any], expected: Severity | None) -> None:
    assert advisory_severity(record) == expected
