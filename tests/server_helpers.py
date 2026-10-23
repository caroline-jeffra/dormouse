"""Shared fixtures for server tests."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dormouse.config import Settings
from dormouse.db.engine import open_engine
from dormouse.server.app import create_app


def make_app(tmp_path: Path, **settings: object) -> FastAPI:
    config = Settings.model_validate({"data_dir": tmp_path / "data", **settings})
    return create_app(config, open_engine(tmp_path / "data" / "dormouse.db"))


def client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
