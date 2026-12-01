"""Gates and absolute look angles for 0.1.6."""

import math
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np

from reachy_homekit_camera.aiming import (
    HEAD_YAW_LIMIT_DEG,
    PITCH_MAX_DEG,
    PITCH_MIN_DEG,
    SoundTurnGate,
    absolute_look,
    whole_frame,
)
from reachy_homekit_camera.controller import GuardController, GuardSettings, HeadCommand
from reachy_homekit_camera.guard import Schedule, Window
from reachy_homekit_camera.motion_detect import measure
from reachy_homekit_camera.patrol import Pose

NOW = datetime(2026, 6, 3, 12, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))


def test_absolute_look_adds_the_offset_and_clamps():
    yaw, pitch = absolute_look(20, 12, 30, 10)
    assert yaw == HEAD_YAW_LIMIT_DEG
    assert pitch == PITCH_MAX_DEG
    yaw, pitch = absolute_look(-20, -5, -30, -10)
    assert yaw == -HEAD_YAW_LIMIT_DEG
    assert pitch == PITCH_MIN_DEG
    assert absolute_look(10, 0, -4, 2) == (6, 2)


def test_whole_frame_and_uniform_change_are_not_a_blob():
    assert whole_frame([0, 0, 640, 480], 640, 480)
    assert not whole_frame([10, 10, 40, 80], 640, 480)
    previous = np.zeros((30, 40), dtype=np.int16)
    current = previous + 80
    view = measure(previous, current, step=4, frame_height=120, frame_width=160)
    assert view.uniform
    assert view.bbox is not None
    assert view.bbox[2] * view.bbox[3] > 0.6 * 120 * 160


def test_sound_needs_a_sustained_direction_then_cools_down():
    gate = SoundTurnGate()
    assert gate.consider(0.0, True, 0.0, moving=False) is None
    assert gate.consider(0.2, False, 0.0, moving=False) is None
    heard = None
    for step in range(4):
        heard = gate.consider(1.0 + step * 0.5, True, 0.0, moving=False)
    assert heard == 90
    gate.note_turn(2.5)
    assert gate.consider(3.0, True, 0.0, moving=False) is None
    assert gate.consider(4.0, True, 0.0, moving=True) is None
    again = None
    for step in range(4):
        again = gate.consider(13.0 + step * 0.5, True, 0.0, moving=False)
    assert again == 90


def test_wandering_doa_does_not_turn():
    gate = SoundTurnGate()
    heard = None
    for step in range(4):
        angle = 0.0 if step % 2 == 0 else math.pi
        heard = gate.consider(step * 0.5, True, angle, moving=False)
    assert heard is None


def _guard() -> GuardController:
    schedule = Schedule("Europe/Amsterdam", (Window(frozenset(range(7)), 0, 24 * 60),))
    settings = GuardSettings(
        schedule=schedule,
        poses=[Pose(15, 2, None, 1.0, 1.0)],
        patrol_interval_s=0,
    )
    guard = GuardController(settings)
    guard.prime(True)
    guard.set_switch(True)
    return guard


def test_full_frame_motion_is_ignored_and_a_blob_returns_to_patrol():
    guard = _guard()
    for step in range(4):
        decision = guard.tick(
            NOW,
            5.0 + step * 0.1,
            motion_score=11,
            cx=0.0,
            cy=0.0,
            bbox=[0, 0, 640, 480],
        )
    assert not decision.motion_rising
    assert decision.head is None or decision.head.kind != "pixel"

    guard = _guard()
    guard.patrol.next_mono = 6.0
    for step in range(3):
        decision = guard.tick(NOW, 5.0 + step * 0.1, motion_score=100, cx=-0.8, cy=0.2, bbox=[10, 20, 40, 50])
    assert decision.head is not None and decision.head.kind == "pixel"
    held = guard.tick(NOW, 8.0, motion_score=0)
    assert held.head is None
    resumed = guard.tick(NOW, 9.5, motion_score=0)
    assert resumed.head is not None and resumed.head.kind == "pose"
    assert resumed.head.yaw_deg == 15


