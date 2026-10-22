import pytest

from dormouse.db.slugs import MAX_SLUG_LENGTH, slugify, unique_slug


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("work", "work"),
        ("Client Work!", "client-work"),
        ("  --Ünïcode--  ", "n-code"),
        ("", "category"),
        ("!!!", "category"),
        ("a" * 100, "a" * MAX_SLUG_LENGTH),
    ],
)
def test_slugify(name: str, slug: str) -> None:
    assert slugify(name) == slug


def test_unique_slug_avoids_taken_and_reserved_names() -> None:
    assert unique_slug("Work", {"work"}) == "work-2"
    assert unique_slug("Work", {"work", "work-2"}) == "work-3"
    assert unique_slug("System", set()) == "system-2"
    assert unique_slug("uncategorized", set()) == "uncategorized-2"
