# Dormouse

Dormouse watches the dependencies of dormant repos: it discovers git repos, reads their manifests at the default-branch ref (never the working tree), and keeps a versioned inventory in SQLite. M1 is the terminal inventory only; run `uv run dormouse --help`.
