"""Detection off keeps the patrol and stops turns, sound, and HKSV."""

from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np

from reachy_homekit_camera.controller import GuardController, GuardSettings
from reachy_homekit_camera.guard import Schedule, Window
from reachy_homekit_camera.motion_detect import measure
from reachy_homekit_camera.patrol import Pose

NOW = datetime(2026, 6, 3, 12, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))


def guard(detection: bool) -> GuardController:
    schedule = Schedule("Europe/Amsterdam", (Window(frozenset(range(7)), 0, 24 * 60),))
    settings = GuardSettings(schedule=schedule, poses=[Pose(15, 2, None, 1.5, 3.0)], patrol_interval_s=0)
    controller = GuardController(settings)
    controller.detection_enabled = detection
    controller.prime(True)
    controller.set_switch(True)
    return controller


def test_detection_off_skips_turns_sounds_and_motion_but_patrols():
    controller = guard(False)
    decision = controller.tick(NOW, 5.0, motion_score=100, cx=-0.8, cy=0.0, speech=True, doa_rad=0.0)
    assert decision.guarding
    assert not decision.motion_rising
    assert not decision.motion_latched
    assert decision.head is not None
    assert decision.head.kind == "pose"
    assert decision.head.yaw_deg == 15


def test_detection_does_not_play_a_sound(tmp_path, monkeypatch):
    import threading

    monkeypatch.setenv("REACHY_WACHT_DATA", str(tmp_path))
    from reachy_homekit_camera.config import from_dict
    from reachy_homekit_camera.controller import Decision
    from reachy_homekit_camera.robot import MockRobot
    from reachy_homekit_camera.runtime import Runtime

    robot = MockRobot()
    runtime = Runtime(from_dict({}), robot, threading.Event(), "127.0.0.1")
    runtime._alert(
        0.0,
        None,
        Decision(
            guarding=True,
            schedule_open=True,
            wake=False,
            sleep=False,
            motion_latched=True,
            motion_rising=True,
            suppressed=False,
            visual=True,
            speech=False,
            masked=False,
            head=None,
        ),
    )
    assert robot.sounds == []


def test_detection_on_still_turns_toward_motion():
    controller = guard(True)
    controller.patrol.next_mono = 6.0
    decision = None
    for step in range(3):
        decision = controller.tick(NOW, 5.0 + step * 0.1, motion_score=100, cx=-0.8, cy=0.2)
    assert decision is not None
    assert decision.motion_rising
    assert decision.head is not None
    assert decision.head.kind == "pixel"


def test_measure_includes_score_centroid_bbox_and_region():
    previous = np.zeros((30, 40), dtype=np.int16)
    current = previous.copy()
    current[2:12, 2:10] = 180
    view = measure(previous, current, step=4, frame_height=120, frame_width=160)
    assert view.score > 0
    assert view.cx is not None and view.cx < -0.33
    assert view.bbox is not None
    assert view.bbox[2] > 0 and view.bbox[3] > 0
    assert view.region == "links-boven"
    assert view.uniform is False


def test_detection_saves_a_thumbnail(tmp_path, monkeypatch):
    import threading

    monkeypatch.setenv("REACHY_WACHT_DATA", str(tmp_path))
    from reachy_homekit_camera.config import from_dict
    from reachy_homekit_camera.robot import MockRobot
    from reachy_homekit_camera.runtime import Runtime

    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    frame[10:30, 5:20] = (20, 20, 200)
    path = runtime._save_event_jpeg(frame, [5, 10, 15, 20])
    assert path is not None
    saved = list((tmp_path / "events").glob("*.jpg"))
    assert len(saved) == 1
    assert saved[0].stat().st_size > 100
