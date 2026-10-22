from fnmatch import fnmatchcase
from time import perf_counter

import pytest

from dormouse.contract.snapshot import Usage
from dormouse.ingest.parsers.base import ParseResult
from dormouse.ingest.parsers.docker import MAX_EXPANDED, DockerParser, expand
from tests.helpers import assert_parser_contract


def _parse(files: dict[str, str]) -> ParseResult:
    result = DockerParser().parse({k: v.encode() for k, v in files.items()})
    assert_parser_contract(result)
    return result


def _images(result: ParseResult) -> list[Usage]:
    return [u for u in result.usages if u.kind == "image"]


def _runtimes(result: ParseResult) -> list[Usage]:
    return [u for u in result.usages if u.kind == "runtime"]


def test_from_line_is_split_into_registry_repository_tag() -> None:
    result = _parse({"Dockerfile": "FROM registry.example.com:5000/team/app:1.2.3\n"})
    [image] = _images(result)
    assert (image.registry, image.repository, image.tag, image.digest) == (
        "registry.example.com:5000",
        "team/app",
        "1.2.3",
        None,
    )
    assert (image.ecosystem, image.role, image.name) == (
        "docker",
        "image",
        "registry.example.com:5000/team/app",
    )
    assert (image.source_kind, image.unresolved) == ("Dockerfile", False)
    assert result.manifests[0].kind == "dockerfile"


@pytest.mark.parametrize(
    ("ref", "registry", "repository", "tag", "digest"),
    [
        ("nginx", None, "nginx", None, None),
        ("nginx:1.25-alpine", None, "nginx", "1.25-alpine", None),
        ("example-org/tool:v2", None, "example-org/tool", "v2", None),
        ("localhost/tool:dev", "localhost", "tool", "dev", None),
        (
            "ghcr.io/example-org/tool@sha256:abc123",
            "ghcr.io",
            "example-org/tool",
            None,
            "sha256:abc123",
        ),
        (
            "ghcr.io/example-org/tool:1@sha256:abc123",
            "ghcr.io",
            "example-org/tool",
            "1",
            "sha256:abc123",
        ),
    ],
)
def test_image_reference_splitting(
    ref: str, registry: str | None, repository: str, tag: str | None, digest: str | None
) -> None:
    [image] = _images(_parse({"Dockerfile": f"FROM {ref}\n"}))
    assert (image.registry, image.repository, image.tag, image.digest) == (
        registry,
        repository,
        tag,
        digest,
    )


def test_global_arg_defaults_are_substituted() -> None:
    text = "ARG REG=registry.example.com\nARG V=8.2\nFROM ${REG}/php:$V AS prod\nRUN true\n"
    [image] = _images(_parse({"Dockerfile": text}))
    assert (image.registry, image.repository, image.tag) == ("registry.example.com", "php", "8.2")


def test_arg_with_inline_default_expansion() -> None:
    [image] = _images(_parse({"Dockerfile": "ARG V\nFROM node:${V:-20}\n"}))
    assert image.tag == "20"


def test_unresolved_variables_are_flagged_with_the_raw_reference() -> None:
    text = "ARG V=8.2\nFROM ${REGISTRY}/php:${V} AS prod\n"
    result = _parse({"Dockerfile": text})
    [image] = _images(result)
    assert (image.unresolved, image.raw) == (True, "${REGISTRY}/php:${V}")
    assert _runtimes(result) == []


def test_stage_references_and_scratch_are_skipped() -> None:
    text = "FROM node:20 AS build\nFROM build AS test\nFROM Build\nFROM scratch\nFROM nginx\n"
    assert [i.repository for i in _images(_parse({"Dockerfile": text}))] == ["node", "nginx"]


def test_platform_flag_continuations_comments_and_directives() -> None:
    text = (
        "# syntax=docker/dockerfile:1\n"
        "# a comment\n"
        "FROM --platform=linux/amd64 \\\n"
        "  # comment inside continuation\n"
        "  python:3.12-slim AS base\n"
    )
    [image] = _images(_parse({"Dockerfile": text}))
    assert (image.repository, image.tag) == ("python", "3.12-slim")


def test_heredoc_bodies_are_opaque() -> None:
    text = "FROM alpine:3.19\nRUN <<EOF\nFROM fake:1\nEOF\nFROM busybox\n"
    assert [i.repository for i in _images(_parse({"Dockerfile": text}))] == ["alpine", "busybox"]


def test_lowercase_instructions_and_crlf() -> None:
    [image] = _images(_parse({"Dockerfile": "from alpine:3.19 as x\r\nrun true\r\n"}))
    assert image.repository == "alpine"


@pytest.mark.parametrize(
    ("image", "product", "version"),
    [
        ("php:8.2-fpm-alpine", "php", "8.2"),
        ("node:20.11.1", "node", "20.11.1"),
        ("library/python:3.12", "python", "3.12"),
        ("php", "php", None),
        ("node:lts-alpine", "node", None),
    ],
)
def test_runtime_images_also_emit_a_runtime_usage(
    image: str, product: str, version: str | None
) -> None:
    result = _parse({"Dockerfile": f"FROM {image}\n"})
    [runtime] = _runtimes(result)
    assert (runtime.ecosystem, runtime.product, runtime.name, runtime.role) == (
        "runtime",
        product,
        product,
        "concrete",
    )
    assert runtime.version == version
    assert runtime.unresolved == (version is None)
    assert runtime.source_kind == "Dockerfile"


