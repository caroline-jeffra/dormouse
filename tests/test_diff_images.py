from dormouse.check.models import ImageState, TargetStatus
from dormouse.diff.images import image_bumps
from dormouse.diff.model import FindingType
from dormouse.policy import ActivityMode
from tests.fake_state import T0, FakeState, context, image

TAGS = (
    "8.1-fpm",
    "8.2-fpm",
    "8.3-fpm",
    "8.4-fpm-alpine",
    "9.0-cli",
    "8.3.7-fpm",
    "8.3.9-fpm",
    "latest",
)


def _state(tags: tuple[str, ...] = TAGS, status: TargetStatus = TargetStatus.OK) -> FakeState:
    state = FakeState()
    state.images[("docker.io", "library/php")] = ImageState(
        registry="docker.io", repository="library/php", status=status, tags=tags, checked_at=T0
    )
    return state


def test_newest_tag_with_the_same_variant_and_precision() -> None:
    [finding] = image_bumps(context([image("php", "8.1-fpm")], _state())).produced
    assert (finding.type, finding.key) == (FindingType.BUMP_IMAGE, "library/php|-fpm|Dockerfile")
    assert (finding.details["current"], finding.details["latest"], finding.details["level"]) == (
        "8.1-fpm",
        "8.3-fpm",
        "minor",
    )
    assert finding.material == {"latest:8.3-fpm"}


def test_patch_level_moves_are_not_bumps() -> None:
    assert image_bumps(context([image("php", "8.3.7-fpm")], _state())).produced == []


def test_latest_and_newest_tags_are_not_bumps() -> None:
    usages = [image("php", "latest"), image("php", "8.3-fpm"), image("php", None)]
    assert image_bumps(context(usages, _state())).produced == []


def test_active_repos_unknown_and_unresolvable_images() -> None:
    usage = image("php", "8.1-fpm")
    assert image_bumps(context([usage], _state(), mode=ActivityMode.ACTIVE)).produced == []
    result = image_bumps(context([usage], FakeState()))
    assert result.unknown == {(FindingType.BUMP_IMAGE, "library/php|-fpm|Dockerfile")}
    gone = image_bumps(context([usage], _state((), TargetStatus.UNRESOLVABLE)))
    assert (gone.produced, gone.unknown) == ([], set())
    private = image("grp/img", "1.0", registry="registry.gitlab.example.com")
    assert image_bumps(context([private], FakeState())).unknown == set()
