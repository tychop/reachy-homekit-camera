"""Instrumentation. The patrol itself stays the one from 0.1.2."""

import json
import math

import numpy as np

from reachy_homekit_camera.controller import HeadCommand
from reachy_homekit_camera.motionlog import MotionLog, rpy_deg_from_matrix
from reachy_homekit_camera.robot import SdkRobot


def _rotation(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """R = Rx(roll) @ Ry(pitch) @ Rz(yaw), the same order as scipy euler xyz."""

    def axis(name: str, angle: float) -> np.ndarray:
        c, s = math.cos(angle), math.sin(angle)
        if name == "x":
            return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=float)
        if name == "y":
            return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=float)
        return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=float)

    return axis("x", roll) @ axis("y", pitch) @ axis("z", yaw)


def test_rpy_roundtrip_matches_command_degrees():
    matrix = np.eye(4)
    matrix[:3, :3] = _rotation(math.radians(3), math.radians(-6), math.radians(25))
    roll, pitch, yaw = rpy_deg_from_matrix(matrix)
    assert roll == pytest_approx(3)
    assert pitch == pytest_approx(-6)
    assert yaw == pytest_approx(25)


def pytest_approx(value: float):
    import pytest

    return pytest.approx(value, abs=1e-6)


def test_log_rotates_under_the_cap_and_keeps_the_newest(tmp_path):
    log = MotionLog(tmp_path / "motion.jsonl", max_bytes=4096)
    for index in range(120):
        log.write({"kind": "pose", "i": index, "yaw_deg": index})
    assert log.path.stat().st_size <= 4096
    entries = log.tail(200)
    assert entries[-1]["i"] == 119
    assert entries[0]["i"] > 0


def test_command_is_logged_and_patrol_behaviour_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_WACHT_DATA", str(tmp_path))
    from reachy_homekit_camera.config import from_dict
    from reachy_homekit_camera.robot import MockRobot
    from reachy_homekit_camera.runtime import Runtime
    import threading

    config = from_dict({})
    robot = MockRobot()
    runtime = Runtime(config, robot, threading.Event(), "127.0.0.1")
    runtime._look(HeadCommand(kind="pose", duration_s=1.2, yaw_deg=25, pitch_deg=6, body_yaw_deg=None))
    assert robot.sounds == []
    entries = runtime.motion.tail(20)
    command = next(item for item in entries if item["kind"] == "command")
    assert command["source"] == "patrol"
    assert command["yaw_deg"] == 25
    assert command["pitch_deg"] == 6
    assert command["body_yaw_deg"] is None
    assert command["antennas_deg"] is None
    assert command["method"] == "minjerk"
    assert command["duration_s"] == 1.2


def test_sample_pose_reports_head_rpy_and_body_joint():
    class Mini:
        def get_current_head_pose(self):
            matrix = np.eye(4)
            matrix[:3, :3] = _rotation(0.0, math.radians(4), math.radians(-12))
            return matrix

        def get_current_joint_positions(self):
            return [math.radians(30), 0, 0, 0, 0, 0, 0], [0.1, -0.1]

    sample = SdkRobot(Mini(), "http://127.0.0.1:9").sample_pose()
    assert sample is not None
    assert sample["yaw_deg"] == pytest_approx(-12)
    assert sample["pitch_deg"] == pytest_approx(4)
    assert sample["body_yaw_deg"] == pytest_approx(30)


def test_ik_exception_is_logged(monkeypatch):
    monkeypatch.setattr("reachy_homekit_camera.robot._head_pose", lambda yaw, pitch: None)

    class Mini:
        def goto_target(self, **kwargs):
            raise RuntimeError("IK error: Collision detected or head pose not achievable!")

    recorded = []

    class Logger:
        def note(self, record, summary=None):
            recorded.append(record)

    robot = SdkRobot(Mini(), "http://127.0.0.1:9")
    robot.motion_trace = Logger().note
    try:
        robot.goto_pose(40, -20, 0, 1.0)
    except RuntimeError:
        pass
    assert recorded and recorded[0]["kind"] == "ik"
    assert "Collision" in recorded[0]["error"]


def test_motion_log_endpoint(tmp_path, monkeypatch):
    pytest = __import__("pytest")
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from reachy_homekit_camera.config import from_dict
    from reachy_homekit_camera.robot import MockRobot
    from reachy_homekit_camera.runtime import Runtime
    from reachy_homekit_camera.web import mount_fastapi
    import threading

    monkeypatch.setenv("REACHY_WACHT_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    for index in range(3):
        runtime.motion.write({"kind": "pose", "i": index})
    app = FastAPI()
    mount_fastapi(app, {"runtime": runtime})
    http = TestClient(app)
    response = http.get("/api/motion-log?n=2")
    assert response.status_code == 200, response.text
    entries = response.json()["entries"]
    assert [item["i"] for item in entries] == [1, 2]
    assert json.loads(json.dumps(entries))
