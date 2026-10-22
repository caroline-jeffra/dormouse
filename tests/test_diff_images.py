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


def test_date_stamped_tags_are_never_bump_targets() -> None:
    state = _state(("3", "3.20", "20250108", "20250115"))
    assert image_bumps(context([image("php", "3")], state)).produced == []
    [finding] = image_bumps(context([image("php", "3")], _state(("3", "4", "20250108")))).produced
    assert finding.details["latest"] == "4"


def test_a_date_stamped_current_tag_gets_no_bump_as_new_stamps_arrive() -> None:
    usage = image("php", "20240101")
    for tags in [("20240101", "20250108"), ("20240101", "20250108", "20250115", "2026")]:
        assert image_bumps(context([usage], _state(tags))).produced == []


def test_a_six_digit_first_part_is_a_date_scheme_even_with_leading_zeros() -> None:
    state = _state(("1", "2", "000001"))
    [finding] = image_bumps(context([image("php", "1")], state)).produced
    assert finding.details["latest"] == "2"


def test_variant_text_does_not_count_towards_a_date_stamp() -> None:
    state = _state(("8-fpm-alpine", "9-fpm-alpine", "20250108-fpm-alpine"))
    [finding] = image_bumps(context([image("php", "8-fpm-alpine")], state)).produced
    assert finding.details["latest"] == "9-fpm-alpine"
