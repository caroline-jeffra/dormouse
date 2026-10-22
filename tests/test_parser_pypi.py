from typing import Any

import pytest

from dormouse.contract.snapshot import Usage
from dormouse.ingest.parsers.base import ParseResult
from dormouse.ingest.parsers.pypi import PypiParser
from tests.helpers import assert_parser_contract

PYPI = "https://pypi.org/simple"


def _parse(files: dict[str, str]) -> ParseResult:
    result = PypiParser().parse({k: v.encode() for k, v in files.items()})
    assert_parser_contract(result)
    return result


def _pkgs(result: ParseResult, manifest: str | None = None) -> dict[str, Usage]:
    return {
        u.name: u
        for u in result.usages
        if u.kind == "package" and (manifest is None or u.manifest_path == manifest)
    }


def _lock_pkg(name: str, version: str, deps: list[str] | None = None, **extra: Any) -> str:
    out = f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
    out += f'source = {{ registry = "{PYPI}" }}\n'
    if deps:
        out += "dependencies = [\n" + "".join(f'    {{ name = "{d}" }},\n' for d in deps) + "]\n"
    for key, value in extra.items():
        out += f"{key} = {value}\n"
    return out + "\n"


ROOT = '[[package]]\nname = "app"\nversion = "0.1.0"\nsource = {{ editable = "." }}\n{body}\n'

PYPROJECT = """
[project]
name = "app"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["Requests>=2.0", "typing_extensions"]

[project.optional-dependencies]
cli = ["click~=8.1"]

[dependency-groups]
dev = ["pytest>=8", {include-group = "lint"}]
lint = ["ruff"]
"""


def test_pyproject_direct_dependencies_with_normalised_names_and_scopes() -> None:
    result = _parse({"pyproject.toml": PYPROJECT})
    usages = _pkgs(result)
    assert {n: (u.scope, u.constraint, u.locked) for n, u in usages.items()} == {
        "requests": ("runtime", ">=2.0", False),
        "typing-extensions": ("runtime", None, False),
        "click": ("optional", "~=8.1", False),
        "pytest": ("dev", ">=8", False),
        "ruff": ("dev", None, False),
    }
    assert all(u.ecosystem == "PyPI" and u.direct for u in usages.values())
    assert result.manifests[0].kind == "pyproject"


def test_requires_python_is_a_runtime_constraint() -> None:
    result = _parse({"pyproject.toml": PYPROJECT})
    [runtime] = [u for u in result.usages if u.kind == "runtime"]
    assert (runtime.product, runtime.role, runtime.constraint) == ("python", "constraint", ">=3.12")
    assert runtime.source_kind == "pyproject.toml"


def test_uv_lock_merges_with_pyproject_and_adds_transitives() -> None:
    lock = (
        "version = 1\n"
        + ROOT.format(body='dependencies = [{ name = "requests" }]')
        + _lock_pkg("requests", "2.31.0", ["urllib3"])
        + _lock_pkg("urllib3", "2.0.7")
    )
    result = _parse({"pyproject.toml": PYPROJECT, "uv.lock": lock})
    usages = _pkgs(result)
    req = usages["requests"]
    assert (req.version, req.constraint, req.locked, req.direct, req.depth) == (
        "2.31.0",
        ">=2.0",
        True,
        True,
        0,
    )
    assert (req.origin_kind, req.origin) == ("registry", "https://pypi.org")
    urllib3 = usages["urllib3"]
    assert (urllib3.direct, urllib3.constraint, urllib3.depth, urllib3.scope) == (
        False,
        None,
        1,
        "runtime",
    )
    assert "app" not in usages
    assert result.manifests[0].lockfile_path == "uv.lock"
    assert result.manifests[0].format_version == "1"
    assert usages["click"].locked is False


def test_uv_dependency_groups_make_dev_scope_for_transitives() -> None:
    lock = (
        "version = 1\n"
        + ROOT.format(
            body='[package.dev-dependencies]\ndev = [{ name = "pytest" }]\n'
            "[package.metadata]\nrequires-dist = []"
        )
        + _lock_pkg("pytest", "8.0.0", ["pluggy"])
        + _lock_pkg("pluggy", "1.4.0")
    )
    result = _parse(
        {"pyproject.toml": '[dependency-groups]\ndev = ["pytest>=8"]\n', "uv.lock": lock}
    )
    usages = _pkgs(result)
    assert (usages["pytest"].scope, usages["pytest"].direct) == ("dev", True)
    assert (usages["pluggy"].scope, usages["pluggy"].direct) == ("dev", False)


def test_virtual_and_editable_self_packages_are_skipped() -> None:
    lock = 'version = 1\n[[package]]\nname = "app"\nversion = "0.1.0"\nsource = { virtual = "." }\n'
    assert _pkgs(_parse({"uv.lock": lock})) == {}


def test_uv_git_and_path_sources_are_classified() -> None:
    lock = (
        'version = 1\n[[package]]\nname = "app"\nsource = { virtual = "." }\n'
        'dependencies = [{ name = "g" }, { name = "p" }]\n'
        '[[package]]\nname = "g"\nversion = "1.0"\n'
        'source = { git = "https://gitlab.example.com/example-org/g.git?rev=abc123#abc123" }\n'
        '[[package]]\nname = "p"\nversion = "1.0"\nsource = { directory = "../p" }\n'
    )
    usages = _pkgs(_parse({"uv.lock": lock}))
    assert (usages["g"].origin_kind, usages["g"].pin, usages["g"].pin_ref) == (
        "vcs",
        "commit",
        "abc123",
    )
    assert usages["g"].origin == "https://gitlab.example.com/example-org/g.git"
    assert (usages["p"].origin_kind, usages["p"].origin) == ("path", "../p")


