# Dormouse

Dormouse watches the dependencies of dormant repos: it discovers git repos, reads their manifests at the default-branch ref (never the working tree), and keeps a versioned inventory in SQLite. M1 is the terminal inventory only; run `uv run dormouse --help`.

**Only track repos you trust.** Dormouse never executes repo code and reads repos with git plumbing only, but it parses whatever is committed. A deliberately hostile repo can still make a scan very slow or exhaust memory. It is built for code you maintain yourself.
