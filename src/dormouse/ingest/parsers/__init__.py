"""Pure manifest parsers and their registry."""

from dormouse.ingest.parsers.base import Parser
from dormouse.ingest.parsers.composer import ComposerParser
from dormouse.ingest.parsers.docker import DockerParser
from dormouse.ingest.parsers.gitlab_ci import GitlabCiParser
from dormouse.ingest.parsers.npm import NpmParser
from dormouse.ingest.parsers.pypi import PypiParser

PARSERS: list[Parser] = [
    ComposerParser(),
    NpmParser(),
    PypiParser(),
    DockerParser(),
    GitlabCiParser(),
]
"""Every parser ``ingest`` runs by default; each parser step adds its instance here."""
