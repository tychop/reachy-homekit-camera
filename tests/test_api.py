"""Every UI route through the real FastAPI app, not the stdlib server.

Regressie: `request: Request` werd door `from __future__ import annotations`
into a string. FastAPI saw no Request type and required ?request=, HTTP 422.
"""

import threading
import time

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reachy_homekit_camera.config import from_dict
from reachy_homekit_camera.robot import MockRobot
from reachy_homekit_camera.runtime import Runtime
from reachy_homekit_camera.web import mount_fastapi


class _State:
    def __init__(self) -> None:
        self.pincode = b"321-45-678"
        self.paired = False
        self.setup_id = "WAC1"


class _Driver:
    def __init__(self) -> None:
        self.state = _State()


class _Root:
    category = 2

    def __init__(self, driver: _Driver) -> None:
        self.driver = driver


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_WACHT_DATA", str(tmp_path))
    config = from_dict({})
    config.config_path = tmp_path / "config.yaml"
    robot = MockRobot(width=config.camera.width, height=config.camera.height)
    runtime = Runtime(config, robot, threading.Event(), "127.0.0.1")
    runtime.controller.set_switch(False)
    runtime._tick(1.0)
    driver = _Driver()
    runtime.driver = driver
    runtime.homekit_root = _Root(driver)
    holder = {"runtime": runtime}
    app = FastAPI()
    mount_fastapi(app, holder)
    with TestClient(app) as test_client:
        yield test_client, runtime


def test_every_ui_route_is_not_a_422(client):
    http, runtime = client
    status = http.get("/api/status")
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["ready"] is True
    assert body["homekit"]["pin"] == "321-45-678"
    assert body["detection"] is True
    assert body["guard_reason"] is None
    assert body["homekit"]["uri"].startswith("X-HM://")
    assert "request" not in status.text

    snap = http.get("/api/snapshot.jpg")
    assert snap.status_code == 200
    assert snap.headers["content-type"].startswith("image/jpeg")
    assert snap.content[:2] == b"\xff\xd8"

    qr = http.get("/api/homekit/qr.png")
    assert qr.status_code == 200
    assert qr.headers["content-type"].startswith("image/png")
    assert qr.content[:8] == b"\x89PNG\r\n\x1a\n"

    guard = http.post("/api/guard", json={"on": True})
    assert guard.status_code == 200
    assert guard.json()["on"] is True
    detection = http.post("/api/detection", json={"on": False})
    assert detection.status_code == 200
    assert detection.json()["on"] is False
    assert http.get("/api/status").json()["detection"] is False
    http.post("/api/detection", json={"on": True})

    schema = http.post(
        "/api/schema",
        json={"timezone": "Europe/Amsterdam", "windows": [{"days": ["mon"], "start": "09:00", "end": "17:00"}]},
    )
    assert schema.status_code == 200

    sensitivity = http.post("/api/sensitivity", json={"value": 0.4})
    assert gevoelig.status_code == 200
    assert gevoelig.json()["value"] == 0.4

    face = http.post("/api/faces", json={"name": "Tycho"})
    assert gezicht.status_code == 200, gezicht.text
    person_id = gezicht.json()["id"]

    removed = http.delete(f"/api/faces/{person_id}")
    assert verwijder.status_code == 200

    wakker = http.post("/api/wakker")
    assert wakker.status_code == 200

    sim = http.post("/api/simulate", json={"kind": "motion"})
    assert sim.status_code == 200

    with http.stream("GET", "/api/stream.mjpg") as stream:
        assert stream.status_code == 200
        assert "multipart" in stream.headers["content-type"]
        chunk = next(stream.iter_bytes())
        assert b"--frame" in chunk
        assert b"\xff\xd8" in chunk

    missing = http.get("/api/does-not-exist")
    assert missing.status_code == 404
    assert runtime.switch_on is True
