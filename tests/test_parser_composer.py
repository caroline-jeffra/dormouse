import json
from typing import Any

import pytest

from dormouse.contract.snapshot import Usage
from dormouse.ingest.parsers.base import ParseResult
from dormouse.ingest.parsers.composer import ComposerParser
from tests.helpers import assert_parser_contract


def _parse(files: dict[str, Any]) -> ParseResult:
    data = {k: v if isinstance(v, bytes) else json.dumps(v).encode() for k, v in files.items()}
    result = ComposerParser().parse(data)
    assert_parser_contract(result)
    return result


def _by_name(result: ParseResult) -> dict[str, Usage]:
    return {u.name: u for u in result.usages}


def _locked(name: str, version: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": name,
        "version": version,
        "notification-url": "https://packagist.org/downloads/",
        "source": {"type": "git", "url": f"https://github.com/{name}.git", "reference": "r"},
        **extra,
    }


def test_manifest_only_yields_constraints_and_dev_scope() -> None:
    result = _parse(
        {
            "composer.json": {
                "require": {"Acme/Widgets": "^1.2", "ext-json": "*", "php-64bit": "*"},
                "require-dev": {"acme/testing": "~2.0"},
            }
        }
    )
    usages = _by_name(result)
    assert set(usages) == {"acme/widgets", "acme/testing"}
    widgets = usages["acme/widgets"]
    assert (widgets.ecosystem, widgets.constraint, widgets.scope) == (
        "Packagist",
        "^1.2",
        "runtime",
    )
    assert (widgets.locked, widgets.version, widgets.direct) == (False, None, True)
    assert usages["acme/testing"].scope == "dev"
    assert [m.path for m in result.manifests] == ["composer.json"]
    assert result.manifests[0].kind == "composer"
    assert result.manifests[0].lockfile_path is None


def test_lock_merges_with_manifest_into_one_usage() -> None:
    result = _parse(
        {
            "composer.json": {"require": {"acme/widgets": "^1.2"}},
            "composer.lock": {"packages": [_locked("acme/widgets", "v1.2.3")], "packages-dev": []},
        }
    )
    [usage] = result.usages
    assert (usage.constraint, usage.version, usage.version_raw) == ("^1.2", "1.2.3", "v1.2.3")
    assert (usage.locked, usage.direct) == (True, True)
    assert usage.lockfile_path == "composer.lock"
    assert result.manifests[0].lockfile_path == "composer.lock"


def test_lock_only_packages_are_transitive_and_dev_comes_from_packages_dev() -> None:
    result = _parse(
        {
            "composer.json": {"require": {"acme/a": "^1"}, "require-dev": {"acme/d": "^1"}},
            "composer.lock": {
                "packages": [_locked("acme/a", "1.0.0"), _locked("acme/trans", "2.0.0")],
                "packages-dev": [_locked("acme/d", "1.1.0"), _locked("acme/dtrans", "3.0.0")],
            },
        }
    )
    usages = _by_name(result)
    assert (usages["acme/trans"].direct, usages["acme/trans"].scope) == (False, "runtime")
    assert usages["acme/trans"].constraint is None
    assert (usages["acme/dtrans"].direct, usages["acme/dtrans"].scope) == (False, "dev")
    assert (usages["acme/d"].direct, usages["acme/d"].scope) == (True, "dev")


def test_declared_dependency_missing_from_lock_stays_unlocked() -> None:
    result = _parse(
        {
            "composer.json": {"require": {"acme/a": "^1", "acme/b": "^2"}},
            "composer.lock": {"packages": [_locked("acme/a", "1.0.0")]},
        }
    )
    assert _by_name(result)["acme/b"].locked is False


def test_origin_classification() -> None:
    packages = [
        _locked("acme/pk", "1.0.0"),
        {
            "name": "acme/internal-vcs",
            "version": "1.0.0",
            "source": {"type": "git", "url": "https://gitlab.example.com/example-org/x.git"},
        },
        {
            "name": "acme/local",
            "version": "dev-main",
            "dist": {"type": "path", "url": "../local"},
        },
        {
            "name": "acme/private",
            "version": "1.0.0",
            "dist": {"type": "zip", "url": "https://composer.example.com/dist/private.zip"},
            "notification-url": "https://composer.example.com/downloads/",
        },
        {
            "name": "acme/archive-only",
            "version": "1.0.0",
            "dist": {"type": "zip", "url": "https://downloads.example.org/a.zip"},
        },
        {"name": "acme/mystery", "version": "1.0.0"},
    ]
    result = _parse({"composer.lock": {"packages": packages}})
    usages = _by_name(result)
    assert (usages["acme/pk"].origin_kind, usages["acme/pk"].origin) == (
        "registry",
        "https://packagist.org",
    )
    assert usages["acme/internal-vcs"].origin_kind == "vcs"
    assert usages["acme/internal-vcs"].origin == "https://gitlab.example.com/example-org/x.git"
    assert (usages["acme/local"].origin_kind, usages["acme/local"].origin) == ("path", "../local")
    assert usages["acme/private"].origin_kind == "custom-registry"
    assert usages["acme/private"].origin == "https://composer.example.com"
    assert usages["acme/archive-only"].origin_kind == "custom-registry"
    assert usages["acme/archive-only"].origin == "https://downloads.example.org"
    assert usages["acme/mystery"].origin_kind == "unknown"


