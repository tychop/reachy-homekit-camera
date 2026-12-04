from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from reachy_sentry.aiming import SoundHabituation
from reachy_sentry.config import ConfigError, from_dict, to_dict
from reachy_sentry.controller import SentryController, SentrySettings
from reachy_sentry.sentry import Schedule, Window
from reachy_sentry.patrol import Patrol
from reachy_sentry.persons import (
    INPUT_SIZE,
    PersonBox,
    Sighting,
    _grids,
    decode,
    output_rows,
    preprocess,
    resize_model,
)
from reachy_sentry.scan import ScanConfig, move_duration, scan_poses, scan_stops
from reachy_sentry.tracking import PersonTracker, TrackConfig, split_yaw

NOW = datetime(2026, 6, 3, 12, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
CLOSED = Schedule("Europe/Amsterdam", ())


def sighting(cx: float, cy: float, captured: float) -> Sighting:
    return Sighting(PersonBox(100, 50, 80, 200, 0.9), cx, cy, captured, 1)


def guard(switch: bool = True, **kwargs) -> SentryController:
    scan = ScanConfig()
    settings = SentrySettings(
        schedule=CLOSED,
        poses=scan_poses(scan),
        patrol_interval_s=0.0,
        scan=scan,
        track=TrackConfig(),
        **kwargs,
    )
    controller = SentryController(settings)
    controller.prime(robot_awake=True)
    controller.set_switch(switch)
    return controller


# --- scanning -------------------------------------------------------------


def test_scan_covers_the_full_range_and_comes_back():
    config = ScanConfig()
    assert (config.yaw_min_deg, config.yaw_max_deg, config.body_limit_deg) == (-90, 90, 90)
    assert scan_stops(config) == [-90, -60, -30, 0, 30, 60, 90]
    poses = scan_poses(config)
    yaws = [pose.yaw_deg for pose in poses]
    assert yaws == [-90, -60, -30, 0, 30, 60, 90, 60, 30, 0, -30, -60]
    assert {pose.pitch_deg for pose in poses} == {0.0, 8.0, -4.0}
    assert all(pose.hold_s == 3.0 for pose in poses)
    # 30° at 30°/s is 1 s; the body turns with the head, inside its limit.
    assert poses[1].duration_s == pytest.approx(1.0)
    assert poses[-1].body_yaw_deg == -60 and poses[0].body_yaw_deg == -90
    assert max(abs(pose.body_yaw_deg) for pose in poses) <= 90


def test_a_long_turn_is_slowed_down_to_the_scan_speed():
    config = ScanConfig(speed_deg_s=30)
    assert move_duration(100.0, -20.0, config, 1.0) == pytest.approx(4.0)
    assert move_duration(0.0, 10.0, config, 1.0) == 1.0
    assert move_duration(None, 10.0, config, 0.2) == config.min_move_s


def test_resume_continues_from_the_nearest_stop():
    patrol = Patrol(scan_poses(ScanConfig()), 0.0)
    patrol.next_mono = 99.0
    patrol.resume_near(10.0, 70.0)
    pose = patrol.due(10.0)
    assert pose is not None and pose.yaw_deg == 60
    assert patrol.due(10.1) is None


def test_scan_moves_on_after_each_dwell_instead_of_staying():
    controller = guard()
    yaws = []
    mono = 0.0
    while mono < 60.0:
        decision = controller.tick(NOW, mono, head_yaw=yaws[-1] if yaws else 0.0)
        if decision.head is not None:
            assert decision.head.kind == "pose"
            yaws.append(decision.head.yaw_deg)
        mono += 0.125
    assert len(yaws) >= 10
    assert min(yaws) <= -60 and max(yaws) >= 60 and -91 < min(yaws) and max(yaws) < 91


# --- tracking --------------------------------------------------------------


def test_tracker_ignores_frames_taken_during_a_move_and_reports_lost_once():
    tracker = PersonTracker(TrackConfig(lost_s=2.0))
    fresh, acquired, lost = tracker.update(1.0, sighting(0.5, 0, 0.9), 0.9, settled_mono=1.5)
    assert fresh is None and not acquired
    fresh, acquired, lost = tracker.update(2.0, sighting(0.5, 0, 1.6), 1.6, settled_mono=1.5)
    assert fresh is not None and acquired and not lost
    fresh, acquired, _ = tracker.update(2.1, sighting(0.5, 0, 1.6), 1.6, settled_mono=1.5)
    assert fresh is None and not acquired  # the same frame is used once
    assert tracker.tracking(3.9)
    _, _, lost = tracker.update(4.1, None, 4.0, settled_mono=1.5)
    assert lost
    _, _, lost = tracker.update(4.2, None, 4.1, settled_mono=1.5)
    assert not lost


def test_person_is_one_detection_event_turns_with_a_wiggle_and_then_follows_quietly():
    controller = guard()
    first = controller.tick(NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0)
    assert first.person and first.person_acquired and first.motion_rising and first.motion_latched
    assert first.notify_why == "person"
    assert first.head is not None and first.head.kind == "track" and first.head.wiggle
    assert first.head.yaw_deg < 0  # right in the image is negative yaw
    # While the move runs, nothing new happens.
    during = controller.tick(NOW, 10.5, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=-10)
    assert during.head is None and during.tracking and not during.motion_rising
    # A still frame after the move: a correction without the wiggle, and no second event.
    later = controller.tick(NOW, 13.0, person=sighting(0.3, 0.0, 12.9), person_analysed_mono=12.9, head_yaw=-10)
    assert later.head is not None and later.head.kind == "track" and not later.head.wiggle
    assert not later.motion_rising and later.motion_latched
    # Centered: no move, and the scan does not take over.
    centered = controller.tick(NOW, 15.0, person=sighting(0.05, 0.0, 14.9), person_analysed_mono=14.9, head_yaw=-20)
    assert centered.head is None and centered.tracking


def test_scanning_resumes_after_the_person_is_gone():
    controller = guard()
    controller.tick(NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0)
    mono = 12.0
    heads = []
    while mono < 20.0:
        decision = controller.tick(NOW, mono, person=None, person_analysed_mono=mono - 0.1, head_yaw=-25.0)
        if decision.head is not None:
            heads.append((mono, decision.head.kind, decision.head.yaw_deg))
        mono += 0.25
    assert heads and heads[0][1] == "pose"
    assert heads[0][0] >= 14.0  # only after lost_s (4 s) without a sighting
    assert heads[0][2] == -30  # the stop nearest to where the head was


def test_finding_the_same_person_back_soon_follows_without_a_new_event():
    controller = guard()
    first = controller.tick(NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0)
    assert first.motion_rising
    for step in range(40):  # lost after lost_s
        controller.tick(NOW, 11.0 + step * 0.25, person=None, person_analysed_mono=10.9 + step * 0.25, head_yaw=0.0)
    assert not controller.tracker.tracking(21.0)
    again = controller.tick(NOW, 30.0, person=sighting(0.6, 0.0, 29.9), person_analysed_mono=29.9, head_yaw=0.0)
    assert again.person_acquired and again.head is not None and again.head.kind == "track"
    assert not again.motion_rising  # within track.repeat_s (60 s) of the last person event
    for step in range(40):
        controller.tick(NOW, 31.0 + step * 0.25, person=None, person_analysed_mono=30.9 + step * 0.25, head_yaw=0.0)
    late = controller.tick(NOW, 100.0, person=sighting(0.6, 0.0, 99.9), person_analysed_mono=99.9, head_yaw=0.0)
    assert late.person_acquired and late.motion_rising


def test_motion_stays_on_for_a_visit_and_is_not_a_burst_of_short_pulses():
    controller = guard()
    latched = []
    mono = 10.0
    first = controller.tick(NOW, mono, person=sighting(0.0, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0)
    assert first.motion_rising
    latched.append(first.motion_latched)
    # The detector drops the person for a few seconds, then finds them again: still one visit.
    for step in range(1, 120):
        mono = 10.0 + step * 0.25
        seen = step < 8 or step > 20  # gap of about 3 s
        person = sighting(0.0, 0.0, mono - 0.1) if seen else None
        decision = controller.tick(NOW, mono, person=person, person_analysed_mono=mono - 0.1, head_yaw=0.0)
        assert not decision.motion_rising
        latched.append(decision.motion_latched)
    assert all(latched[:100])  # no false pulse in between
    # After the visit the motion falls back once the hold has passed.
    for step in range(200):
        mono += 0.25
        decision = controller.tick(NOW, mono, person=None, person_analysed_mono=mono - 0.1, head_yaw=0.0)
    assert not decision.motion_latched


def test_an_open_window_tracks_a_person_with_the_switch_off():
    from reachy_sentry.patterns import builtin_patterns

    window = Window(frozenset({NOW.weekday()}), 0, 24 * 60, pattern="pet")
    schedule = Schedule("Europe/Amsterdam", (window,))
    settings = SentrySettings(schedule=schedule, track=TrackConfig())
    controller = SentryController(settings)
    controller.prime(robot_awake=True)
    controller.set_switch(False)
    controller.detection_enabled = True
    controller.use_pattern(builtin_patterns()["pet"])
    decision = controller.tick(
        NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0
    )
    assert decision.sentry and not controller.switch_on
    assert decision.tracking
    assert decision.head is not None and decision.head.kind == "track"


def test_switch_off_and_no_window_does_not_follow_a_person():
    from reachy_sentry.patterns import builtin_patterns

    settings = SentrySettings(schedule=CLOSED, track=TrackConfig())
    controller = SentryController(settings)
    controller.prime(robot_awake=True)
    controller.set_switch(False)
    controller.detection_enabled = True
    controller.use_pattern(builtin_patterns()["pet"])
    decision = controller.tick(
        NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0
    )
    assert not decision.sentry
    assert not decision.tracking
    assert decision.head is None or decision.head.kind != "track"


def test_person_does_not_notify_when_guard_is_off_and_the_schedule_is_closed():
    controller = guard(switch=False)
    decision = controller.tick(NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0)
    assert not decision.motion_latched and not decision.person and decision.head is None


def test_detection_off_ignores_people():
    controller = guard()
    controller.detection_enabled = False
    decision = controller.tick(NOW, 10.0, person=sighting(0.6, 0.0, 9.9), person_analysed_mono=9.9, head_yaw=0.0)
    assert not decision.motion_latched and (decision.head is None or decision.head.kind == "pose")


def test_split_yaw_moves_the_body_only_for_big_turns():
    scan = ScanConfig(body_follow_deg=30, body_limit_deg=90, yaw_min_deg=-90, yaw_max_deg=90)
    assert split_yaw(20.0, 0.0, scan) == (20.0, None)
    assert split_yaw(70.0, 0.0, scan) == (70.0, 70.0)
    assert split_yaw(200.0, 0.0, scan) == (90.0, 90.0)


# --- sound -----------------------------------------------------------------


def test_a_sound_that_keeps_coming_from_one_direction_stops_turning_the_head():
    habit = SoundHabituation(limit=3, window_s=180, spread_deg=20)
    assert [habit.repeated(t, 35.0 + t % 5) for t in (0, 10, 20)] == [False, False, False]
    assert habit.repeated(30, 40.0)
    assert not habit.repeated(31, -60.0)  # another direction still counts
    assert not habit.repeated(400, 35.0)  # forgotten after the window


# --- person model ------------------------------------------------------------


def test_decode_finds_the_person_in_a_synthetic_yolox_output():
    rows = output_rows(INPUT_SIZE)
    output = np.zeros((1, rows, 85), dtype=np.float32)
    grid, stride = _grids(INPUT_SIZE)
    index = int(np.where((stride[:, 0] == 32) & (grid[:, 0] == 4) & (grid[:, 1] == 6))[0][0])
    output[0, index, :4] = [0.5, 0.5, np.log(2.0), np.log(5.0)]  # 64×160 px box centered at (144, 208)
    output[0, index, 4] = 0.95
    output[0, index, 5] = 0.9
    other = index + 1
    output[0, other, 4] = 0.9
    output[0, other, 6] = 0.9  # a bicycle, ignored
    boxes = decode(output, ratio=0.5, score_threshold=0.5)
    assert len(boxes) == 1
    box = boxes[0]
    assert (box.x, box.y, box.w, box.h) == pytest.approx((224, 256, 128, 320))
    cx, cy = box.aim(640, 960)
    assert -1 < cx < 1 and -1 < cy < 1


def test_preprocess_letterboxes_into_a_square():
    frame = np.full((480, 640, 3), 200, dtype=np.uint8)
    tensor, ratio = preprocess(frame, 320)
    assert tensor.shape == (1, 3, 320, 320) and ratio == 0.5
    assert tensor[0, 0, 0, 0] == 200 and tensor[0, 0, -1, 0] == 114


def test_resize_model_rewrites_only_the_shape_bytes():
    def dims(*values):
        out = b""
        for value in values:
            varint = bytearray()
            while True:
                byte, value = value & 0x7F, value >> 7
                varint.append(byte | (0x80 if value else 0))
                if not value:
                    break
            out += b"\x0a" + bytes([1 + len(varint)]) + b"\x08" + bytes(varint)
        return out

    fake = b"head" + dims(416, 416) + b"middle" + dims(3549, 85) + b"tail"
    resized = resize_model(fake, 320)
    assert len(resized) == len(fake)
    assert resized == b"head" + dims(320, 320) + b"middle" + dims(2100, 85) + b"tail"
    with pytest.raises(ValueError):
        resize_model(fake, 300)
    with pytest.raises(ValueError):
        resize_model(b"nothing", 320)


# --- config --------------------------------------------------------------------


def test_scan_person_and_track_settings_round_trip_and_are_clamped():
    config = from_dict(
        {
            "scan": {"yaw_min_deg": -200, "yaw_max_deg": 90, "dwell_s": 5, "pitches_deg": [0, 30]},
            "person": {"input_size": 256, "track_interval_s": 0.6},
            "track": {"lost_s": 6},
        }
    )
    assert config.scan.yaw_min_deg == -150 and config.scan.yaw_max_deg == 90
    assert config.scan.pitches_deg == (0.0, 15.0)
    assert config.person.input_size == 256 and config.track.lost_s == 6
    again = from_dict(to_dict(config))
    assert again.scan == config.scan and again.person == config.person and again.track == config.track
    with pytest.raises(ConfigError):
        from_dict({"person": {"input_size": 300}})


def test_track_correction_moves_without_wiggle_and_acquisition_wiggles(tmp_path, monkeypatch):
    import threading
    import time

    from reachy_sentry.controller import HeadCommand
    from reachy_sentry.robot import MockRobot
    from reachy_sentry.runtime import Runtime

    monkeypatch.setenv("REACHY_SENTRY_DATA", str(tmp_path))
    robot = MockRobot()
    robot.yaw_deg = 10
    runtime = Runtime(from_dict({}), robot, threading.Event(), "127.0.0.1")
    assert runtime.persons is None  # never on the mock

    def run(command):
        robot.events.clear()
        runtime._look(command)
        deadline = time.monotonic() + 2
        while runtime.mover.busy and time.monotonic() < deadline:
            time.sleep(0.01)

    run(HeadCommand(kind="track", duration_s=0.7, yaw_deg=-8, pitch_deg=2))
    assert robot.yaw_deg == 2 and "antennas" not in robot.events
    run(HeadCommand(kind="track", duration_s=0.7, yaw_deg=-8, pitch_deg=2, wiggle=True))
    assert "antennas" in robot.events and robot.sounds == []
    command = [item for item in runtime.motion.tail(10) if item["kind"] == "command"][-1]
    assert command["source"] == "track" and command["duration_s"] == 0.7
