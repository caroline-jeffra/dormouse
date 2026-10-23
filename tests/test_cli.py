import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path

import pytest
import respx
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from dormouse.cli import app
from dormouse.config import load_settings
from dormouse.db.engine import open_engine
from dormouse.db.models import DigestRow, FindingRow, NoticeRow, RepoRow
from dormouse.gitio import GitError, GitRepo
from dormouse.lock import run_lock
from dormouse.progress import DotProgress
from dormouse.services import check, digest
from tests.conftest import commit_files, fake_origin, git

MakeRepo = Callable[..., Path]
runner = CliRunner()


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DORMOUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DORMOUSE_CONFIG", raising=False)


@pytest.fixture
def code_root(tmp_path: Path, init_repo: MakeRepo) -> Path:
    root = tmp_path / "code"
    root.mkdir()
    for name in ("alpha", "beta"):
        repo = init_repo(name)
        commit_files(repo, {"README.md": "x"})
        fake_origin(repo, url=f"git@gitlab.example.com:example-org/{name}.git")
        repo.rename(root / name)
    return root


def test_version_flag_prints_package_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == version("dormouse")


def test_discover_adds_untracked_repos(code_root: Path) -> None:
    result = runner.invoke(app, ["repos", "discover", str(code_root)])
    assert result.exit_code == 0, result.output
    assert "found 2 repos" in result.stdout
    listing = runner.invoke(app, ["repos", "list"]).stdout
    assert "gitlab.example.com/example-org/alpha\tuntracked\t-\t" in listing
    assert "gitlab.example.com/example-org/beta\tuntracked" in listing


def test_track_by_identity_and_by_path_then_filter(code_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(code_root)])
    ok = runner.invoke(
        app,
        ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "active"],
    )
    assert ok.exit_code == 0, ok.output
    runner.invoke(app, ["repos", "track", str(code_root / "beta"), "--category", "dormant"])
    tracked = runner.invoke(app, ["repos", "list", "--tracked"]).stdout
    assert "alpha\ttracked\tactive" in tracked
    assert "beta\ttracked\tdormant" in tracked
    runner.invoke(app, ["repos", "untrack", "gitlab.example.com/example-org/beta"])
    assert "beta" not in runner.invoke(app, ["repos", "list", "--tracked"]).stdout
    assert "beta\tuntracked\tdormant" in runner.invoke(app, ["repos", "list", "--untracked"]).stdout


