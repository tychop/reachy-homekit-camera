"""wake_up() without torque only plays the sound. Enable the motors first."""

from reachy_homekit_camera import robot as robot_mod
from reachy_homekit_camera.robot import SdkRobot


class _Mini:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def enable_motors(self) -> None:
        self.calls.append("enable_motors")

    def wake_up(self) -> None:
        self.calls.append("wake_up")


def test_wake_enables_torque_before_the_sound(monkeypatch):
    posted: list[str] = []
    monkeypatch.setattr(robot_mod, "post_json", lambda url, payload, timeout=2.0: posted.append(url) or True)
    monkeypatch.setattr(robot_mod, "read_motor_mode", lambda base: "enabled")
    mini = _Mini()
    SdkRobot(mini, "http://127.0.0.1:8000").wake()
    assert posted == ["http://127.0.0.1:8000/api/motors/set_mode/enabled"]
    assert mini.calls == ["enable_motors", "wake_up"]


def test_wake_still_calls_the_sdk_if_rest_fails(monkeypatch):
    monkeypatch.setattr(robot_mod, "post_json", lambda url, payload, timeout=2.0: False)
    monkeypatch.setattr(robot_mod, "read_motor_mode", lambda base: "disabled")
    mini = _Mini()
    SdkRobot(mini, "http://reachy-mini.local:8000").wake()
    assert mini.calls == ["enable_motors", "wake_up"]


def test_read_motor_mode_prefers_the_motors_route(monkeypatch):
    def fake(url, timeout=0.8):
        if url.endswith("/api/motors/status"):
            return {"mode": "enabled"}
        raise AssertionError(url)

    monkeypatch.setattr(robot_mod, "read_json", fake)
    assert robot_mod.read_motor_mode("http://127.0.0.1:8000") == "enabled"
    assert robot_mod.read_awake("http://127.0.0.1:8000") is True
