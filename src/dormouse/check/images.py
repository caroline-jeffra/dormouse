"""Image tags: splitting a tag into version and variant, and listing a repository's tags."""

import re
import threading
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, ConfigDict

from dormouse.check.models import ImageState, TargetStatus
from dormouse.http import HttpClient, HttpError, HttpResponse

DOCKER_HUB = "docker.io"

_TAG = re.compile(r"v?(?P<version>\d+(?:\.\d+)*)(?P<variant>(?:[-_].*)?)", re.ASCII)


@dataclass(frozen=True, order=True)
class TagVersion:
    """A tag such as ``8.2-fpm-alpine`` read as version ``(8, 2)`` plus variant ``-fpm-alpine``."""

    variant: str
    numbers: tuple[int, ...]
    tag: str

    @property
    def version(self) -> str:
        return ".".join(map(str, self.numbers))


def split_tag(tag: str) -> TagVersion | None:
    """Split a tag into numeric version and variant; None when it carries no version.

    ``latest``, ``alpine`` and other bare words are not versions. A bump is only ever
    looked for among tags with the same variant.
    """
    match = _TAG.fullmatch(tag)
    if match is None:
        return None
    numbers = tuple(int(part) for part in match["version"].split("."))
    return TagVersion(variant=match["variant"], numbers=numbers, tag=tag)


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


def normalise_image(registry: str | None, repository: str) -> tuple[str, str]:
    """The (registry, repository) key: Docker Hub explicit, official images under ``library/``."""
    host = (registry or DOCKER_HUB).lower()
    if host in {"index.docker.io", "registry-1.docker.io", "registry.hub.docker.com"}:
        host = DOCKER_HUB
    repo = repository.lower()
    if host == DOCKER_HUB and "/" not in repo:
        repo = f"library/{repo}"
    return host, repo


# Registries that serve public images anonymously. Any other registry (a company GitLab, a
# private ECR) is unresolvable without a request, so image names never leave for it.
PUBLIC_REGISTRIES = frozenset(
    {DOCKER_HUB, "ghcr.io", "registry.gitlab.com", "quay.io", "mcr.microsoft.com", "public.ecr.aws"}
)
# Token endpoints a registry's auth challenge may send us to.
TOKEN_REALMS = frozenset(
    {"auth.docker.io", "ghcr.io", "gitlab.com", "quay.io", "mcr.microsoft.com", "public.ecr.aws"}
)
HUB_API = "https://hub.docker.com/v2/repositories"
MAX_PAGES = 10
PAGE_SIZE = 100

_CHALLENGE_PARAM = re.compile(r'(\w+)="([^"]*)"')
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')


class _HubTag(_Model):
    name: str


class _HubPage(_Model):
    results: list[_HubTag] = []
    next: str | None = None


class _TagList(_Model):
    tags: list[str] | None = None


class _Token(_Model):
    token: str | None = None
    access_token: str | None = None


class TokenCache:
    """Anonymous pull tokens per (registry, scope), shared by worker threads."""

    def __init__(self) -> None:
        self._tokens: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple[str, str]) -> str | None:
        with self._lock:
            return self._tokens.get(key)

    def put(self, key: tuple[str, str], token: str) -> None:
        with self._lock:
            self._tokens[key] = token


def fetch_image(
    client: HttpClient, registry: str, repository: str, *, now: datetime, tokens: TokenCache
) -> ImageState:
    """The tags of one (normalised) image repository; raises ``HttpError`` on failure."""
    if registry not in PUBLIC_REGISTRIES:
        return ImageState(
            registry=registry,
            repository=repository,
            status=TargetStatus.UNRESOLVABLE,
            last_attempt_at=now,
        )
    if registry == DOCKER_HUB:
        tags = _hub_tags(client, repository)
    else:
        tags = _registry_tags(client, registry, repository, tokens)
    if tags is None:
        return ImageState(
            registry=registry,
            repository=repository,
            status=TargetStatus.UNRESOLVABLE,
            checked_at=now,
            last_attempt_at=now,
        )
    return ImageState(
        registry=registry,
        repository=repository,
        status=TargetStatus.OK,
        tags=tuple(sorted(set(tags))),
        checked_at=now,
        last_attempt_at=now,
    )


def _hub_tags(client: HttpClient, repository: str) -> list[str] | None:
    """Most recently updated tags first, capped: official images have thousands of tags."""
    url: str | None = f"{HUB_API}/{repository}/tags?page_size={PAGE_SIZE}&ordering=last_updated"
    tags: list[str] = []
    for _ in range(MAX_PAGES):
        if url is None:
            break
        response = client.request("GET", url)
        if response.status == 404:
            return None
        page = _HubPage.model_validate(_ok_json(response, url))
        tags.extend(t.name for t in page.results)
        url = page.next if page.next and page.next.startswith(f"{HUB_API}/") else None
    return tags


def _registry_tags(
    client: HttpClient, registry: str, repository: str, tokens: TokenCache
) -> list[str] | None:
    base = f"https://{registry}"
    url: str | None = f"{base}/v2/{repository}/tags/list?n=1000"
    scope = f"repository:{repository}:pull"
    tags: list[str] = []
    for _ in range(MAX_PAGES):
        if url is None:
            break
        token = tokens.get((registry, scope))
        headers = {"Authorization": f"Bearer {token}"} if token else None
        response = client.request("GET", url, headers=headers)
        if response.status == 401:
            # No token yet, or the cached one expired: fetch a fresh one and retry once.
            token = _anonymous_token(client, response.headers.get("www-authenticate"), scope)
            if token is None:
                return None
            tokens.put((registry, scope), token)
            response = client.request(
                "GET", url, headers={"Authorization": f"Bearer {token}"}, cache=False
            )
        if response.status in {401, 403, 404}:
            return None
        tags.extend(_TagList.model_validate(_ok_json(response, url)).tags or [])
        url = _next_link(base, response.headers.get("link"))
    return tags


def _anonymous_token(client: HttpClient, challenge: str | None, scope: str) -> str | None:
    """Follow a ``Bearer realm=...`` challenge, but only to a known public token endpoint."""
    if not challenge or not challenge.lower().startswith("bearer "):
        return None
    params = dict(_CHALLENGE_PARAM.findall(challenge))
    realm = urlsplit(params.get("realm", ""))
    if realm.scheme != "https" or realm.hostname not in TOKEN_REALMS:
        return None
    query = {"scope": params.get("scope", scope)}
    if "service" in params:
        query["service"] = params["service"]
    url = f"{realm.geturl()}?{urlencode(query)}"
    response = client.request("GET", url, cache=False)
    if response.status != 200:
        return None
    token = _Token.model_validate(_ok_json(response, url))
    return token.token or token.access_token


def _next_link(base: str, link: str | None) -> str | None:
    match = _NEXT_LINK.search(link or "")
    if match is None:
        return None
    target = match[1]
    if target.startswith("/"):
        return f"{base}{target}"
    return target if target.startswith(f"{base}/") else None


def _ok_json(response: HttpResponse, url: str) -> object:
    if not 200 <= response.status < 300:
        raise HttpError(f"unexpected status {response.status}", url=url, status=response.status)
    return response.json()
