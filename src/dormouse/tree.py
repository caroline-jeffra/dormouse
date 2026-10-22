"""The Tree seam: a read-only view of the files of one repo at one commit."""

from typing import Protocol


class Tree(Protocol):
    def paths(self) -> list[str]:
        """Every file path in the tree, '/'-separated, relative to the repo root."""
        ...

    def read(self, path: str) -> bytes:
        """The bytes of one file. Raises if the path is absent or unreadable."""
        ...
