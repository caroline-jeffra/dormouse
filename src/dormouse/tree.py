"""The Tree seam: a read-only view of the files of one repo at one commit."""

from typing import Protocol


class Tree(Protocol):
    def paths(self) -> list[str]:
        """Every file path in the tree, '/'-separated, relative to the repo root."""
        ...

    def read(self, path: str) -> bytes:
        """The bytes of one file.

        Raises ``FileTooLargeError`` for a file over the per-file cap (skipped with a warning);
        any other exception means a listed file could not be read, which fails the scan.
        """
        ...


class ResourceLimitError(Exception):
    """A repo exceeded a hard resource limit; its scan must fail rather than be truncated."""


class TreeTooLargeError(ResourceLimitError):
    """The tree lists more paths (or path bytes) than the configured limit."""


class ReadBudgetExceededError(ResourceLimitError):
    """The files read from one repo exceeded the total byte budget."""


class FileTooLargeError(Exception):
    """One file exceeds the per-file read cap; it is skipped with a warning, not fatal."""


class IncompleteScanError(Exception):
    """A file listed in the tree could not be read, so a snapshot would be incomplete."""
