"""An in-memory ``StateView`` and small usage builders for diff tests."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from dormouse.check.models import (
    Advisory,
    EolRelease,
    ImageState,
    PackageState,
    Severity,
    TargetStatus,
    VersionAdvisories,
    VersionInfo,
)
from dormouse.contract.snapshot import Kind, OriginKind, Role, Scope, Usage
from dormouse.diff.model import RepoContext
from dormouse.policy import ActivityMode, Policy

T0 = datetime(2026, 6, 1, tzinfo=UTC)
TODAY = date(2026, 6, 1)
REPO = "gitlab.example.com/example-org/app"


@dataclass
class FakeState:
    packages: dict[tuple[str, str], PackageState] = field(default_factory=dict)
    answers: dict[tuple[str, str, str], VersionAdvisories] = field(default_factory=dict)
    advisory_details: dict[str, Advisory] = field(default_factory=dict)
    images: dict[tuple[str, str], ImageState] = field(default_factory=dict)
    releases: dict[str, list[EolRelease]] = field(default_factory=dict)
    identifiers: dict[str, str] = field(default_factory=dict)

    def package(self, ecosystem: str, name: str) -> PackageState | None:
        return self.packages.get((ecosystem, name))

    def version_advisories(
        self, ecosystem: str, name: str, version: str
    ) -> VersionAdvisories | None:
        return self.answers.get((ecosystem, name, version))

    def advisories(self, osv_ids: Iterable[str]) -> dict[str, Advisory]:
        return {i: self.advisory_details[i] for i in osv_ids if i in self.advisory_details}

    def image(self, registry: str, repository: str) -> ImageState | None:
        return self.images.get((registry, repository))

    def eol_releases(self, product: str) -> list[EolRelease]:
        return self.releases.get(product, [])

    def eol_identifiers(self) -> dict[str, str]:
        return self.identifiers

    # Builders

    def add_package(
        self, ecosystem: str, name: str, *versions: str, latest: str | None = None
    ) -> None:
        self.packages[(ecosystem, name)] = PackageState(
            ecosystem=ecosystem,
            name=name,
            status=TargetStatus.OK,
            latest_stable=latest or (versions[-1] if versions else None),
            versions=tuple(
                VersionInfo(version=v, stable="-" not in v and "rc" not in v) for v in versions
            ),
            checked_at=T0,
        )

    def add_answer(self, ecosystem: str, name: str, version: str, *ids: str) -> None:
        self.answers[(ecosystem, name, version)] = VersionAdvisories(
            ecosystem=ecosystem, name=name, version=version, checked_at=T0, osv_ids=ids
        )

    def add_advisory(
        self,
        osv_id: str,
        severity: Severity | None,
        *,
        package: tuple[str, str] = ("npm", "axios"),
        fixed: str | None = None,
        withdrawn: bool = False,
    ) -> None:
        ecosystem, name = package
        events: list[dict[str, str]] = [{"introduced": "0"}]
        if fixed:
            events.append({"fixed": fixed})
        affected: dict[str, Any] = {
            "package": {"ecosystem": ecosystem, "name": name},
            "ranges": [{"type": "ECOSYSTEM", "events": events}],
        }
        self.advisory_details[osv_id] = Advisory(
            osv_id=osv_id,
            modified=T0,
            withdrawn=T0 if withdrawn else None,
            severity=severity,
            affected=(affected,),
        )


def package(name: str, version: str | None = "1.0.0", **overrides: Any) -> Usage:
    """A locked, direct, runtime-scope npm usage from the public registry, unless overridden."""
    fields: dict[str, Any] = {
        "ecosystem": "npm",
        "name": name,
        "kind": Kind.PACKAGE,
        "source_kind": "package-lock.json",
        "version": version,
        "locked": version is not None,
        "manifest_path": "package.json",
        "lockfile_path": "package-lock.json" if version is not None else None,
        "direct": True,
        "scope": Scope.RUNTIME,
        "origin_kind": OriginKind.REGISTRY,
    }
    renames = {"manifest": "manifest_path", "lockfile": "lockfile_path", "origin": "origin_kind"}
    fields.update({renames.get(k, k): v for k, v in overrides.items()})
    return Usage.model_validate(fields)


def runtime(
    product: str,
    *,
    version: str | None = None,
    constraint: str | None = None,
    source_kind: str = "composer.json",
    manifest: str = "composer.json",
) -> Usage:
    return Usage(
        ecosystem="runtime",
        name=product,
        kind=Kind.RUNTIME,
        role=Role.CONCRETE if version else Role.CONSTRAINT,
        product=product,
        source_kind=source_kind,
        version=version,
        constraint=constraint,
        manifest_path=manifest,
    )


def image(
    repository: str, tag: str | None, *, manifest: str = "Dockerfile", registry: str | None = None
) -> Usage:
    return Usage(
        ecosystem="docker",
        name=repository,
        kind=Kind.IMAGE,
        role=Role.IMAGE,
        source_kind="Dockerfile",
        manifest_path=manifest,
        registry=registry,
        repository=repository,
        tag=tag,
    )


def context(
    usages: list[Usage],
    state: FakeState,
    *,
    policy: Policy | None = None,
    mode: ActivityMode = ActivityMode.DORMANT,
) -> RepoContext:
    return RepoContext(
        identity=REPO,
        usages=usages,
        state=state,
        policy=policy or Policy(),
        mode=mode,
        today=TODAY,
        public=frozenset(),
    )
