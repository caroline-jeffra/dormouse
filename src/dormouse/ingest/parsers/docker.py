"""Docker parser: Dockerfiles and Compose files. Pure; a deliberately small Dockerfile reader.

Only global ``ARG`` defaults (those before the first ``FROM``) are substituted; any other
variable, even one with an inline fallback outside the tag, leaves the reference
``unresolved`` with the original text in ``raw``.
"""

import re
from collections.abc import Mapping
from typing import Any

import yaml

from dormouse.contract.snapshot import (
    ECOSYSTEM_DOCKER,
    ECOSYSTEM_RUNTIME,
    Kind,
    Manifest,
    Role,
    SnapshotWarning,
    Usage,
)
from dormouse.ingest.parsers._yaml import YamlTooComplexError, load_yaml, too_complex_warning
from dormouse.ingest.parsers.base import ParseResult, basename, matches_any

RUNTIME_IMAGES = {"php", "node", "python"}
# Longest image reference ``expand`` will produce (real ones are far shorter). Without it
# ``ARG A=<long>`` plus ``FROM $A$A...`` grows quadratically in the input and can exhaust memory.
MAX_EXPANDED = 4096
_VAR = re.compile(r"\$(?:\{(?P<braced>[^}]*)\}|(?P<bare>[A-Za-z_][A-Za-z0-9_]*))")
_BARE = re.compile(r"\$(?P<bare>[A-Za-z_][A-Za-z0-9_]*)")
_BRACED = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<op>:?[-+])(?P<arg>.*))?$")
_HEREDOC = re.compile(r"<<-?\s*[\"']?(?P<word>[A-Za-z_][A-Za-z0-9_]*)[\"']?")
_TAG_VERSION = re.compile(r"^\d+(\.\d+){0,2}")


class _OverflowError(Exception):
    """The expansion would exceed ``MAX_EXPANDED``."""


def expand(text: str, env: Mapping[str, str]) -> tuple[str, bool]:
    """Substitute ``$VAR``/``${VAR}``/``${VAR:-d}``/``${VAR:+a}``; report if any stayed unknown.

    A variable missing from ``env`` makes the result unresolved even when the reference gives a
    fallback (``${VAR:-d}``): the fallback is a guess at a value only the build environment knows.
    The one exception is a fallback wholly inside the tag (``node:${V:-20}``), which cannot
    change the registry or repository and so is applied.

    A text, or an expansion of it, longer than ``MAX_EXPANDED`` is returned unexpanded and
    reported unresolved; the oversized string is never built.
    """
    if len(text) > MAX_EXPANDED:
        return text, True
    unresolved = False
    grown = 0
    # Whether the output so far ends inside the tag (a ``:`` after its last ``/``), and where
    # the previous match ended; tracked on the expanded output, so it stays linear.
    in_tag = False
    last = 0

    def track(chunk: str) -> None:
        nonlocal in_tag
        if "/" in chunk:
            in_tag = ":" in chunk.rsplit("/", 1)[1]
        elif ":" in chunk:
            in_tag = True

    def replace(match: re.Match[str]) -> str:
        nonlocal grown, last
        track(match.string[last : match.start()])
        value = substitute(match)
        track(value)
        last = match.end()
        # Output so far is at most ``len(text) + grown``; abort before it can pass the cap.
        grown += len(value) - len(match[0])
        if len(text) + grown > MAX_EXPANDED:
            raise _OverflowError
        return value

    def substitute(match: re.Match[str]) -> str:
        nonlocal unresolved
        braced = match.groupdict().get("braced")
        parts = _BRACED.match(braced) if braced is not None else None
        name = match["bare"] if braced is None else (parts["name"] if parts else None)
        op = parts["op"] if parts else None
        arg = (parts["arg"] or "") if parts else ""
        value = env.get(name) if name else None
        # An unknown variable is unresolved even with a fallback, unless it sits wholly in the
        # tag: elsewhere the real value may name a private registry or repository, so the
        # fallback must not pass for the image actually used.
        if value is None:
            if not (op and in_tag and "/" not in arg):
                unresolved = True
                return match[0]
            value = ""  # unset: every fallback form below then applies as for an empty value
        if op in ("-", ":-") and not value:
            return arg
        if op in ("+", ":+"):
            return arg if value else ""
        return value

    # A ``${`` with no ``}`` after it can never match, but the regex would scan to the end of
    # the text to find that out, once per ``${`` (quadratic). Past the last ``}`` only bare
    # ``$NAME`` can match, so split there and give the tail the pattern that cannot rescan.
    cut = text.rfind("}") + 1
    try:
        head = _VAR.sub(replace, text[:cut])
        last = 0  # bare references in the tail carry no fallback, so ``in_tag`` is unused there
        expanded = head + _BARE.sub(replace, text[cut:])
    except _OverflowError:
        return text, True
    return expanded, unresolved


def split_image(ref: str) -> tuple[str | None, str, str | None, str | None]:
    """``[registry/]repository[:tag][@digest]`` to its parts."""
    digest = None
    if "@" in ref:
        ref, digest = ref.split("@", 1)
    tag = None
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        ref, tag = ref.rsplit(":", 1)
    registry = None
    head, sep, rest = ref.partition("/")
    if sep and ("." in head or ":" in head or head == "localhost"):
        registry, ref = head, rest
    return registry, ref, tag, digest


