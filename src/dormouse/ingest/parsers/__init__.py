"""Pure manifest parsers and their registry."""

from dormouse.ingest.parsers.base import Parser
from dormouse.ingest.parsers.composer import ComposerParser
from dormouse.ingest.parsers.npm import NpmParser

PARSERS: list[Parser] = [ComposerParser(), NpmParser()]
"""Every parser ``ingest`` runs by default; each parser step adds its instance here."""
