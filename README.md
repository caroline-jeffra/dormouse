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
| `serve [--host] [--port]` | Serve the feeds and run checks and digests on their schedules |

## Digests

Findings are published as digests, once each: a reader is told about a finding when it appears, again only if it changes materially (a new advisory, a higher severity, a newer target), and once more when it is resolved.

| Kind | When | Content |
|---|---|---|
| **baseline** | Right after a repo's first check | That repo's full state, as in `report` |
| **alert** | Right after a check | New findings at or above `schedule.immediate_min_severity` (default critical) |
| **digest** | `digest`, or on the category's schedule | What changed in the category, per package across repos, with a health footer |
| **system** | Right after a check, when something changed | New untracked repos, missing repos, failing sources, packages that cannot be checked, downtime |

Each category has its own feed; system news has the `system` feed. Digests with nothing new are skipped unless `schedule.publish_empty` is set. Suppressed findings are never published while suppressed. Only one `check` or `digest` runs at a time; a second one exits with status 75 and changes nothing.

## Feeds and the server

`dormouse serve` listens on `127.0.0.1:8573` and runs the scheduler: a check on `schedule.check`, and each category's digest on `schedule.digest` (five-field crons in `schedule.timezone`). It is sleep-safe: a laptop that slept through several slots runs each missed job once on wake, the check first. A failed check is retried three times, 15 minutes apart.

| Path | Serves |
|---|---|
| `/` | Links to every feed |
| `/feed.xml` | Every digest |
| `/feed/<slug>.xml` | One category's baselines, alerts and digests (`categories list` shows slugs) |
| `/feed/system.xml` | System news |
| `/digests/<id>` | One digest as a page |
| `/healthz` | 503 before the first check or while a whole source fails; `degraded` (200) when only some lookups failed |

**There is no login.** The server answers only Host headers in `server.allowed_hosts` (blocking DNS rebinding), only GET and HEAD, and sends a strict Content-Security-Policy. Keep it bound to localhost.

## Docker

```bash
cp dormouse.example.yml dormouse.yml   # set mounts: host_path /absolute/path/to/code -> container_path /host/code
docker compose up -d
docker compose exec dormouse dormouse repos discover "$HOME/code"   # host paths, as in the UI
docker compose exec dormouse dormouse repos track <repo> --category <name>
```

The image runs as uid 10001 on Debian trixie (git 2.47). `compose.yml` mounts `~/code` read-only, keeps the database and HTTP cache in the `dormouse-data` volume, and publishes port 8573 on `127.0.0.1` only (set `DORMOUSE_PORT` to publish another host port, and match `server.base_url` so feed links point at it); inside the container the server binds `0.0.0.0`, which is safe only because of that publish. The container has no repo credentials and never fetches.

After editing `dormouse.yml`, run `docker compose up -d --force-recreate`: the config is a single-file mount, so an editor that saves by replacing the file leaves the running container seeing the old copy, or none.

**Only track repos you trust**, in Docker as anywhere: Dormouse parses whatever they commit. Linked worktrees and submodules whose `.git` files point at host paths cannot be read inside the container.

## What leaves your machine

`check` calls OSV.dev, endoflife.date, the public package registries (npm, Packagist, PyPI) and public image registries (Docker Hub, GHCR, GitLab.com, Quay, MCR, public ECR). **Only names known to come from the public registry are sent.** Packages from git, paths or private registries, and private images, are never looked up. A dependency whose origin is not recorded (no lockfile) is looked up only if another tracked repo's lockfile shows it is public. Responses are cached under the data directory.

## Policy

Global policy (activity mode, CVE thresholds, bump reporting, ignore rules) lives in the YAML config; see `dormouse.example.yml`.