def test_non_runtime_images_emit_no_runtime_usage() -> None:
    assert _runtimes(_parse({"Dockerfile": "FROM nginx:1.25\nFROM example-org/php:8\n"})) == []


def test_same_image_twice_is_one_usage() -> None:
    result = _parse({"Dockerfile": "FROM alpine:3.19 AS a\nFROM alpine:3.19 AS b\n"})
    assert len(_images(result)) == 1


def test_dockerfile_name_variants_are_recognised() -> None:
    parser = DockerParser()
    for name in ("Dockerfile", "Dockerfile.prod", "app.Dockerfile", "docker-compose.yml"):
        assert any(fnmatchcase(name, pattern) for pattern in parser.filenames), name


COMPOSE = """
services:
  web:
    image: nginx:1.25
  app:
    build: .
  built:
    build: ./b
    image: example-org/built:latest
  db:
    image: ${DB_IMAGE:-postgres:16}
  cache:
    image: ${REGISTRY}/redis:${TAG}
  tools:
    image: registry.example.com/team/tools@sha256:abc
"""


def test_compose_images_skip_build_only_and_resolve_defaults() -> None:
    result = _parse({"docker-compose.yml": COMPOSE})
    images = {(i.repository or i.raw): i for i in _images(result)}
    assert set(images) == {"nginx", "postgres", "${REGISTRY}/redis:${TAG}", "team/tools"}
    assert images["postgres"].tag == "16"
    assert images["${REGISTRY}/redis:${TAG}"].unresolved is True
    assert images["team/tools"].digest == "sha256:abc"
    assert images["nginx"].source_kind == "docker-compose.yml"
    assert result.manifests[0].kind == "compose"


def test_compose_php_image_emits_runtime() -> None:
    result = _parse({"compose.yaml": "services:\n  a:\n    image: php:8.3-cli\n"})
    assert [r.version for r in _runtimes(result)] == ["8.3"]


def test_invalid_yaml_is_a_warning() -> None:
    result = _parse({"docker-compose.yml": "services: [unclosed\n"})
    assert [w.code for w in result.warnings] == ["invalid-yaml"]


def test_compose_without_services_is_not_an_error() -> None:
    assert _parse({"docker-compose.yml": "version: '3'\n"}).usages == []


def test_files_of_other_ecosystems_in_the_shared_map_are_ignored() -> None:
    result = _parse({"composer.lock": "{}", "package.json": "{}", "Dockerfile": "FROM alpine\n"})
    assert [m.path for m in result.manifests] == ["Dockerfile"]


def test_compose_merge_key_bomb_is_refused_quickly() -> None:
    lines = ["x-a0: &a0 {k: v}"]
    for i in range(1, 10):
        refs = ", ".join(f"*a{i - 1}" for _ in range(10))
        lines.append(f"x-a{i}: &a{i} {{<<: [{refs}], k{i}: v}}")
    lines.append("services:\n  web:\n    image: nginx\n")
    start = perf_counter()
    result = _parse({"docker-compose.yml": "\n".join(lines)})
    assert perf_counter() - start < 1.0
    assert [w.code for w in result.warnings] == ["yaml-too-complex"]
    assert result.usages == []


def test_compose_anchors_and_merges_still_parse() -> None:
    result = _parse(
        {
            "compose.yaml": (
                "x-common: &common\n  image: redis:7\n  restart: always\n"
                "services:\n  cache:\n    <<: *common\n  web:\n    <<: [*common]\n"
                "    image: nginx:1.27\n"
            )
        }
    )
    assert result.warnings == []
    assert sorted(u.repository or "" for u in _images(result)) == ["nginx", "redis"]


@pytest.mark.parametrize(
    "hostile",
    ["${" * 100_000, "${a}" * 20_000 + "${" * 50_000, "$" * 200_000, "${" * 50_000 + "}"],
)
def test_expand_is_linear_on_unterminated_braces(hostile: str) -> None:
    started = perf_counter()
    expand(hostile, {"a": "b"})
    assert perf_counter() - started < 1.0


def test_expand_splits_at_the_last_brace_without_changing_results() -> None:
    env = {"A": "1"}
    assert expand("x${A}y$A${B", env) == ("x1y1${B", False)
    assert expand("$A ${${A}", env) == ("1 ${${A}", True)
    assert expand("${A:-${B}} ${", env) == ("1} ${", False)


def test_arg_reference_amplification_is_bounded_and_unresolved() -> None:
    text = f"ARG A={'x' * 10_000}\nFROM {'$A' * 2_000}\n"
    started = perf_counter()
    [image] = _images(_parse({"Dockerfile": text}))
    assert perf_counter() - started < 0.5
    assert image.unresolved
    assert image.raw is not None
    assert len(image.raw) <= MAX_EXPANDED


def test_over_long_reference_is_unresolved_with_a_truncated_raw() -> None:
    [image] = _images(_parse({"Dockerfile": f"FROM {'a' * (MAX_EXPANDED * 4)}\n"}))
    assert image.unresolved
    assert image.raw == "a" * MAX_EXPANDED


def test_expansion_up_to_the_cap_still_resolves() -> None:
    half = MAX_EXPANDED // 2
    assert expand("$A$A", {"A": "x" * half}) == ("x" * MAX_EXPANDED, False)
    assert expand("$A$A", {"A": "x" * (half + 1)}) == ("$A$A", True)
    [image] = _images(_parse({"Dockerfile": f"ARG A={'a' * (MAX_EXPANDED - 3)}\nFROM $A:1\n"}))
    assert (image.unresolved, image.repository, image.tag) == (False, "a" * (MAX_EXPANDED - 3), "1")
