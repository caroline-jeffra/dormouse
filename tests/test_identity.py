import pytest

from dormouse.contract.identity import local_identity, normalise_remote

CANONICAL = "gitlab.example.com/example-org/app"


@pytest.mark.parametrize(
    "url",
    [
        "git@gitlab.example.com:example-org/app.git",
        "https://gitlab.example.com/example-org/app.git",
        "https://gitlab.example.com/example-org/app",
        "https://gitlab.example.com/example-org/app/",
        "ssh://git@gitlab.example.com:2222/example-org/app.git",
        "https://user:s3cret@gitlab.example.com:8443/example-org/app.git",
        "HTTPS://GitLab.Example.com/Example-Org/App.git",
        "  git@gitlab.example.com:example-org/app.git\n",
    ],
)
def test_equivalent_remotes_share_one_identity(url: str) -> None:
    assert normalise_remote(url) == CANONICAL


def test_nested_namespaces_are_kept() -> None:
    assert (
        normalise_remote("git@gitlab.example.com:example-org/team/sub/app.git")
        == "gitlab.example.com/example-org/team/sub/app"
    )


def test_different_repos_differ() -> None:
    assert normalise_remote("git@gitlab.example.com:example-org/other.git") != CANONICAL


def test_local_identity_includes_host_and_path_and_changes_when_moved() -> None:
    a = local_identity("laptop", "/home/example/code/app")
    b = local_identity("laptop", "/home/example/archive/app")
    assert a == "local:laptop:/home/example/code/app"
    assert a != b
