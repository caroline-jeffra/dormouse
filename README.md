# Dormouse

Dormouse watches the dependencies of dormant repos: it discovers git repos, reads their manifests at the default-branch ref (never the working tree), looks up every package, image and runtime once, and keeps findings (CVEs, outdated constraints, end of life, runtime drift) with a lifecycle. Run `uv run dormouse --help`.

**Only track repos you trust.** Dormouse never executes repo code and reads repos with git plumbing only, but it parses whatever is committed. A deliberately hostile repo can still make a scan very slow or exhaust memory. It is built for code you maintain yourself.

## Commands

| Command | Does |
|---|---|
| `repos discover <dir>` | Find git repos under a directory (they start untracked) |
| `repos track <repo> --category <name>` | Track a repo; `repos untrack` stops |
| `categories list` | Categories, their repo counts and feed slugs |
| `check [--no-scan]` | Rescan tracked repos, look up their dependencies, update findings, publish baselines, alerts and system news |
| `digest [--category X] [--dry-run]` | Publish each category's digest of what changed now, or print it and change nothing |
| `report [--repo X]` | Per-repo state: security, end of life and drift, outdated packages, coverage |
| `findings [--repo X] [--suppressed] [--all]` | List findings with their ids |
| `snooze <id> <days>` | Hide a finding for a while |
| `ignore version <id>` | Hide it until a newer target or another advisory appears |
| `ignore package <id>` | Hide every finding about that package in that repo |
| `unsuppress <id>` | Undo the above |
| `inventory [--repo X]` | Show the parsed usages |

## Digests

Findings are published as digests, once each: a reader is told about a finding when it appears, again only if it changes materially (a new advisory, a higher severity, a newer target), and once more when it is resolved.

| Kind | When | Content |
|---|---|---|
| **baseline** | Right after a repo's first check | That repo's full state, as in `report` |
| **alert** | Right after a check | New findings at or above `schedule.immediate_min_severity` (default critical) |
| **digest** | `digest`, or on the category's schedule | What changed in the category, per package across repos, with a health footer |
| **system** | Right after a check, when something changed | New untracked repos, missing repos, failing sources, packages that cannot be checked, downtime |

Each category has its own feed; system news has the `system` feed. Digests with nothing new are skipped unless `schedule.publish_empty` is set. Suppressed findings are never published while suppressed. Only one `check` or `digest` runs at a time; a second one exits with status 75 and changes nothing.

## What leaves your machine

`check` calls OSV.dev, endoflife.date, the public package registries (npm, Packagist, PyPI) and public image registries (Docker Hub, GHCR, GitLab.com, Quay, MCR, public ECR). **Only names known to come from the public registry are sent.** Packages from git, paths or private registries, and private images, are never looked up. A dependency whose origin is not recorded (no lockfile) is looked up only if another tracked repo's lockfile shows it is public. Responses are cached under the data directory.

## Policy

Global policy (activity mode, CVE thresholds, bump reporting, ignore rules) lives in the YAML config; see `dormouse.example.yml`.
