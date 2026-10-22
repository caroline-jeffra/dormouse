# Dormouse

Dormouse watches the dependencies of dormant repos: it discovers git repos, reads their manifests at the default-branch ref (never the working tree), looks up every package, image and runtime once, and keeps findings (CVEs, outdated constraints, end of life, runtime drift) with a lifecycle. Run `uv run dormouse --help`.

**Only track repos you trust.** Dormouse never executes repo code and reads repos with git plumbing only, but it parses whatever is committed. A deliberately hostile repo can still make a scan very slow or exhaust memory. It is built for code you maintain yourself.

## Commands

| Command | Does |
|---|---|
| `repos discover <dir>` | Find git repos under a directory (they start untracked) |
| `repos track <repo> --category <name>` | Track a repo; `repos untrack` stops |
| `check [--no-scan]` | Rescan tracked repos, look up their dependencies, update findings |
| `report [--repo X]` | Per-repo state: security, end of life and drift, outdated packages, coverage |
| `findings [--repo X] [--suppressed] [--all]` | List findings with their ids |
| `snooze <id> <days>` | Hide a finding for a while |
| `ignore version <id>` | Hide it until a newer target or another advisory appears |
| `ignore package <id>` | Hide every finding about that package in that repo |
| `unsuppress <id>` | Undo the above |
| `inventory [--repo X]` | Show the parsed usages |

## What leaves your machine

`check` calls OSV.dev, endoflife.date, the public package registries (npm, Packagist, PyPI) and public image registries (Docker Hub, GHCR, GitLab.com, Quay, MCR, public ECR). **Only names known to come from the public registry are sent.** Packages from git, paths or private registries, and private images, are never looked up. A dependency whose origin is not recorded (no lockfile) is looked up only if another tracked repo's lockfile shows it is public. Responses are cached under the data directory.

## Policy

Global policy (activity mode, CVE thresholds, bump reporting, ignore rules) lives in the YAML config; see `dormouse.example.yml`.
