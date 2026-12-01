import math
from datetime import datetime
from zoneinfo import ZoneInfo

from reachy_homekit_camera.controller import GuardController, GuardSettings
from reachy_homekit_camera.guard import Schedule, Window
from reachy_homekit_camera.patrol import Pose

NOW = datetime(2026, 6, 3, 12, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))


def controller(**kwargs) -> GuardController:
    schedule = Schedule("Europe/Amsterdam", (Window(frozenset(range(7)), 0, 24 * 60),))
    settings = GuardSettings(schedule=schedule, poses=kwargs.pop("poses", []), patrol_interval_s=30, **kwargs)
    return GuardController(settings)


def test_wake_movement_masks_the_motion_that_would_otherwise_fire():
    guard = controller()
    guard.prime(robot_awake=False)
    guard.set_switch(True)
    decision = guard.tick(NOW, 0.0, motion_score=100, cx=0.9, cy=0.0)
    assert decision.guarding and decision.wake
    assert decision.masked and not decision.motion_rising
    assert decision.head is None


def test_motion_after_the_wake_mask_looks_and_then_suppresses_the_next_frame():
    guard = controller()
    guard.prime(robot_awake=True)
    guard.set_switch(True)
    first = None
    for step in range(3):
        first = guard.tick(NOW, 10.0 + step * 0.1, motion_score=100, cx=0.8, cy=0.2)
    assert first is not None
    assert first.motion_rising and first.head is not None and first.head.kind == "pixel"
    second = guard.tick(NOW, 10.3, motion_score=100, cx=0.8, cy=0.2)
    assert second.suppressed and not second.motion_rising
    assert second.motion_latched
    assert second.head is None


def test_sound_uses_the_doa_yaw_mapping_and_ignores_a_stale_angle():
    guard = controller()
    guard.prime(robot_awake=True)
    guard.set_switch(True)
    stale = guard.tick(NOW, 1.0, speech=False, doa_rad=0.0, motion_score=0)
    assert stale.head is None
    heard = None
    for step in range(4):
        heard = guard.tick(
            NOW,
            2.0 + step * 0.5,
            speech=True,
            doa_rad=0.0,
            motion_score=11,
            cx=0.0,
            cy=0.0,
            bbox=[0, 0, 640, 480],
        )
    assert heard is not None and heard.head is not None and heard.head.kind == "sound"
    assert heard.head.yaw_deg == 90
    assert heard.head.body_yaw_deg is None
    assert heard.head.doa_rad == 0.0
    assert not heard.motion_rising
    assert not heard.motion_latched
    assert heard.notify_why == "sound only"
    assert not heard.visual


def test_switch_off_keeps_guarding_while_the_schedule_is_open():
    guard = controller()
    guard.prime(robot_awake=True)
    guard.set_switch(True)
    assert guard.tick(NOW, 1.0, motion_score=0).guard_reason == "guard_switch"
    guard.set_switch(False)
    decision = guard.tick(NOW, 2.0, motion_score=100, cx=1, cy=0)
    assert decision.guarding and not decision.sleep
    assert decision.guard_reason == "schedule"
    assert decision.notify_why != "guard off"


def test_patrol_pose_is_masked_on_the_following_tick():
    guard = controller(poses=[Pose(20, 0, None, 1.0, 1.0)])
    guard.prime(robot_awake=True)
    guard.set_switch(True)
    first = guard.tick(NOW, 5.0, motion_score=0)
    assert first.head is not None and first.head.kind == "pose"
    assert first.head.yaw_deg == 20
    second = guard.tick(NOW, 5.2, motion_score=100, cx=0.9, cy=0)
    assert second.suppressed and not second.motion_rising


def test_front_sound_inside_the_deadzone_does_not_move():
    guard = controller()
    guard.prime(True)
    guard.set_switch(True)
    short = guard.tick(NOW, 3.0, speech=True, doa_rad=math.pi / 2, motion_score=0)
    assert short.head is None
    assert not short.motion_rising
    decision = None
    for step in range(4):
        decision = guard.tick(NOW, 3.0 + step * 0.5, speech=True, doa_rad=math.pi / 2, motion_score=0)
    assert decision is not None and not decision.motion_rising
    assert decision.notify_why == "sound only"
    assert decision.head is not None and decision.head.kind == "sound"
    assert decision.head.yaw_deg == 0.0
