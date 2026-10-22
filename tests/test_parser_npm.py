import json
from typing import Any

import pytest

from dormouse.contract.snapshot import Usage
from dormouse.ingest.parsers.base import ParseResult
from dormouse.ingest.parsers.npm import NpmParser
from tests.helpers import assert_parser_contract

REGISTRY = "https://registry.npmjs.org"


def _parse(files: dict[str, Any]) -> ParseResult:
    data = {k: v if isinstance(v, bytes) else json.dumps(v).encode() for k, v in files.items()}
    result = NpmParser().parse(data)
    assert_parser_contract(result)
    return result


def _pkgs(result: ParseResult, manifest: str = "package.json") -> dict[str, Usage]:
    return {u.name: u for u in result.usages if u.manifest_path == manifest and u.kind == "package"}


def _entry(name: str, version: str, **extra: Any) -> dict[str, Any]:
    return {
        "version": version,
        "resolved": f"{REGISTRY}/{name}/-/{name.rsplit('/', maxsplit=1)[-1]}-{version}.tgz",
        **extra,
    }


def _lock(packages: dict[str, Any], version: int = 3) -> dict[str, Any]:
    return {"lockfileVersion": version, "packages": packages}


def test_manifest_only_sections_map_to_scopes() -> None:
    result = _parse(
        {
            "package.json": {
                "dependencies": {"left-pad": "^1.3.0"},
                "devDependencies": {"@types/node": "^20"},
                "optionalDependencies": {"fsevents": "*"},
                "peerDependencies": {"react": ">=18"},
            }
        }
    )
    usages = _pkgs(result)
    assert {n: (u.scope, u.constraint, u.locked) for n, u in usages.items()} == {
        "left-pad": ("runtime", "^1.3.0", False),
        "@types/node": ("dev", "^20", False),
        "fsevents": ("optional", "*", False),
        "react": ("peer", ">=18", False),
    }
    assert all(u.ecosystem == "npm" and u.direct for u in usages.values())
    assert result.manifests[0].kind == "npm"


def test_lock_v3_merges_direct_deps_and_lists_transitives_with_depth() -> None:
    result = _parse(
        {
            "package.json": {"dependencies": {"a": "^1.0.0"}, "devDependencies": {"@s/dev": "^2"}},
            "package-lock.json": _lock(
                {
                    "": {"dependencies": {"a": "^1.0.0"}},
                    "node_modules/a": _entry("a", "1.2.3"),
                    "node_modules/b": _entry("b", "0.1.0"),
                    "node_modules/a/node_modules/b": _entry("b", "0.0.9"),
                    "node_modules/@s/dev": _entry("@s/dev", "2.0.1", dev=True),
                    "node_modules/@s/dev-trans": _entry("@s/dev-trans", "1.0.0", dev=True),
                }
            ),
        }
    )
    [manifest] = result.manifests
    assert (manifest.lockfile_path, manifest.format_version) == ("package-lock.json", "3")
    usages = _pkgs(result)
    a = usages["a"]
    assert (a.version, a.constraint, a.locked, a.direct, a.depth) == (
        "1.2.3",
        "^1.0.0",
        True,
        True,
        0,
    )
    assert a.origin_kind == "registry"
    assert (usages["@s/dev"].scope, usages["@s/dev"].direct) == ("dev", True)
    transitive = [u for u in result.usages if u.name == "b"]
    assert sorted((u.version, u.depth, u.direct) for u in transitive) == [
        ("0.0.9", 1, False),
        ("0.1.0", 0, False),
    ]
    assert usages["@s/dev-trans"].scope == "dev"
    assert usages["@s/dev-trans"].constraint is None


def test_nested_transitive_keys_of_one_name_do_not_collide() -> None:
    result = _parse(
        {
            "package-lock.json": _lock(
                {
                    "node_modules/x": _entry("x", "1.0.0"),
                    "node_modules/p/node_modules/x": _entry("x", "2.0.0"),
                    "node_modules/q/node_modules/x": _entry("x", "3.0.0"),
                }
            )
        }
    )
    assert sorted(u.version or "" for u in result.usages) == ["1.0.0", "2.0.0", "3.0.0"]
    assert len({u.key for u in result.usages}) == 3


def test_lock_v2_is_read_like_v3() -> None:
    result = _parse(
        {
            "package.json": {"dependencies": {"a": "^1"}},
            "package-lock.json": {
                "lockfileVersion": 2,
                "packages": {"node_modules/a": _entry("a", "1.1.1")},
                "dependencies": {"a": {"version": "1.1.1"}},
            },
        }
    )
    assert result.manifests[0].format_version == "2"
    assert _pkgs(result)["a"].version == "1.1.1"


