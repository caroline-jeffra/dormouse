from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from dormouse.cli import app
from dormouse.scheduler import Scheduler

runner = CliRunner()


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DORMOUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DORMOUSE_CONFIG", raising=False)


def test_serve_binds_localhost_and_runs_the_scheduler_in_the_lifespan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_check(**_kwargs: Any) -> SimpleNamespace:  # no network from the first tick
        return SimpleNamespace(ok=True)

    def fake_run(application: FastAPI, **options: Any) -> None:
        seen.update(options)
        with TestClient(application, base_url="http://localhost") as web:  # runs the lifespan
            seen["livez"] = web.get("/livez").status_code

    monkeypatch.setattr("dormouse.cli.check_repos", fake_check)
    monkeypatch.setattr("uvicorn.run", fake_run)
    started: list[bool] = []
    original_start = Scheduler.start
    original_stop = Scheduler.stop

    def start(self: Scheduler) -> None:
        original_start(self)
        started.append(self.running)

    def stop(self: Scheduler) -> None:
        original_stop(self)
        started.append(self.running)

    monkeypatch.setattr(Scheduler, "start", start)
    monkeypatch.setattr(Scheduler, "stop", stop)
    result = runner.invoke(app, ["serve"])
    assert result.exit_code == 0, result.output
    assert (seen["host"], seen["port"], seen["workers"]) == ("127.0.0.1", 8573, 1)
    assert (seen["proxy_headers"], seen["server_header"]) == (False, False)
    assert seen["livez"] == 200
    assert started == [True, False]


def test_serve_host_and_port_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda _app, **o: seen.update(o))
    assert runner.invoke(app, ["serve", "--host", "0.0.0.0", "--port", "9000"]).exit_code == 0  # noqa: S104
    assert (seen["host"], seen["port"]) == ("0.0.0.0", 9000)  # noqa: S104
