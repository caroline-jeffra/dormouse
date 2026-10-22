"""The ecosystem-neutral version type every ecosystem module subclasses."""

from dataclasses import dataclass
from typing import Any, ClassVar


@dataclass(frozen=True, eq=False)
class Version:
    """A parsed version, totally ordered against versions of the same ecosystem only.

    Comparing versions of different ecosystems raises ``TypeError``; they are never equal.
    """

    ecosystem: ClassVar[str]
    # Whether a 0.x minor bump is breaking (semver caret semantics).
    zero_minor_is_major: ClassVar[bool]

    text: str
    major: int
    minor: int
    patch: int
    is_prerelease: bool

    def _key(self) -> Any:
        """A value whose natural ordering is this ecosystem's version ordering."""
        raise NotImplementedError

    def _release(self) -> "Version":
        """The stable version with the same release numbers."""
        raise NotImplementedError

    def _successor(self) -> "Version":
        """A version just above ``self``: the minimum candidate for an exclusive lower bound."""
        raise NotImplementedError

    def _keys(self, other: object) -> tuple[Any, Any] | None:
        if isinstance(other, Version) and type(other) is type(self):
            return self._key(), other._key()
        return None

    def __eq__(self, other: object) -> bool:
        keys = self._keys(other)
        return keys is not None and bool(keys[0] == keys[1])

    def __hash__(self) -> int:
        return hash((type(self), self._key()))

    def __lt__(self, other: object) -> bool:
        keys = self._keys(other)
        return NotImplemented if keys is None else bool(keys[0] < keys[1])

    def __le__(self, other: object) -> bool:
        keys = self._keys(other)
        return NotImplemented if keys is None else bool(keys[0] <= keys[1])

    def __gt__(self, other: object) -> bool:
        keys = self._keys(other)
        return NotImplemented if keys is None else bool(keys[0] > keys[1])

    def __ge__(self, other: object) -> bool:
        keys = self._keys(other)
        return NotImplemented if keys is None else bool(keys[0] >= keys[1])