def test_lock_v1_warns_and_falls_back_to_manifest_constraints() -> None:
    result = _parse(
        {
            "package.json": {"dependencies": {"a": "^1"}},
            "package-lock.json": {
                "lockfileVersion": 1,
                "dependencies": {"a": {"version": "1.1.1"}},
            },
        }
    )
    assert [(w.code, w.path) for w in result.warnings] == [
        ("unsupported-lockfile", "package-lock.json")
    ]
    [usage] = result.usages
    assert (usage.locked, usage.version, usage.constraint) == (False, None, "^1")
    assert result.manifests[0].lockfile_path is None


@pytest.mark.parametrize(
    ("flags", "scope"),
    [
        ({}, "runtime"),
        ({"dev": True}, "dev"),
        ({"optional": True}, "optional"),
        ({"devOptional": True}, "optional"),
        ({"peer": True}, "peer"),
    ],
)
def test_transitive_scope_comes_from_lock_flags(flags: dict[str, bool], scope: str) -> None:
    result = _parse({"package-lock.json": _lock({"node_modules/t": _entry("t", "1.0.0", **flags)})})
    assert result.usages[0].scope == scope


def test_workspace_members_deps_are_direct_and_resolved_from_the_shared_lock() -> None:
    result = _parse(
        {
            "package.json": {"workspaces": ["packages/*"], "devDependencies": {"root-dev": "^1"}},
            "packages/web/package.json": {"dependencies": {"shared": "^2", "web-only": "^3"}},
            "package-lock.json": _lock(
                {
                    "": {"workspaces": ["packages/*"], "devDependencies": {"root-dev": "^1"}},
                    "node_modules/root-dev": _entry("root-dev", "1.0.0", dev=True),
                    "node_modules/shared": _entry("shared", "2.5.0"),
                    "node_modules/@ws/web": {"resolved": "packages/web", "link": True},
                    "packages/web": {"name": "@ws/web", "dependencies": {"shared": "^2"}},
                    "packages/web/node_modules/web-only": _entry("web-only", "3.0.1"),
                }
            ),
        }
    )
    member = _pkgs(result, "packages/web/package.json")
    assert (member["shared"].version, member["shared"].direct, member["shared"].locked) == (
        "2.5.0",
        True,
        True,
    )
    assert (member["web-only"].version, member["web-only"].depth) == ("3.0.1", 0)
    assert member["web-only"].lockfile_path == "package-lock.json"
    assert "@ws/web" not in {u.name for u in result.usages}
    root = _pkgs(result)
    assert root["root-dev"].direct is True


def test_origin_classification() -> None:
    result = _parse(
        {
            "package-lock.json": _lock(
                {
                    "node_modules/reg": _entry("reg", "1.0.0"),
                    "node_modules/priv": {
                        "version": "1.0.0",
                        "resolved": "https://npm.example.com/priv/-/priv-1.0.0.tgz",
                    },
                    "node_modules/gitdep": {
                        "version": "1.0.0",
                        "resolved": "git+ssh://git@gitlab.example.com/example-org/gitdep.git#abc123",
                    },
                    "node_modules/loc": {"resolved": "../loc", "link": True},
                    "node_modules/none": {"version": "1.0.0"},
                }
            )
        }
    )
    kinds = {u.name: u.origin_kind for u in result.usages}
    assert kinds == {
        "reg": "registry",
        "priv": "custom-registry",
        "gitdep": "vcs",
        "none": "unknown",
    }
    assert {u.name: u.origin for u in result.usages}["priv"] == "https://npm.example.com"


def test_manifest_only_path_and_git_constraints_are_classified() -> None:
    result = _parse(
        {
            "package.json": {
                "dependencies": {
                    "loc": "file:../loc",
                    "gh": "github:example-org/gh#v1",
                    "plain": "^1",
                }
            }
        }
    )
    kinds = {u.name: u.origin_kind for u in result.usages}
    assert kinds == {"loc": "path", "gh": "vcs", "plain": None}


def test_lock_only_project_is_inventoried() -> None:
    result = _parse(
        {
            "package-lock.json": _lock(
                {"": {"dependencies": {"a": "^1"}}, "node_modules/a": _entry("a", "1.0.0")}
            )
        }
    )
    assert result.manifests[0].path == "package-lock.json"
    assert (result.usages[0].direct, result.usages[0].constraint) == (True, "^1")


def test_engines_node_is_a_runtime_constraint() -> None:
    result = _parse({"package.json": {"engines": {"node": ">=18.0.0 <23"}}})
    [usage] = result.usages
    assert (usage.ecosystem, usage.kind, usage.role) == ("runtime", "runtime", "constraint")
    assert (usage.product, usage.name, usage.constraint) == ("node", "node", ">=18.0.0 <23")
    assert usage.source_kind == "package.json"


@pytest.mark.parametrize(
    ("text", "version"),
    [("v20.15.1\n", "20.15.1"), ("24", "24"), ("  20.11  ", "20.11"), ("﻿18\r\n", "18")],
)
def test_nvmrc_versions_are_concrete_runtimes(text: str, version: str) -> None:
    result = _parse({".nvmrc": text.encode()})
    [usage] = result.usages
    assert (usage.role, usage.product, usage.version) == ("concrete", "node", version)
    assert usage.source_kind == ".nvmrc"
    assert result.manifests[0].kind == "nvmrc"


