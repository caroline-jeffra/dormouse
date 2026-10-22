from dormouse.check.models import Severity
from dormouse.diff.drift import runtime_drift, unpinned_images
from dormouse.diff.model import FindingType
from tests.fake_state import FakeState, context, image, runtime


def test_concrete_sources_disagreeing_on_major_minor_drift() -> None:
    usages = [
        runtime("php", version="8.1", source_kind=".gitlab-ci.yml", manifest=".gitlab-ci.yml"),
        runtime("php", version="8.2.7", source_kind="Dockerfile", manifest="Dockerfile"),
        runtime("php", version="8.2", source_kind="composer.json"),
        runtime("php", constraint="^7.4"),  # ranges never count as drift
    ]
    [finding] = runtime_drift(context(usages, FakeState())).produced
    assert (finding.type, finding.key, finding.severity) == (
        FindingType.RUNTIME_DRIFT,
        "php",
        Severity.MODERATE,
    )
    assert finding.details["versions"] == ["8.1", "8.2"]
    assert len(finding.details["sources"]) == 3
    assert finding.material == {"8.1", "8.2"}


def test_agreeing_sources_and_single_sources_do_not_drift() -> None:
    usages = [
        runtime("node", version="20.15.1", source_kind=".nvmrc", manifest=".nvmrc"),
        runtime("node", version="v20", source_kind="Dockerfile", manifest="Dockerfile"),
        runtime(
            "python", version="3.12", source_kind=".python-version", manifest=".python-version"
        ),
    ]
    assert runtime_drift(context(usages, FakeState())).produced == []


def test_untagged_and_latest_images_are_unpinned_once_per_manifest() -> None:
    usages = [
        image("redis", None),
        image("redis", "latest"),
        image("nginx", "latest", manifest="compose.yml"),
        image("php", "8.2-fpm"),
        image("node", None).model_copy(update={"digest": "sha256:" + "a" * 64}),
        image("${BASE}", None).model_copy(update={"unresolved": True}),
    ]
    findings = unpinned_images(context(usages, FakeState())).produced
    assert [(f.type, f.key) for f in findings] == [
        (FindingType.UNPINNED, "redis|Dockerfile"),
        (FindingType.UNPINNED, "nginx|compose.yml"),
    ]
