"""Every UI route through the real FastAPI app, not the stdlib server.

Regression: `from __future__ import annotations` turned `request: Request`
into a string. FastAPI saw no Request type and required ?request=, HTTP 422.
"""

import threading
import time

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reachy_sentry.config import from_dict
from reachy_sentry.robot import MockRobot
from reachy_sentry.runtime import Runtime
from reachy_sentry.web import mount_fastapi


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
    monkeypatch.setenv("REACHY_SENTRY_DATA", str(tmp_path))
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
    assert body["sentry_reason"] is None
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

    guard = http.post("/api/sentry", json={"on": True})
    assert guard.status_code == 200
    assert guard.json()["on"] is True
    detection = http.post("/api/detection", json={"on": False})
    assert detection.status_code == 200
    assert detection.json()["on"] is False
    assert http.get("/api/status").json()["detection"] is False
    http.post("/api/detection", json={"on": True})

    schedule = http.post(
        "/api/schedule",
        json={"timezone": "Europe/Amsterdam", "windows": [{"days": ["mon"], "start": "09:00", "end": "17:00"}]},
    )
    assert schedule.status_code == 200

    sensitivity = http.post("/api/sensitivity", json={"value": 0.4})
    assert sensitivity.status_code == 200
    assert sensitivity.json()["value"] == 0.4

    face = http.post("/api/faces", json={"name": "Sample"})
    assert face.status_code != 422, face.text
    if face.status_code == 200:
        person_id = face.json()["id"]
        removed = http.delete(f"/api/faces/{person_id}")
        assert removed.status_code == 200
    else:
        # A drawing or an empty view is not a person. The route still answered.
        assert face.status_code == 400, face.text
        assert face.json()["error"] == "No face in the picture."

    wake = http.post("/api/wake")
    assert wake.status_code == 200

    test_rec = http.post("/api/test-recording", json={"seconds": 0.2})
    assert test_rec.status_code == 200, test_rec.text
    body = test_rec.json()
    assert body["ok"] is True and body["seconds"] == 0.2
    status = http.get("/api/status").json()
    assert status["test_recording"]["active"] is True
    assert status["switch"] is True  # already turned on earlier in this test
    # Detection is still whatever this test left it (on).
    assert status["detection"] is True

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



def test_saved_schedule_shows_up_in_status(client):
    http, _runtime = client
    windows = [{"days": ["mon", "tue", "wed", "thu", "fri"], "start": "18:00", "end": "23:00"}]
    response = http.post("/api/schedule", json={"timezone": "Europe/Amsterdam", "windows": windows})
    assert response.status_code == 200, response.text
    status = http.get("/api/status").json()
    assert status["schedule"] == windows
    assert status["timezone"] == "Europe/Amsterdam"


def test_presence_config_and_manual_override_round_trip(client):
    http, _runtime = client
    payload = {
        "auto_sentry": True,
        "grace_s": 120,
        "devices": [{"name": "Phone", "address": "phone.home.example"}],
    }
    saved = http.post("/api/presence/config", json=payload)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["auto_sentry"] is True
    assert body["grace_s"] == 120
    assert body["devices"] == payload["devices"]
    assert http.get("/api/status").json()["presence"]["devices"] == payload["devices"]

    away = http.post("/api/presence", json={"home": False})
    assert away.status_code == 200, away.text
    assert away.json()["state"] == "away"
    status = http.get("/api/status").json()
    # Guard starts off, so Away mode turns it on. Detection already starts on, so it is left alone.
    assert status["switch"] is True
    assert status["detection"] is True

    # A manual Guard click is not undone when someone comes home.
    assert http.post("/api/sentry", json={"on": True}).status_code == 200
    home = http.post("/api/presence", json={"home": True})
    assert home.status_code == 200
    assert home.json()["state"] == "home"
    status = http.get("/api/status").json()
    assert status["switch"] is True
    assert status["detection"] is True
