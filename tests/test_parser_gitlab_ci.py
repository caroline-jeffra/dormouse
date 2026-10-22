from time import perf_counter

from dormouse.contract.snapshot import Usage
from dormouse.ingest.parsers.base import ParseResult
from dormouse.ingest.parsers.gitlab_ci import GitlabCiParser
from tests.helpers import assert_parser_contract


def _parse(text: str) -> ParseResult:
    result = GitlabCiParser().parse({".gitlab-ci.yml": text.encode()})
    assert_parser_contract(result)
    return result


def _repos(result: ParseResult) -> dict[str, Usage]:
    return {(u.repository or u.raw or ""): u for u in result.usages if u.kind == "image"}


def test_string_and_mapping_image_forms() -> None:
    result = _parse(
        """
image: node:20
build:
  image:
    name: registry.example.com/team/builder:2
    entrypoint: [""]
  script: [make]
test:
  image: python:3.12-slim
  script: [pytest]
"""
    )
    usages = _repos(result)
    assert set(usages) == {"node", "team/builder", "python"}
    assert usages["team/builder"].registry == "registry.example.com"
    assert usages["node"].source_kind == ".gitlab-ci.yml"
    assert result.manifests[0].kind == "gitlab-ci"


def test_default_block_images() -> None:
    result = _parse("default:\n  image: alpine:3.19\n  services:\n    - redis:7\n")
    assert set(_repos(result)) == {"alpine", "redis"}


def test_services_string_and_mapping_forms() -> None:
    result = _parse(
        """
job:
  image: alpine:3.19
  services:
    - postgres:16
    - name: example-org/mailer:1.0
      alias: mail
    - {name: redis:7}
  script: [true]
"""
    )
    assert set(_repos(result)) == {"alpine", "postgres", "example-org/mailer", "redis"}


def test_reference_tags_are_tolerated() -> None:
    result = _parse(
        """
.setup:
  before_script: [echo hi]
job:
  image: alpine:3.19
  before_script:
    - !reference [.setup, before_script]
  script:
    - !reference [.setup, script]
"""
    )
    assert set(_repos(result)) == {"alpine"}
    assert result.warnings == []


def test_variables_are_unresolved() -> None:
    result = _parse("job:\n  image: ${CI_REGISTRY_IMAGE}/tool:$VERSION\n  script: [true]\n")
    [usage] = result.usages
    assert (usage.unresolved, usage.raw) == (True, "${CI_REGISTRY_IMAGE}/tool:$VERSION")


def test_same_image_in_many_jobs_is_deduplicated() -> None:
    result = _parse(
        "a:\n  image: alpine:3.19\nb:\n  image: alpine:3.19\nc:\n  image: alpine:3.18\n"
    )
    assert sorted(u.tag or "" for u in result.usages) == ["3.18", "3.19"]


def test_runtime_images_emit_runtime_usages() -> None:
    result = _parse("job:\n  image: php:8.3-cli\n")
    assert [(u.product, u.version) for u in result.usages if u.kind == "runtime"] == [
        ("php", "8.3")
    ]


def test_include_is_ignored_with_an_info_warning() -> None:
    result = _parse(
        "include:\n  - project: example-org/shared\n    file: ci.yml\njob:\n  image: alpine\n"
    )
    assert [w.code for w in result.warnings] == ["include-ignored"]
    assert set(_repos(result)) == {"alpine"}


def test_reserved_keys_and_non_job_values_do_not_crash() -> None:
    result = _parse("stages: [build]\nvariables:\n  A: b\nworkflow:\n  rules: []\nscalar: 1\n")
    assert result.usages == []


def test_invalid_yaml_warns() -> None:
    assert [w.code for w in _parse("job: [unclosed\n").warnings] == ["invalid-yaml"]


def _merge_bomb(levels: int, width: int = 10) -> str:
    lines = [".a0: &a0 {k: v}"]
    for i in range(1, levels + 1):
        refs = ", ".join(f"*a{i - 1}" for _ in range(width))
        lines.append(f".a{i}: &a{i} {{<<: [{refs}], k{i}: v}}")
    return "\n".join(lines) + "\njob:\n  image: alpine\n"


def test_merge_key_bomb_is_refused_quickly() -> None:
    start = perf_counter()
    result = _parse(_merge_bomb(9))
    assert perf_counter() - start < 1.0
    assert [w.code for w in result.warnings] == ["yaml-too-complex"]
    assert result.usages == []


def test_anchors_merges_and_references_still_parse() -> None:
    result = _parse(
        """
.base: &base
  image: node:20
  tags: [docker]
.svc: &svc
  services: [postgres:16]
build:
  <<: [*base, *svc]
  script: [make]
test:
  <<: *base
  image: python:3.12
  script: !reference [build, script]
"""
    )
    assert result.warnings == []
    assert set(_repos(result)) == {"node", "postgres", "python"}
