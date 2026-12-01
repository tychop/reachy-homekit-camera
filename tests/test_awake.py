"""The app wakes at startup, even when Guard is off. Sleep is opt-in."""

import threading
import time

from reachy_homekit_camera.config import from_dict
from reachy_homekit_camera.frames import sleep_jpeg
from reachy_homekit_camera.robot import MockRobot
from reachy_homekit_camera.runtime import Runtime


def _runtime(tmp_path, monkeypatch, idle_sleep_s: float) -> tuple[Runtime, MockRobot]:
    monkeypatch.setenv("REACHY_WACHT_DATA", str(tmp_path))
    config = from_dict({})
    config.guard.idle_sleep_s = idle_sleep_s
    config.config_path = tmp_path / "config.yaml"
    robot = MockRobot(width=config.camera.width, height=config.camera.height)
    robot.sleep()
    runtime = Runtime(config, robot, threading.Event(), "127.0.0.1")
    runtime.controller.set_switch(False)
    return runtime, robot


def _wait_awake(robot: MockRobot) -> None:
    deadline = time.monotonic() + 2
    while not robot.awake and time.monotonic() < deadline:
        time.sleep(0.02)


def test_start_wakes_and_guard_off_does_not_sleep(tmp_path, monkeypatch):
    runtime, robot = _runtime(tmp_path, monkeypatch, idle_sleep_s=0)
    assert runtime.config.guard.idle_sleep_s == 0
    runtime.start_background()
    try:
        _wait_awake(robot)
        runtime._tick(1.0)
        runtime._tick(50.0)
        time.sleep(0.2)
        assert robot.awake
        assert "sleep" not in robot.events[robot.events.index("wake") + 1 :]
        assert runtime.decision_view["guarding"] is False
        assert runtime.latest_frame is not None
        assert not any(event.startswith("pose:") for event in robot.events)
    finally:
        runtime.stop.set()


def test_idle_timeout_sleeps_only_after_the_configured_gap(tmp_path, monkeypatch):
    runtime, robot = _runtime(tmp_path, monkeypatch, idle_sleep_s=10)
    runtime.controller.prime(True)
    runtime._asleep = False
    robot.wake()
    runtime._tick(0.0)
    assert robot.awake
    runtime._tick(9.0)
    time.sleep(0.2)
    assert robot.awake
    runtime._tick(10.0)
    deadline = time.monotonic() + 2
    while robot.awake and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not robot.awake
    jpeg = runtime.snapshot_jpeg()
    assert jpeg[:2] == b"\xff\xd8"
    assert jpeg == runtime._sleep_jpeg


def test_sleep_placeholder_is_a_real_jpeg():
    data = sleep_jpeg(320, 240)
    assert data[:2] == b"\xff\xd8"
    assert len(data) > 1000
