"""Pure manifest parsers and their registry."""

from dormouse.ingest.parsers.base import Parser
from dormouse.ingest.parsers.composer import ComposerParser

PARSERS: list[Parser] = [ComposerParser()]
"""Every parser ``ingest`` runs by default; each parser step adds its instance here."""
