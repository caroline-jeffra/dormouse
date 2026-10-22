from time import perf_counter

import pytest

from dormouse.contract.identity import (
    local_identity,
    normalise_remote,
    redact_embedded_urls,
    redact_url,
)
from dormouse.contract.snapshot import Usage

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


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://oauth2:glpat-FAKE0000@gitlab.example.com/example-org/app.git",
            "https://gitlab.example.com/example-org/app.git",
        ),
        (
            "https://ghp_FAKE0000@git.example.com/example-org/app.git",
            "https://git.example.com/example-org/app.git",
        ),
        (
            "git+https://user:FAKE-pass@gitlab.example.com/example-org/lib.git#v1.2.0",
            "git+https://gitlab.example.com/example-org/lib.git#v1.2.0",
        ),
        (
            "https://u:p%40ss@gitlab.example.com:8443/example-org/app.git",
            "https://gitlab.example.com:8443/example-org/app.git",
        ),
        (
            "ssh://git@gitlab.example.com:2222/example-org/app.git",
            "ssh://git@gitlab.example.com:2222/example-org/app.git",
        ),
        (
            "ssh://git:FAKE@gitlab.example.com/example-org/app.git",
            "ssh://gitlab.example.com/example-org/app.git",
        ),
        (
            "https://gitlab.example.com/api/v4/projects/1/packages/pypi/simple"
            "?private_token=FAKE&format=json&access_token=FAKE&password=FAKE",
            "https://gitlab.example.com/api/v4/projects/1/packages/pypi/simple?format=json",
        ),
        (
            "https://registry.example.com/pkg.tgz?token=FAKE",
            "https://registry.example.com/pkg.tgz",
        ),
        (
            "git@gitlab.example.com:example-org/app.git",
            "git@gitlab.example.com:example-org/app.git",
        ),
        (
            "deploy:FAKE-pass@gitlab.example.com:example-org/app.git",
            "gitlab.example.com:example-org/app.git",
        ),
        (
            "https://gitlab.example.com/example-org/app.git",
            "https://gitlab.example.com/example-org/app.git",
        ),
        ("/srv/git/app.git", "/srv/git/app.git"),
        ("", ""),
        ("https://user:FAKE@[::1/broken", "https://[::1/broken"),
    ],
)
def test_redact_url_strips_credentials(url: str, expected: str) -> None:
    assert redact_url(url) == expected


def test_redacted_remote_keeps_its_identity() -> None:
    url = "https://oauth2:glpat-FAKE0000@gitlab.example.com/example-org/app.git"
    assert normalise_remote(redact_url(url)) == normalise_remote(url) == CANONICAL


def test_embedded_url_redaction_is_linear_on_long_letter_runs() -> None:
    start = perf_counter()
    for constraint in ("a" * 200_000, "a" * 200_000 + "://", "1a" * 100_000 + "://"):
        usage = Usage(
            ecosystem="npm",
            name="x",
            kind="package",
            source_kind="package.json",
            constraint=constraint,
            manifest_path="package.json",
        )
        assert usage.constraint == constraint
    assert perf_counter() - start < 0.5


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pkg @ git+https://u:p@h.example/r.git", "pkg @ git+https://h.example/r.git"),
        ("1+https://u:p@h.example/r", "1+https://h.example/r"),
        ("no url here", "no url here"),
    ],
)
def test_redact_embedded_urls_keeps_prefix_and_strips_credentials(text: str, expected: str) -> None:
    assert redact_embedded_urls(text) == expected