def test_either_switch_or_schedule_raises_motion_and_neither_does_not():
    closed = Schedule("Europe/Amsterdam", (Window(frozenset({0}), 0, 60),))
    by_switch = GuardController(GuardSettings(schedule=closed, poses=[], patrol_interval_s=30))
    by_switch.prime(True)
    by_switch.set_switch(True)
    by_switch.patrol.next_mono = 20
    decision = None
    for step in range(3):
        decision = by_switch.tick(NOW, 5.0 + step * 0.1, motion_score=100, cx=-0.8, cy=0.2, bbox=[10, 20, 40, 50])
    assert decision is not None
    assert decision.guarding and decision.guard_reason == "guard_switch"
    assert decision.motion_rising
    assert decision.notify_why == "local motion"

    quiet = GuardController(GuardSettings(schedule=closed, poses=[], patrol_interval_s=30))
    quiet.prime(True)
    for step in range(3):
        decision = quiet.tick(NOW, 5.0 + step * 0.1, motion_score=100, cx=-0.8, cy=0.2, bbox=[10, 20, 40, 50])
    assert decision is not None
    assert not decision.guarding
    assert decision.guard_reason is None
    assert not decision.motion_rising
    assert decision.notify_why == "guard off and outside the schedule"

    wednesday = Schedule("Europe/Amsterdam", (Window(frozenset({2}), 9 * 60, 17 * 60),))
    by_schedule = GuardController(GuardSettings(schedule=wednesday, poses=[], patrol_interval_s=30))
    by_schedule.prime(True)
    by_schedule.patrol.next_mono = 20
    for step in range(3):
        decision = by_schedule.tick(NOW, 5.0 + step * 0.1, motion_score=100, cx=-0.8, cy=0.2, bbox=[10, 20, 40, 50])
    assert decision is not None
    assert decision.guard_reason == "schedule"
    assert decision.motion_rising


def test_late_goto_tick_does_not_abort_the_antenna_wiggle(monkeypatch):
    monkeypatch.setattr("reachy_homekit_camera.robot._head_pose", lambda yaw, pitch: "pose")
    from reachy_homekit_camera.robot import SdkRobot

    class Mini:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def goto_target(self, **kwargs):
            self.calls.append("head" if kwargs.get("head") is not None else "antennas")
            if kwargs.get("head") is not None:
                raise Exception("Task failed with error: time value is out of range [0,1]")

    recorded = []
    robot = SdkRobot(Mini(), "http://127.0.0.1:9")
    robot.motion_trace = lambda record, summary=None: recorded.append(record)
    robot.goto_pose(10, 0, None, 1.0)
    robot.wiggle_antennas()
    assert recorded and recorded[0]["kind"] == "goto" and recorded[0]["recovered"] is True
    assert robot.mini.calls.count("antennas") == 2


def test_detection_turn_is_absolute_and_wiggles_without_sound(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    from reachy_homekit_camera.config import from_dict
    from reachy_homekit_camera.robot import MockRobot
    from reachy_homekit_camera.runtime import Runtime

    robot = MockRobot()
    robot.yaw_deg = 20
    robot.pitch_deg = 12
    runtime = Runtime(from_dict({}), robot, threading.Event(), "127.0.0.1")
    runtime._look(HeadCommand(kind="pixel", duration_s=1.0, yaw_deg=30, pitch_deg=10, u=400, v=300))
    deadline = time.monotonic() + 2
    while runtime.mover.busy and time.monotonic() < deadline:
        time.sleep(0.01)
    # The world yaw may now leave the old ±35° head clamp: the body follows past 30° of offset.
    assert robot.yaw_deg == 50
    assert robot.pitch_deg == 15
    assert "antennas" in robot.events
    assert robot.sounds == []
    command = next(item for item in runtime.motion.tail(10) if item["kind"] == "command")
    assert command["method"] == "minjerk"
    assert command["yaw_deg"] == 50
    assert command["offset_yaw_deg"] == 30
    assert command["current_yaw_deg"] == 20
    assert command["body_yaw_deg"] == 50

    robot.yaw_deg = 20
    runtime._look(HeadCommand(kind="pose", duration_s=1.2, yaw_deg=-25, pitch_deg=6))
    deadline = time.monotonic() + 2
    while runtime.mover.busy and time.monotonic() < deadline:
        time.sleep(0.01)
    assert robot.yaw_deg == -25
    assert robot.sounds == []
