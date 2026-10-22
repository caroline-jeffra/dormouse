"""GitLab CI parser: images and services in ``.gitlab-ci.yml``. Pure; no ``include:``."""

from collections.abc import Mapping
from typing import Any

import yaml

from dormouse.contract.snapshot import Manifest, SnapshotWarning
from dormouse.ingest.parsers._yaml import (
    BoundedLoader,
    YamlTooComplexError,
    load_yaml,
    too_complex_warning,
)
from dormouse.ingest.parsers.base import ParseResult, matches_any
from dormouse.ingest.parsers.docker import expand, image_usages

_NON_JOB_KEYS = {"include", "stages", "variables", "workflow", "default", "cache", "spec"}


class _CiLoader(BoundedLoader):
    """Bounded SafeLoader that accepts GitLab's custom tags such as ``!reference``."""


def _reference(loader: yaml.SafeLoader, node: yaml.Node) -> list[Any] | None:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return None


_CiLoader.add_constructor("!reference", _reference)


def _names(value: object) -> list[str]:
    """``image:``/``services:`` values (string, ``{name}``, or a list of either) to references."""
    items = value if isinstance(value, list) else [value]
    out: list[str] = []
    for item in items:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            out.append(item["name"])
    return out


class GitlabCiParser:
    filenames = (".gitlab-ci.yml", ".gitlab-ci.yaml")

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        result = ParseResult()
        for path in sorted(p for p in files if matches_any(p, self.filenames)):
            self._file(path, files[path], result)
        return result

    def _file(self, path: str, data: bytes, result: ParseResult) -> None:
        try:
            doc = load_yaml(data, _CiLoader)
        except YamlTooComplexError:
            result.warnings.append(too_complex_warning(path))
            return
        except yaml.YAMLError:
            result.warnings.append(
                SnapshotWarning(code="invalid-yaml", path=path, message="not valid YAML")
            )
            return
        result.manifests.append(Manifest(path=path, kind="gitlab-ci", blob_sha=""))
        if not isinstance(doc, dict):
            return
        if "include" in doc:
            result.warnings.append(
                SnapshotWarning(
                    code="include-ignored",
                    path=path,
                    message="included files are not followed",
                )
            )
        blocks: list[Mapping[str, Any]] = []
        if isinstance(doc.get("default"), dict):
            blocks.append(doc["default"])
        if "image" in doc or "services" in doc:
            blocks.append(doc)
        blocks.extend(v for k, v in doc.items() if k not in _NON_JOB_KEYS and isinstance(v, dict))
        seen = {u.key for u in result.usages}
        for block in blocks:
            for key in ("image", "services"):
                for ref in _names(block.get(key)):
                    resolved, unresolved = expand(ref, {})
                    for usage in image_usages(ref, resolved, unresolved, ".gitlab-ci.yml", path):
                        if usage.key not in seen:
                            seen.add(usage.key)
                            result.usages.append(usage)
