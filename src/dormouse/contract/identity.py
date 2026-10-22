"""Repo identity. Agent and server must agree on this, so it lives in the contract."""

import re
from urllib.parse import urlsplit

_SCP_LIKE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>(?!//).+)$")


def normalise_remote(url: str) -> str:
    """Reduce an SSH/``ssh://``/HTTPS remote URL to ``host/namespace/repo`` (lowercase).

    Credentials, ports, a trailing ``.git`` and trailing slashes are dropped, so every way of
    spelling one remote yields one identity.
    """
    text = url.strip()
    if "://" in text:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        path = parts.path
    else:
        match = _SCP_LIKE.match(text)
        if match is None:
            raise ValueError(f"unrecognised remote URL: {url!r}")
        host = match["host"].lower()
        path = match["path"]
    path = path.strip("/").removesuffix(".git").strip("/").lower()
    return f"{host}/{path}"


def local_identity(hostname: str, host_path: str) -> str:
    """Identity for a repo without a remote. Changes when the folder moves (accepted)."""
    return f"local:{hostname}:{host_path}"