def test_categories_list_shows_counts(code_root: Path) -> None:
    assert "(no categories)" in runner.invoke(app, ["categories", "list"]).stdout
    runner.invoke(app, ["repos", "discover", str(code_root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "a"]
    )
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/beta", "--category", "a"])
    assert runner.invoke(app, ["categories", "list"]).stdout.strip() == "a\t2\tfeed: a"


def test_tracking_an_unknown_repo_fails_cleanly() -> None:
    result = runner.invoke(app, ["repos", "track", "nope", "--category", "x"])
    assert result.exit_code == 1
    assert "no repo matches" in result.output


def test_tracked_and_untracked_flags_are_exclusive() -> None:
    result = runner.invoke(app, ["repos", "list", "--tracked", "--untracked"])
    assert result.exit_code == 2


def test_missing_config_file_exits_with_an_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--config", str(tmp_path / "nope.yml"), "repos", "list"])
    assert result.exit_code == 2
    assert "config file not found" in result.output


def test_config_file_is_used(
    tmp_path: Path, code_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DORMOUSE_DATA_DIR")
    cfg = tmp_path / "c.yml"
    cfg.write_text(f"data_dir: {tmp_path / 'from-config'}\n")
    runner.invoke(app, ["--config", str(cfg), "repos", "discover", str(code_root)])
    assert (tmp_path / "from-config" / "dormouse.db").is_file()


COMPOSER = '{"require": {"acme/widgets": "^1.2"}, "require-dev": {"acme/testing": "^2"}}'
LOCK = (
    '{"packages": [{"name": "acme/widgets", "version": "v1.2.3", "dist": {"type": "zip", '
    '"url": "https://x"}, "notification-url": "https://packagist.org/downloads/"},'
    '{"name": "acme/trans", "version": "0.1.0"}],'
    '"packages-dev": [{"name": "acme/testing", "version": "2.0.0"}]}'
)


@pytest.fixture
def scanned_repo(tmp_path: Path, init_repo: MakeRepo) -> Path:
    root = tmp_path / "code"
    root.mkdir()
    repo = init_repo("alpha")
    commit_files(repo, {"composer.json": COMPOSER, "composer.lock": LOCK})
    fake_origin(repo, url="git@gitlab.example.com:example-org/alpha.git")
    # a later uncommitted edit must not leak into the inventory
    (repo / "composer.json").write_text('{"require": {"acme/uncommitted": "*"}}')
    repo.rename(root / "alpha")
    runner.invoke(app, ["repos", "discover", str(root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "active"]
    )
    return root / "alpha"


def test_scan_then_inventory_reports_counts_ref_and_manifest_grouping(scanned_repo: Path) -> None:
    scan = runner.invoke(app, ["scan"])
    assert scan.exit_code == 0, scan.output
    assert "scanned 1 repos (1 changed), 0 missing, 0 failed" in scan.stdout
    out = runner.invoke(app, ["inventory"]).stdout
    assert "== gitlab.example.com/example-org/alpha [active]" in out
    assert "ref origin/main (origin-head)" in out
    assert "3 packages: 2 direct (1 dev), 1 transitive" in out
    assert "- composer.json (composer, lock composer.lock)" in out
    assert "Packagist acme/widgets 1.2.3 [^1.2]" in out
    assert "Packagist acme/testing 2.0.0 [^2] (dev)" in out
    assert "acme/trans" not in out
    assert "acme/uncommitted" not in out


def test_inventory_all_includes_transitives(scanned_repo: Path) -> None:
    runner.invoke(app, ["scan"])
    assert "acme/trans" in runner.invoke(app, ["inventory", "--all"]).stdout


def test_inventory_json_is_machine_readable(scanned_repo: Path) -> None:
    runner.invoke(app, ["scan"])
    data = json.loads(runner.invoke(app, ["inventory", "--json"]).stdout)
    assert data[0]["identity"] == "gitlab.example.com/example-org/alpha"
    assert data[0]["category"] == "active"
    snapshot = data[0]["snapshot"]
    assert snapshot["schema_version"] == 1
    assert {u["name"] for u in snapshot["usages"]} == {
        "acme/widgets",
        "acme/testing",
        "acme/trans",
    }
    assert str(scanned_repo) not in json.dumps(data)


def test_inventory_for_one_repo_by_path(scanned_repo: Path) -> None:
    runner.invoke(app, ["scan"])
    out = runner.invoke(app, ["inventory", "--repo", str(scanned_repo)])
    assert out.exit_code == 0
    assert "alpha" in out.stdout


def test_inventory_before_scan_says_so(scanned_repo: Path) -> None:
    assert "(not scanned yet)" in runner.invoke(app, ["inventory"]).stdout


def test_inventory_with_nothing_tracked(code_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(code_root)])
    assert "(no tracked repos)" in runner.invoke(app, ["inventory"]).stdout


def test_scan_exits_nonzero_when_a_repo_fails(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = tmp_path / "code"
    root.mkdir()
    empty = init_repo("empty")
    git(empty, "remote", "add", "origin", "git@gitlab.example.com:example-org/empty.git")
    empty.rename(root / "empty")
    runner.invoke(app, ["repos", "discover", str(root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/empty", "--category", "c"]
    )
    result = runner.invoke(app, ["scan"])
    assert result.exit_code == 1
    assert "failed: gitlab.example.com/example-org/empty" in result.output


def test_discover_reports_an_unreadable_repo_on_stderr_and_keeps_going(
    code_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = GitRepo.remote_url

    def failing(self: GitRepo) -> str | None:
        if self.path.name == "beta":
            raise GitError("boom")
        return real(self)

    monkeypatch.setattr(GitRepo, "remote_url", failing)
    result = runner.invoke(app, ["repos", "discover", str(code_root)])
    assert result.exit_code == 0, result.output
    assert "found 1 repos" in result.stdout
    assert f"failed: {code_root / 'beta'}: GitError: boom" in result.stderr


def test_credentials_never_reach_the_inventory(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = tmp_path / "code"
    root.mkdir()
    repo = init_repo("alpha")
    lock = {
        "packages": [
            {
                "name": "acme/widgets",
                "version": "1.0.0",
                "source": {
                    "type": "git",
                    "url": "https://ci:FAKE-LOCK-TOKEN@gitlab.example.com/example-org/w.git",
                },
            }
        ]
    }
    commit_files(repo, {"composer.json": COMPOSER, "composer.lock": json.dumps(lock)})
    fake_origin(repo, url="https://oauth2:FAKE-REMOTE-TOKEN@gitlab.example.com/example-org/alpha")
    repo.rename(root / "alpha")
    runner.invoke(app, ["repos", "discover", str(root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "x"]
    )
    assert runner.invoke(app, ["scan"]).exit_code == 0

    out = runner.invoke(app, ["inventory", "--json"]).stdout
    listing = runner.invoke(app, ["repos", "list"]).stdout
    data = json.loads(out)
    assert data[0]["snapshot"]["repo"]["remote_url"] == (
        "https://gitlab.example.com/example-org/alpha"
    )
    widgets = next(u for u in data[0]["snapshot"]["usages"] if u["name"] == "acme/widgets")
    assert widgets["origin"] == "https://gitlab.example.com/example-org/w.git"
    for text in (out, listing):
        assert "FAKE-LOCK-TOKEN" not in text
        assert "FAKE-REMOTE-TOKEN" not in text


def test_scan_exits_1_and_reports_a_repo_whose_object_is_missing(code_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(code_root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "c"]
    )
    repo = code_root / "alpha"
    commit_files(repo, {"composer.json": '{"require": {"acme/widgets": "^1.0"}}'})
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    blob = git(repo, "rev-parse", "HEAD:composer.json")
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    result = runner.invoke(app, ["scan"])
    assert result.exit_code == 1
    assert "1 failed" in result.stdout
    assert "failed: gitlab.example.com/example-org/alpha" in result.output


def test_discover_prints_an_identity_changed_warning(code_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(code_root)])
    runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "keep"]
    )
    remote = "git@gitlab.example.com:example-org/z.git"
    git(code_root / "alpha", "remote", "set-url", "origin", remote)
    result = runner.invoke(app, ["repos", "discover", str(code_root)])
    assert result.exit_code == 0, result.output
    assert "warning [identity-changed]" in result.output
    listing = runner.invoke(app, ["repos", "list", "--tracked"]).stdout
    assert "gitlab.example.com/example-org/z\ttracked\tkeep" in listing


def test_track_warns_to_only_track_trusted_repos(code_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(code_root)])
    result = runner.invoke(
        app, ["repos", "track", "gitlab.example.com/example-org/alpha", "--category", "a"]
    )
    assert result.exit_code == 0
    assert "only track repos you trust" in result.stderr
    assert "trust" not in result.stdout


def test_scan_help_says_only_trusted_repos_are_scanned() -> None:
    result = runner.invoke(app, ["scan", "--help"])
    assert "trust" in result.stdout


PACKAGE_JSON = json.dumps({"name": "app", "dependencies": {"left-pad": "^1.0.0"}})
PACKAGE_LOCK = json.dumps(
    {
        "name": "app",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "app", "dependencies": {"left-pad": "^1.0.0"}},
            "node_modules/left-pad": {
                "version": "1.0.0",
                "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.0.0.tgz",
            },
        },
    }
)


@pytest.fixture
def npm_root(tmp_path: Path, init_repo: MakeRepo) -> Path:
    root = tmp_path / "npm-code"
    root.mkdir()
    repo = init_repo("app")
    commit_files(repo, {"package.json": PACKAGE_JSON, "package-lock.json": PACKAGE_LOCK})
    fake_origin(repo, url="git@gitlab.example.com:example-org/app.git")
    repo.rename(root / "app")
    return root


def _mock_world(router: respx.MockRouter, *, osv_status: int = 200) -> None:
    router.get("https://endoflife.date/api/v1/products/full").respond(json={"result": []})
    router.get("https://registry.npmjs.org/left-pad").respond(
        json={"dist-tags": {"latest": "1.3.0"}, "versions": {"1.0.0": {}, "1.3.0": {}}}
    )
    router.post("https://api.osv.dev/v1/querybatch").respond(osv_status, json={"results": [{}]})


def test_check_scans_then_looks_up_tracked_dependencies(npm_root: Path) -> None:
    assert runner.invoke(app, ["repos", "discover", str(npm_root)]).exit_code == 0
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    with respx.mock as router:
        _mock_world(router)
        result = runner.invoke(app, ["check"])
    assert result.exit_code == 0, result.output
    assert "scanned 1 repos (1 changed)" in result.stdout
    assert "checked 1 packages, 1 versions against OSV, 0 images" in result.stdout
    assert "coverage: checked 1" in result.stdout
    assert "registries ok" in result.stdout


def test_check_reports_each_stage_on_stderr_when_it_is_a_terminal(
    npm_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    monkeypatch.setattr("dormouse.cli._progress", lambda: DotProgress(sys.stderr))
    with respx.mock as router:
        _mock_world(router)
        result = runner.invoke(app, ["check"])
    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines()[:9] == [
        "discovering repos ... done",
        "scanning 1 repos . done",
        "looking up end of life ... done",
        "looking up 1 packages . done",
        "checking 1 versions against OSV . done",
        "fetching 0 advisories ... done",
        "looking up 0 images ... done",
        "diffing 1 repos . done",
        "publishing ... done",
    ]
    assert "discovering" not in result.stdout


def test_check_shows_no_progress_when_stderr_is_not_a_terminal(npm_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    with respx.mock as router:
        _mock_world(router)
        result = runner.invoke(app, ["check"])
    assert "discovering" not in result.output


def test_check_no_scan_uses_stored_snapshots_and_fails_on_lookup_errors(npm_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    runner.invoke(app, ["scan"])
    with respx.mock as router:
        _mock_world(router, osv_status=400)
        result = runner.invoke(app, ["check", "--no-scan"])
    assert result.exit_code == 1
    assert "scanned" not in result.stdout
    assert "osv failed" in result.stdout
    assert "failed: OSV npm left-pad 1.0.0" in result.stderr


ADVISORY = {
    "id": "GHSA-lp",
    "modified": "2026-01-01T00:00:00Z",
    "database_specific": {"severity": "HIGH"},
    "affected": [
        {
            "package": {"ecosystem": "npm", "name": "left-pad"},
            "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.3.0"}]}],
        }
    ],
}


def test_check_end_to_end_produces_findings_and_a_rerun_changes_nothing(npm_root: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    with respx.mock as router:
        _mock_world(router)
        router.post("https://api.osv.dev/v1/querybatch").respond(
            json={"results": [{"vulns": [{"id": "GHSA-lp", "modified": ADVISORY["modified"]}]}]}
        )
        router.get("https://api.osv.dev/v1/vulns/GHSA-lp").respond(json=ADVISORY)
        first = runner.invoke(app, ["check"])
        second = runner.invoke(app, ["check"])
    assert first.exit_code == 0, first.output
    assert "findings in 1 repos: 2 new, 0 changed, 0 reopened, 0 resolved" in first.stdout
    assert "findings in 1 repos: 0 new, 0 changed, 0 reopened, 0 resolved" in second.stdout
    listed = runner.invoke(app, ["findings"]).stdout  # the vuln, plus a lockfile refresh
    assert "left-pad 1.0.0 -> 1.3.0: 1 advisory (1 high)" in listed
    report = runner.invoke(app, ["report", "--repo", "gitlab.example.com/example-org/app"])
    assert report.exit_code == 0
    assert "Security:" in report.stdout
    assert "Coverage: checked 1" in report.stdout


CRITICAL = {
    **ADVISORY,
    "id": "GHSA-crit",
    "database_specific": {"severity": "CRITICAL"},
}


def _digests(data: Path) -> list[tuple[str, str, list[int]]]:
    engine = open_engine(data / "dormouse.db")
    with Session(engine) as session:
        rows = session.scalars(select(DigestRow).order_by(DigestRow.id))
        return [(r.kind, r.feed, list(r.finding_ids)) for r in rows]


@pytest.fixture
def two_repo_root(npm_root: Path, init_repo: MakeRepo) -> Path:
    other = init_repo("lib")
    commit_files(other, {"README.md": "x"})
    fake_origin(other, url="git@gitlab.example.com:example-org/lib.git")
    other.rename(npm_root / "lib")
    return npm_root


def _osv(router: respx.MockRouter, *advisories: Mapping[str, object]) -> None:
    vulns = [{"id": a["id"], "modified": a["modified"]} for a in advisories]
    router.post("https://api.osv.dev/v1/querybatch").respond(json={"results": [{"vulns": vulns}]})
    for advisory in advisories:
        router.get(f"https://api.osv.dev/v1/vulns/{advisory['id']}").respond(json=advisory)


def test_check_publishes_baseline_and_system_news_once_then_alerts(
    two_repo_root: Path, tmp_path: Path
) -> None:
    runner.invoke(app, ["repos", "discover", str(two_repo_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    with respx.mock as router:
        _mock_world(router)
        _osv(router, ADVISORY)
        first = runner.invoke(app, ["check"])
        second = runner.invoke(app, ["check"])
    assert first.exit_code == 0, first.output
    assert "published: 1 baseline, 1 system" in first.stdout
    assert "published" not in second.stdout
    data = tmp_path / "data"
    [baseline, system] = _digests(data)
    assert (baseline[0], baseline[1], len(baseline[2])) == ("baseline", "c", 2)
    assert system[:2] == ("system", "system")

    with respx.mock as router:
        _mock_world(router)
        _osv(router, ADVISORY, CRITICAL)
        later = datetime.now(UTC) + timedelta(days=1)  # past the OSV freshness window
        engine = open_engine(data / "dormouse.db")
        third = check(settings=load_settings(None), engine=engine, now=later)
    assert third.published == {"alert": 1}
    alert = _digests(data)[-1]
    assert alert[:2] == ("alert", "c")
    published = digest(settings=load_settings(None), engine=open_engine(data / "dormouse.db"))
    assert published == {"digest": 1}
    engine = open_engine(data / "dormouse.db")
    with Session(engine) as session:
        last = session.scalars(select(DigestRow).order_by(DigestRow.id.desc())).first()
        assert last is not None
        assert last.finding_ids == []  # the critical was already alerted
        assert "Alerted since the last digest" in last.rendered_text
        assert "left-pad" in last.rendered_text


def test_check_skips_when_another_run_holds_the_lock(npm_root: Path, tmp_path: Path) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    with run_lock(tmp_path / "data"):
        result = runner.invoke(app, ["check"])
    assert result.exit_code == 75
    assert "skipped: another check or digest run is in progress" in result.stderr


def test_an_upgraded_m2_database_publishes_every_finding_exactly_once(
    npm_root: Path, tmp_path: Path
) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    data = tmp_path / "data"
    with respx.mock as router:
        _mock_world(router)
        _osv(router, ADVISORY)
        runner.invoke(app, ["check"])
        # Rewind to what an M2 database looks like after migrating: nothing published yet.
        engine = open_engine(data / "dormouse.db")
        with Session(engine) as session, session.begin():
            session.execute(delete(DigestRow))
            session.execute(delete(NoticeRow))
            session.execute(update(RepoRow).values(introduced_at=None))
            session.execute(update(FindingRow).values(published_at=None))
        upgraded = runner.invoke(app, ["check"])
    assert "published: 1 baseline" in upgraded.stdout
    digest(settings=load_settings(None), engine=engine)
    carried = Counter(i for _, _, ids in _digests(data) for i in ids)
    with Session(engine) as session:
        all_ids = set(session.scalars(select(FindingRow.id)))
    assert set(carried) == all_ids
    assert set(carried.values()) == {1}


def _db_dump(data: Path) -> list[str]:
    """The database's logical content. Raw bytes are no use: an engine left open by an
    earlier in-process command may checkpoint the WAL at any moment."""
    connection = sqlite3.connect(f"file:{data / 'dormouse.db'}?mode=ro", uri=True)
    try:
        return list(connection.iterdump())
    finally:
        connection.close()


def test_digest_dry_run_prints_and_changes_nothing_then_publishes(
    npm_root: Path, tmp_path: Path
) -> None:
    runner.invoke(app, ["repos", "discover", str(npm_root)])
    runner.invoke(app, ["repos", "track", "gitlab.example.com/example-org/app", "--category", "c"])
    with respx.mock as router:
        _mock_world(router)
        _osv(router, ADVISORY)
        runner.invoke(app, ["check"])
    data = tmp_path / "data"
    before = _db_dump(data)
    preview = runner.invoke(app, ["digest", "--dry-run", "--category", "c"])
    assert preview.exit_code == 0, preview.output
    assert preview.stdout.startswith("c: nothing new\n")
    assert "Last checked:" in preview.stdout
    assert _db_dump(data) == before
    published = runner.invoke(app, ["digest"])
    assert published.exit_code == 0, published.output
    assert published.stdout == "published 0 digests\n"  # nothing new, publish_empty off
    unknown = runner.invoke(app, ["digest", "--category", "nope"])
    assert unknown.exit_code == 1
    assert "no category 'nope'" in unknown.stderr


def test_digest_dry_run_needs_a_migrated_database(tmp_path: Path) -> None:
    result = runner.invoke(app, ["digest", "--dry-run"])
    assert result.exit_code == 1
    assert "no database" in result.stderr
