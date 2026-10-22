"""The Tree seam: a read-only view of the files of one repo at one commit."""

from typing import Protocol


class Tree(Protocol):
    def paths(self) -> list[str]:
        """Every file path in the tree, '/'-separated, relative to the repo root."""
        ...

    def read(self, path: str) -> bytes:
        """The bytes of one file. Raises if the path is absent or unreadable."""
        ...


class ResourceLimitError(Exception):
    """A repo exceeded a hard resource limit; its scan must fail rather than be truncated."""


class TreeTooLargeError(ResourceLimitError):
    """The tree lists more paths (or path bytes) than the configured limit."""


class ReadBudgetExceededError(ResourceLimitError):
    """The files read from one repo exceeded the total byte budget."""