@pytest.mark.parametrize("text", ["lts/*", "node", "lts/iron"])
def test_nvmrc_aliases_are_unresolved(text: str) -> None:
    [usage] = _parse({".nvmrc": text.encode()}).usages
    assert (usage.unresolved, usage.raw, usage.version) == (True, text, None)


def test_invalid_json_is_a_warning() -> None:
    result = _parse({"package.json": b"{nope", "package-lock.json": b"[1]"})
    assert result.usages == []
    assert {w.code for w in result.warnings} == {"invalid-json", "unexpected-structure"}


def test_identical_copies_at_several_nesting_levels_collapse_to_the_shallowest() -> None:
    result = _parse(
        {
            "package-lock.json": _lock(
                {
                    "node_modules/p/node_modules/x": _entry("x", "1.0.0"),
                    "node_modules/x": _entry("x", "1.0.0"),
                }
            )
        }
    )
    [usage] = result.usages
    assert usage.depth == 0


def test_credentials_in_a_resolved_url_never_reach_the_usage() -> None:
    resolved = "git+https://oauth2:FAKE-TOKEN@gitlab.example.com/example-org/gitdep.git#abc123"
    result = _parse(
        {
            "package-lock.json": _lock(
                {"node_modules/gitdep": {"version": "1.0.0", "resolved": resolved}}
            )
        }
    )
    [usage] = result.usages
    assert usage.origin == "git+https://gitlab.example.com/example-org/gitdep.git#abc123"
    assert "FAKE-TOKEN" not in usage.model_dump_json()


def _aliased(real: str, version: str) -> dict[str, Any]:
    """A lock entry for an alias: npm records the real package in ``name``."""
    return {**_entry(real, version), "name": real}


def test_lock_backed_alias_is_reported_under_the_real_package_name() -> None:
    result = _parse(
        {
            "package.json": {"dependencies": {"foo": "npm:real@^1.0.0", "plain": "^2"}},
            "package-lock.json": _lock(
                {
                    "": {"dependencies": {"foo": "npm:real@^1.0.0", "plain": "^2"}},
                    "node_modules/foo": _aliased("real", "1.4.2"),
                    "node_modules/plain": _entry("plain", "2.0.0"),
                }
            ),
        }
    )
    usages = _pkgs(result)
    assert set(usages) == {"real", "plain"}
    real = usages["real"]
    assert (real.alias, real.version, real.locked, real.direct) == ("foo", "1.4.2", True, True)
    assert real.constraint == "npm:real@^1.0.0"
    assert usages["plain"].alias is None


def test_lock_entry_name_wins_over_the_spec() -> None:
    result = _parse(
        {
            "package.json": {"dependencies": {"foo": "npm:@scope/other@^1"}},
            "package-lock.json": _lock(
                {
                    "": {"dependencies": {"foo": "npm:@scope/other@^1"}},
                    "node_modules/foo": _aliased("@scope/real", "1.0.0"),
                }
            ),
        }
    )
    assert {(u.name, u.alias) for u in _pkgs(result).values()} == {("@scope/real", "foo")}


def test_manifest_only_alias_takes_the_name_from_the_spec() -> None:
    result = _parse(
        {
            "package.json": {
                "dependencies": {
                    "a": "npm:real@^1",
                    "b": "npm:@scope/pkg@~2.0.0",
                    "c": "npm:@scope/unversioned",
                    "d": "npm:bare",
                    "same": "npm:same@1",
                }
            }
        }
    )
    got = {u.alias or u.name: (u.name, u.alias) for u in _pkgs(result).values()}
    assert got == {
        "a": ("real", "a"),
        "b": ("@scope/pkg", "b"),
        "c": ("@scope/unversioned", "c"),
        "d": ("bare", "d"),
        "same": ("same", None),
    }
    assert all(not u.locked for u in _pkgs(result).values())


def test_a_transitive_alias_is_reported_under_its_real_name() -> None:
    result = _parse(
        {
            "package.json": {"dependencies": {"host": "^1"}},
            "package-lock.json": _lock(
                {
                    "": {"dependencies": {"host": "^1"}},
                    "node_modules/host": _entry("host", "1.0.0"),
                    "node_modules/inner": _aliased("real", "3.1.0"),
                }
            ),
        }
    )
    transitive = next(u for u in result.usages if not u.direct)
    assert (transitive.name, transitive.alias, transitive.version) == ("real", "inner", "3.1.0")


def test_a_plain_package_has_no_alias() -> None:
    result = _parse({"package.json": {"dependencies": {"left-pad": "^1"}}})
    assert all(u.alias is None for u in result.usages)
