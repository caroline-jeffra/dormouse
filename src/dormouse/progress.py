"""Progress of a long run, a stage at a time, for a person watching a terminal."""

from typing import Protocol, TextIO


class Progress(Protocol):
    def stage(self, label: str, total: int = 0) -> None:
        """Start a stage of ``total`` items (0 when it is not counted in items)."""

    def advance(self) -> None:
        """One item of the current stage has finished."""

    def done(self) -> None:
        """The current stage has finished."""

    def close(self) -> None:
        """End a stage that did not finish, so later output starts on a new line."""


class NoProgress:
    """Reports nothing: the default for services, the scheduler and tests."""

    def stage(self, label: str, total: int = 0) -> None:
        pass

    def advance(self) -> None:
        pass

    def done(self) -> None:
        pass

    def close(self) -> None:
        pass


class DotProgress:
    """One line per stage: its label, a dot as each item finishes (at most ``width``), then
    ``done``. A stage not counted in items shows three dots when it finishes."""

    def __init__(self, stream: TextIO, *, width: int = 30) -> None:
        self._stream = stream
        self._width = width
        self._open = False
        self._total = 0
        self._finished = 0
        self._dots = 0

    def stage(self, label: str, total: int = 0) -> None:
        self.close()
        self._open, self._total, self._finished, self._dots = True, total, 0, 0
        self._write(label)

    def advance(self) -> None:
        if not self._open or self._total <= 0:
            return
        self._finished = min(self._finished + 1, self._total)
        wanted = self._finished * min(self._total, self._width) // self._total
        if wanted > self._dots:
            self._write(("" if self._dots else " ") + "." * (wanted - self._dots))
            self._dots = wanted

    def done(self) -> None:
        if not self._open:
            return
        self._write((" ..." if self._dots == 0 else "") + " done\n")
        self._open = False

    def close(self) -> None:
        """End a stage left unfinished (an error interrupted it) so later output starts clean."""
        if self._open:
            self._write("\n")
            self._open = False

    def _write(self, text: str) -> None:
        self._stream.write(text)
        self._stream.flush()
