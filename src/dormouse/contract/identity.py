"""Repo identity. Agent and server must agree on this, so it lives in the contract."""

import re
from urllib.parse import unquote, urlsplit, urlunsplit

_SCP_LIKE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>(?!//).+)$")
_SCP_WITH_PASSWORD = re.compile(r"^[^@/:]+:[^/]*@(?P<rest>[^@/:]+:.*)$")
_SECRET_PARAM = re.compile(r"token|passw|secret|api[_-]?key|auth", re.IGNORECASE)
_SSH_SCHEMES = frozenset({"ssh", "git+ssh", "ssh+git"})
_USERINFO_FALLBACK = re.compile(r"(?<=//)[^/?#]*@")
# Only try at the start of a run of scheme characters (any leading digits/``+.-`` are kept
# verbatim in group 1), so a long run without ``://`` is scanned once, not once per letter.
_EMBEDDED_URL = re.compile(r"(?<![A-Za-z0-9+.-])([0-9+.-]*)([A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+)")


def _redact_query(query: str) -> str:
    kept = [
        pair
        for pair in query.split("&")
        if pair and not _SECRET_PARAM.search(unquote(pair.partition("=")[0]))
    ]
    return "&".join(kept)


def redact_url(url: str) -> str:
    """Strip credentials from a URL so it can be stored and shown.

    Scheme URLs (``https://``, ``ssh://``, ``git+https://`` …) lose their userinfo (an SSH
    username without a password is kept, it is not a secret) and any query parameter named
    like a token or password. SCP-style ``git@host:path`` is left alone unless it carries a
    ``user:password@`` prefix. Never raises: unparseable input comes back with the obvious
    ``//userinfo@`` removed.
    """
    if "://" not in url:
        match = _SCP_WITH_PASSWORD.match(url)
        return match["rest"] if match else url
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" in netloc:
            userinfo, _, hostport = netloc.rpartition("@")
            user, has_password, _ = userinfo.partition(":")
            keep_user = parts.scheme.lower() in _SSH_SCHEMES and not has_password and user
            netloc = f"{user}@{hostport}" if keep_user else hostport
        query = _redact_query(parts.query) if parts.query else parts.query
        return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    except ValueError:
        return _USERINFO_FALLBACK.sub("", url)


def redact_embedded_urls(text: str) -> str:
    """Apply :func:`redact_url` to every scheme URL inside free text (a requirement line …)."""
    if "://" not in text:
        return text
    return _EMBEDDED_URL.sub(lambda m: m.group(1) + redact_url(m.group(2)), text)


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
