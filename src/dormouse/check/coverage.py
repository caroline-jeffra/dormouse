"""Which usages Dormouse can check, and why the rest are not checked.

Every usage lands in exactly one bucket. The same rules pick the lookup targets, so what is
counted as checked is exactly what is looked up.

Privacy: a package name goes to a public registry or OSV only when its origin is the public
registry. A usage whose origin is not recorded (a manifest without a lockfile, a lockfile
entry without a resolved URL) is looked up only if some tracked lockfile shows the same
package coming from the public registry; otherwise it might be internal and stays local.
"""

from collections.abc import Iterable
from enum import StrEnum

from dormouse.check.eol import RUNTIME_PRODUCTS
from dormouse.check.images import PUBLIC_REGISTRIES, normalise_image
from dormouse.check.registries import normalise_name
from dormouse.contract.snapshot import (
    ECOSYSTEM_NPM,
    ECOSYSTEM_PACKAGIST,
    ECOSYSTEM_PYPI,
    Kind,
    OriginKind,
    Usage,
)
from dormouse.versions import parse_version

REGISTRY_ECOSYSTEMS = frozenset({ECOSYSTEM_NPM, ECOSYSTEM_PACKAGIST, ECOSYSTEM_PYPI})

PackageKey = tuple[str, str]
"""(ecosystem, normalised name)."""
VersionKey = tuple[str, str, str]
"""(ecosystem, normalised name, version)."""
ImageKey = tuple[str, str]
"""(registry, repository), normalised."""


class Bucket(StrEnum):
    CHECKED = "checked"
    DECLARED_ONLY = "declared-only"
    """A registry package without a concrete version: bumps only, no CVE check."""
    INTERNAL = "internal"
    UNRESOLVABLE = "unresolvable"
    FAILED = "failed"


def package_key(usage: Usage) -> PackageKey:
    return usage.ecosystem, normalise_name(usage.ecosystem, usage.name)


def image_key(usage: Usage) -> ImageKey:
    return normalise_image(usage.registry, usage.repository or usage.name)


def public_packages(usages: Iterable[Usage]) -> set[PackageKey]:
    """Packages some usage shows coming from the public registry."""
    return {
        package_key(u)
        for u in usages
        if u.kind == Kind.PACKAGE
        and u.ecosystem in REGISTRY_ECOSYSTEMS
        and u.origin_kind == OriginKind.REGISTRY
    }


def bucket(usage: Usage, public: set[PackageKey]) -> Bucket:
    """The bucket from the usage alone (lookup outcomes can still move it to failed)."""
    if usage.kind == Kind.PACKAGE:
        return _package_bucket(usage, public)
    if usage.kind == Kind.IMAGE:
        if usage.unresolved or image_key(usage)[0] not in PUBLIC_REGISTRIES:
            return Bucket.UNRESOLVABLE
        return Bucket.CHECKED
    if usage.kind == Kind.RUNTIME and usage.product in RUNTIME_PRODUCTS:
        return Bucket.CHECKED
    return Bucket.UNRESOLVABLE


def _package_bucket(usage: Usage, public: set[PackageKey]) -> Bucket:
    origin = usage.origin_kind
    if origin in {OriginKind.VCS, OriginKind.PATH}:
        return Bucket.INTERNAL
    public_origin = origin == OriginKind.REGISTRY or (
        origin != OriginKind.CUSTOM_REGISTRY and package_key(usage) in public
    )
    if usage.ecosystem not in REGISTRY_ECOSYSTEMS or not public_origin:
        return Bucket.UNRESOLVABLE
    if usage.version is None:
        return Bucket.DECLARED_ONLY
    # A branch (dev-main) or a version that cannot be ordered cannot be checked.
    ordered = parse_version(usage.ecosystem, usage.version) is not None
    return Bucket.CHECKED if ordered else Bucket.UNRESOLVABLE


def version_key(usage: Usage) -> VersionKey:
    ecosystem, name = package_key(usage)
    return ecosystem, name, usage.version or ""