def test_git_source_alone_does_not_make_a_package_internal() -> None:
    result = _parse({"composer.lock": {"packages": [_locked("acme/pk", "1.0.0")]}})
    assert result.usages[0].origin_kind == "registry"


def test_declared_composer_repository_marks_custom_registry() -> None:
    result = _parse(
        {
            "composer.json": {
                "repositories": [{"type": "composer", "url": "https://satis.example.com"}],
                "require": {"acme/p": "^1"},
            },
            "composer.lock": {
                "packages": [
                    {
                        "name": "acme/p",
                        "version": "1.0.0",
                        "dist": {"type": "zip", "url": "https://satis.example.com/dist/p.zip"},
                    }
                ]
            },
        }
    )
    assert result.usages[0].origin_kind == "custom-registry"


@pytest.mark.parametrize(
    ("version", "ref"),
    [("dev-master", "master"), ("dev-feature/x", "feature/x"), ("1.x-dev", "1.x")],
)
def test_branch_versions_are_pinned_to_a_branch(version: str, ref: str) -> None:
    result = _parse({"composer.lock": {"packages": [_locked("acme/b", version)]}})
    [usage] = result.usages
    assert (usage.pin, usage.pin_ref, usage.version) == ("branch", ref, version)


def test_tagged_versions_have_no_pin() -> None:
    result = _parse({"composer.lock": {"packages": [_locked("acme/b", "v2.0.0")]}})
    assert result.usages[0].pin is None


def test_branch_constraint_without_lock_is_a_branch_pin() -> None:
    result = _parse({"composer.json": {"require": {"acme/b": "dev-master as 1.0.x-dev"}}})
    assert (result.usages[0].pin, result.usages[0].pin_ref) == ("branch", "master")


@pytest.mark.parametrize(
    "constraint", ["^8.4", ">=7.4", "^7.4 || ^8.0", "^7.4|^8.0", "~8.1.0", ">=8.1 <8.4"]
)
def test_require_php_styles_become_runtime_constraints(constraint: str) -> None:
    result = _parse({"composer.json": {"require": {"php": constraint}}})
    [usage] = result.usages
    assert (usage.ecosystem, usage.kind, usage.role) == ("runtime", "runtime", "constraint")
    assert (usage.product, usage.name, usage.constraint) == ("php", "php", constraint)
    assert usage.source_kind == "composer.json"


def test_absent_require_php_yields_no_runtime_usage() -> None:
    result = _parse({"composer.json": {"require": {"acme/a": "^1"}}})
    assert [u.name for u in result.usages] == ["acme/a"]


def test_config_platform_php_is_a_concrete_runtime() -> None:
    result = _parse(
        {"composer.json": {"require": {"php": "^8.1"}, "config": {"platform": {"php": "8.1.2"}}}}
    )
    roles = {str(u.role): u for u in result.usages}
    assert roles["constraint"].constraint == "^8.1"
    assert (roles["concrete"].version, roles["concrete"].product) == ("8.1.2", "php")


def test_invalid_json_is_a_warning_not_a_crash() -> None:
    result = _parse({"composer.json": b"{not json", "composer.lock": b"[]"})
    assert result.usages == []
    assert {(w.code, w.path) for w in result.warnings} == {
        ("invalid-json", "composer.json"),
        ("unexpected-structure", "composer.lock"),
    }


def test_each_directory_is_its_own_project() -> None:
    result = _parse(
        {
            "composer.json": {"require": {"acme/a": "^1"}},
            "sub/app/composer.json": {"require": {"acme/a": "^2"}},
            "sub/app/composer.lock": {"packages": [_locked("acme/a", "2.0.0")]},
        }
    )
    assert sorted(m.path for m in result.manifests) == ["composer.json", "sub/app/composer.json"]
    assert {u.manifest_path: u.constraint for u in result.usages} == {
        "composer.json": "^1",
        "sub/app/composer.json": "^2",
    }
    nested = next(u for u in result.usages if u.manifest_path.startswith("sub"))
    assert nested.lockfile_path == "sub/app/composer.lock"


def test_lock_without_manifest_is_still_inventoried() -> None:
    result = _parse({"composer.lock": {"packages": [_locked("acme/a", "1.0.0")]}})
    assert result.manifests[0].path == "composer.lock"
    assert result.usages[0].direct is False


def test_credentials_in_source_and_dist_urls_never_reach_the_usage() -> None:
    packages = [
        {
            "name": "acme/vcs",
            "version": "1.0.0",
            "source": {
                "type": "git",
                "url": "https://gitlab-ci-token:FAKE-TOKEN@gitlab.example.com/example-org/x.git",
            },
        },
        {
            "name": "acme/path",
            "version": "dev-main",
            "dist": {"type": "path", "url": "https://u:FAKE-TOKEN@files.example.com/p.zip"},
        },
    ]
    result = _parse({"composer.lock": {"packages": packages}})
    usages = _by_name(result)
    assert usages["acme/vcs"].origin == "https://gitlab.example.com/example-org/x.git"
    assert usages["acme/path"].origin == "https://files.example.com/p.zip"
    for usage in result.usages:
        assert "FAKE-TOKEN" not in usage.model_dump_json()
