"""Pure manifest parsers and their registry."""

from dormouse.ingest.parsers.base import Parser

PARSERS: list[Parser] = []
"""Every parser ``ingest`` runs by default; each parser step adds its instance here."""