def _logical_lines(text: str) -> list[str]:
    """Dockerfile instructions with continuations joined and comments, heredoc bodies removed."""
    escape = "\\"
    lines = text.replace("\r\n", "\n").split("\n")
    for line in lines:
        directive = re.match(r"^\s*#\s*escape\s*=\s*(\S)\s*$", line, re.IGNORECASE)
        if directive:
            escape = directive[1]
        if line.strip() and not line.strip().startswith("#"):
            break
    out: list[str] = []
    buffer = ""
    heredocs: list[str] = []
    for line in lines:
        if heredocs:
            if line.strip() == heredocs[0]:
                heredocs.pop(0)
            continue
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if not stripped and not buffer:
            continue
        if stripped.endswith(escape):
            buffer += stripped[: -len(escape)] + " "
            continue
        full = (buffer + stripped).strip()
        buffer = ""
        if full:
            out.append(full)
            heredocs = [m["word"] for m in _HEREDOC.finditer(full)]
    if buffer.strip():
        out.append(buffer.strip())
    return out


def image_usages(
    raw: str, resolved: str, unresolved: bool, source_kind: str, path: str
) -> list[Usage]:
    if unresolved:
        raw = raw[:MAX_EXPANDED]
        return [
            Usage(
                ecosystem=ECOSYSTEM_DOCKER,
                name=raw,
                kind=Kind.IMAGE,
                role=Role.IMAGE,
                source_kind=source_kind,
                manifest_path=path,
                unresolved=True,
                raw=raw,
            )
        ]
    registry, repository, tag, digest = split_image(resolved)
    name = f"{registry}/{repository}" if registry else repository
    usages = [
        Usage(
            ecosystem=ECOSYSTEM_DOCKER,
            name=name,
            kind=Kind.IMAGE,
            role=Role.IMAGE,
            source_kind=source_kind,
            version=tag,
            manifest_path=path,
            registry=registry,
            repository=repository,
            tag=tag,
            digest=digest,
        )
    ]
    product = repository.removeprefix("library/")
    if registry is None and product in RUNTIME_IMAGES:
        match = _TAG_VERSION.match(tag or "")
        version = match[0] if match else None
        usages.append(
            Usage(
                ecosystem=ECOSYSTEM_RUNTIME,
                name=product,
                kind=Kind.RUNTIME,
                role=Role.CONCRETE,
                product=product,
                source_kind=source_kind,
                version=version,
                version_raw=tag,
                unresolved=version is None,
                raw=None if version else (tag or product),
                manifest_path=path,
            )
        )
    return usages


class DockerParser:
    filenames = (
        "Dockerfile",
        "Dockerfile.*",
        "*.Dockerfile",
        "*.dockerfile",
        "docker-compose*.yml",
        "docker-compose*.yaml",
        "compose*.yml",
        "compose*.yaml",
    )

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        result = ParseResult()
        for path in sorted(p for p in files if matches_any(p, self.filenames)):
            name = basename(path)
            if name.endswith((".yml", ".yaml")):
                self._compose(path, files[path], result)
            else:
                self._dockerfile(path, files[path], result)
        return result

    def _add(self, usages: list[Usage], result: ParseResult) -> None:
        seen = {u.key for u in result.usages}
        for usage in usages:
            if usage.key not in seen:
                seen.add(usage.key)
                result.usages.append(usage)

    def _dockerfile(self, path: str, data: bytes, result: ParseResult) -> None:
        result.manifests.append(Manifest(path=path, kind="dockerfile", blob_sha=""))
        env: dict[str, str] = {}
        stages: set[str] = set()
        seen_from = False
        source_kind = basename(path)
        for line in _logical_lines(data.decode("utf-8", errors="replace")):
            keyword, _, rest = line.partition(" ")
            keyword = keyword.upper()
            rest = rest.strip()
            if keyword == "ARG" and not seen_from:
                name, eq, default = rest.partition("=")
                name = name.strip()
                if eq:
                    env[name] = default.strip().strip("\"'")
                else:
                    env.pop(name, None)
            elif keyword == "FROM":
                seen_from = True
                tokens = [t for t in rest.split() if not t.startswith("--")]
                if not tokens:
                    continue
                ref = tokens[0]
                if len(tokens) >= 3 and tokens[1].upper() == "AS":
                    stages.add(tokens[2].lower())
                if ref.lower() in stages or ref.lower() == "scratch":
                    continue
                resolved, unresolved = expand(ref, env)
                self._add(image_usages(ref, resolved, unresolved, source_kind, path), result)

    def _compose(self, path: str, data: bytes, result: ParseResult) -> None:
        try:
            doc = load_yaml(data)
        except YamlTooComplexError:
            result.warnings.append(too_complex_warning(path))
            return
        except yaml.YAMLError:
            result.warnings.append(
                SnapshotWarning(code="invalid-yaml", path=path, message="not valid YAML")
            )
            return
        result.manifests.append(Manifest(path=path, kind="compose", blob_sha=""))
        services: Any = doc.get("services") if isinstance(doc, dict) else None
        if not isinstance(services, dict):
            return
        for service in services.values():
            if not isinstance(service, dict) or "build" in service:
                continue
            ref = service.get("image")
            if not isinstance(ref, str):
                continue
            resolved, unresolved = expand(ref, {})
            self._add(image_usages(ref, resolved, unresolved, basename(path), path), result)