def test_lock_only_uses_the_root_package_for_direct_dependencies() -> None:
    lock = (
        "version = 1\n"
        + ROOT.format(body='dependencies = [{ name = "a" }]')
        + _lock_pkg("a", "1.0.0", ["b"])
        + _lock_pkg("b", "2.0.0")
    )
    result = _parse({"uv.lock": lock})
    assert result.manifests[0].path == "uv.lock"
    usages = _pkgs(result)
    assert (usages["a"].direct, usages["b"].direct) == (True, False)


def test_multiple_locked_versions_of_one_package_are_kept() -> None:
    lock = (
        "version = 1\n"
        + ROOT.format(body='dependencies = [{ name = "a" }]')
        + _lock_pkg("a", "1.0.0")
        + _lock_pkg("a", "2.0.0")
    )
    result = _parse({"uv.lock": lock})
    assert sorted(u.version or "" for u in result.usages) == ["1.0.0", "2.0.0"]


def test_uv_workspace_member_is_resolved_from_the_root_lock() -> None:
    lock = (
        "version = 1\n"
        + ROOT.format(body="")
        + '[[package]]\nname = "member"\nversion = "0.1.0"\nsource = { editable = "pkgs/member" }\n'
        'dependencies = [{ name = "a" }]\n\n' + _lock_pkg("a", "1.0.0")
    )
    result = _parse(
        {
            "pyproject.toml": '[project]\nname = "app"\n',
            "pkgs/member/pyproject.toml": '[project]\nname = "member"\ndependencies = ["a>=1"]\n',
            "uv.lock": lock,
        }
    )
    member = _pkgs(result, "pkgs/member/pyproject.toml")
    assert (member["a"].version, member["a"].lockfile_path) == ("1.0.0", "uv.lock")


def test_requirements_bare_pinned_comments_and_markers() -> None:
    text = """
# a comment
requests
Flask_Login==0.6.3  # trailing comment
django>=4.2,<5 ; python_version >= "3.9"
pinned==1.0 \\
    --hash=sha256:abc
"""
    result = _parse({"requirements.txt": text})
    usages = _pkgs(result)
    assert usages["requests"].version is None
    assert usages["requests"].constraint is None
    assert (usages["flask-login"].version, usages["flask-login"].locked) == ("0.6.3", True)
    assert (usages["django"].constraint, usages["django"].locked) == ("<5,>=4.2", False)
    assert usages["pinned"].version == "1.0"
    assert result.manifests[0].kind == "requirements"
    assert result.warnings == []


def test_requirements_includes_and_urls_warn() -> None:
    text = "-r base.txt\n-e .\n--index-url https://pypi.example.com/simple\nokpkg==1\ngit+https://gitlab.example.com/example-org/x.git\n"
    result = _parse({"requirements.txt": text})
    assert list(_pkgs(result)) == ["okpkg"]
    assert sorted(w.code for w in result.warnings) == [
        "unsupported-directive",
        "unsupported-directive",
        "unsupported-requirement",
    ]


def test_dev_requirements_files_are_dev_scope() -> None:
    result = _parse({"requirements-dev.txt": "pytest\n", "requirements.txt": "flask\n"})
    scopes = {u.name: u.scope for u in result.usages}
    assert scopes == {"pytest": "dev", "flask": "runtime"}


def test_direct_reference_requirement_is_kept_with_origin() -> None:
    result = _parse({"requirements.txt": "pkg @ https://example.com/pkg-1.0.tar.gz\n"})
    [usage] = result.usages
    assert (usage.name, usage.origin) == ("pkg", "https://example.com/pkg-1.0.tar.gz")


@pytest.mark.parametrize(
    ("text", "version"), [("3.12\n", "3.12"), ("3.12.4\n", "3.12.4"), ("# c\n3.11\n", "3.11")]
)
def test_python_version_file(text: str, version: str) -> None:
    result = _parse({".python-version": text})
    [usage] = result.usages
    assert (usage.role, usage.product, usage.version) == ("concrete", "python", version)
    assert result.manifests[0].kind == "python-version"


def test_python_version_alias_is_unresolved() -> None:
    [usage] = _parse({".python-version": "pypy3.10\n"}).usages
    assert (usage.unresolved, usage.raw, usage.version) == (True, "pypy3.10", None)


def test_invalid_toml_and_requirement_lines_warn() -> None:
    result = _parse({"pyproject.toml": "[[[", "uv.lock": "= =", "requirements.txt": "!!bad!!\n"})
    assert sorted(w.code for w in result.warnings) == [
        "invalid-toml",
        "invalid-toml",
        "unparsable-requirement",
    ]


def test_credentials_in_a_direct_reference_never_reach_the_usage() -> None:
    line = "pkg @ git+https://deploy:FAKE-TOKEN@gitlab.example.com/example-org/pkg.git@v1\n"
    [usage] = _parse({"requirements.txt": line}).usages
    assert usage.origin == "git+https://gitlab.example.com/example-org/pkg.git@v1"
    assert "FAKE-TOKEN" not in usage.model_dump_json()
