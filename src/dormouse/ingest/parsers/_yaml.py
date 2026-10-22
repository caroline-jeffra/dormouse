"""Work-bounded YAML loading for files from untrusted repositories.

PyYAML's merge keys (``<<: [*a, *a, ...]``) copy the merged pairs into every mapping that
uses them, so a few hundred bytes of nested merges expand exponentially. ``BoundedLoader``
charges every mapping pair produced by merging and every alias resolved against a fixed
budget, and raises ``YamlTooComplexError`` *before* building an over-budget mapping.
"""

from typing import Any

import yaml
from yaml.nodes import MappingNode, Node, SequenceNode

from dormouse.contract.snapshot import SnapshotWarning

MAX_YAML_WORK = 100_000
"""Mapping pairs plus alias resolutions one document may cost; far above any real CI file."""

_MERGE_TAG = "tag:yaml.org,2002:merge"


class YamlTooComplexError(yaml.YAMLError):
    """The document needs more work than ``MAX_YAML_WORK`` to load (e.g. a merge-key bomb)."""


class BoundedLoader(yaml.SafeLoader):
    """``SafeLoader`` that refuses documents whose aliases/merges expand past a work budget."""

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._work = 0
        # Node id -> node; holding the node keeps its id from being reused.
        self._flattened: dict[int, Node] = {}

    def _charge(self, amount: int) -> None:
        self._work += amount
        if self._work > MAX_YAML_WORK:
            raise YamlTooComplexError(f"YAML document exceeds the work budget ({MAX_YAML_WORK})")

    def compose_node(self, parent: Node | None, index: Any) -> Node | None:
        if self.check_event(yaml.AliasEvent):
            self._charge(1)
        return super().compose_node(parent, index)

    def flatten_mapping(self, node: MappingNode) -> None:
        if id(node) in self._flattened:
            return
        merged = 0
        for key_node, value_node in node.value:
            if key_node.tag != _MERGE_TAG:
                continue
            if isinstance(value_node, MappingNode):
                sources = [value_node]
            elif isinstance(value_node, SequenceNode):
                sources = [n for n in value_node.value if isinstance(n, MappingNode)]
            else:
                sources = []
            for source in sources:
                self.flatten_mapping(source)
                merged += len(source.value)
        # Charge before PyYAML copies the merged pairs, so the copy itself stays bounded.
        self._charge(len(node.value) + merged)
        super().flatten_mapping(node)
        self._flattened[id(node)] = node


def load_yaml(data: bytes, loader: type[BoundedLoader] = BoundedLoader) -> Any:
    """Parse one YAML document with a bounded loader.

    Raises:
        YamlTooComplexError: The document's aliases/merges exceed ``MAX_YAML_WORK``.
        yaml.YAMLError: The document is not valid YAML.
    """
    return yaml.load(data, Loader=loader)  # noqa: S506  (SafeLoader subclass)


def too_complex_warning(path: str) -> SnapshotWarning:
    """The warning a parser records when ``load_yaml`` raises ``YamlTooComplexError``."""
    return SnapshotWarning(
        code="yaml-too-complex",
        path=path,
        message=f"YAML aliases/merges exceed the work budget ({MAX_YAML_WORK}); file skipped",
    )
