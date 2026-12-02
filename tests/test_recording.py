"""Recording encode at the selected size, the test trigger, and HDS logging."""

from __future__ import annotations

import shutil
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from reachy_homekit_camera.encoder import ffmpeg_video_command
from reachy_homekit_camera.fmp4 import build_init_segment, describe_segment
from reachy_homekit_camera.homekit_access import AccessLog
from reachy_homekit_camera.recording import FrameRing, RecordingSession, selected_video


def test_ffmpeg_command_scales_to_the_selected_size():
    cmd = ffmpeg_video_command(640, 480, 8, 1920, 1080, 15, 700, 60, profile="high", level="4.0")
    assert "scale=1920:1080:flags=fast_bilinear,fps=15" in cmd
    assert "keyint=60:min-keyint=60:scenecut=0" in cmd
    assert cmd[cmd.index("-profile:v") + 1] == "high"
    assert cmd[cmd.index("-level") + 1] == "4.0"
    # The live command must not appear: no scale when input already matches.
    same = ffmpeg_video_command(640, 480, 8, 640, 480, 8, 700, 16)
    assert all(not str(part).startswith("scale=") for part in same)


def test_selected_video_reads_the_hub_choice_and_raises_level_for_1080p():
    configuration = SimpleNamespace(
        recording=SimpleNamespace(media_containers=[SimpleNamespace(fragment_length_ms=4000)]),
        video=SimpleNamespace(
            profile=2,
            level=0,  # 3.1 would be illegal at 1080p
            bitrate_kbps=700,
            iframe_interval_ms=4000,
            attributes=[SimpleNamespace(width=1920, height=1080, frame_rate=15)],
        ),
    )
    target = selected_video(configuration)
    assert target is not None
    assert (target.width, target.height, target.fps) == (1920, 1080, 15)
    assert target.profile == "high" and target.level == "4.0"
    assert target.fragment_s == 4.0


def test_describe_segment_reads_ftyp_moov_and_track_size():
    init = build_init_segment(b"\x67\x42\x00\x1e\xab", b"\x68\xce\x06", 1920, 1080)
    info = describe_segment(init)
    assert info["boxes"].startswith("ftyp,moov")
    assert info["width"] == 1920 and info["height"] == 1080


def test_frame_ring_keeps_a_prebuffer_and_fans_out():
    ring = FrameRing(1.0, 8)
    seen = []
    ring.listen(seen.append)
    for index in range(12):
        ring.push(np.full((4, 4, 3), index, dtype=np.uint8))
    assert len(ring) == ring._frames.maxlen
    assert len(seen) == 12
    ring.unlisten(seen.append)
    ring.push(np.zeros((4, 4, 3), dtype=np.uint8))
    assert len(seen) == 12


def test_hds_events_are_kept_on_the_access_log():
    log = AccessLog()
    log.note_hds(
        "open",
        stream_id=1,
        type="ipcamera.recording",
        target="controller",
    )
    log.note_hds(
        "data",
        stream_id=1,
        data_type="mediaInitialization",
        data_total_size=80,
        boxes="ftyp,moov",
        width=1920,
        height=1080,
    )
    log.note_hds("close", stream_id=1, reason="NORMAL", reason_code=0, by="hub")
    body = log.as_dict()
    events = [item["event"] for item in body["hds"]]
    assert events == ["open", "data", "close"]
    assert body["hds"][-1]["reason"] == "NORMAL"


def test_test_recording_pushes_motion_and_leaves_the_switches(tmp_path, monkeypatch):
    from reachy_homekit_camera.config import from_dict
    from reachy_homekit_camera.robot import MockRobot
    from reachy_homekit_camera.runtime import Runtime

    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    config = from_dict({})
    config.config_path = tmp_path / "config.yaml"
    robot = MockRobot(width=config.camera.width, height=config.camera.height)
    runtime = Runtime(config, robot, threading.Event(), "127.0.0.1")
    runtime.controller.set_switch(False)
    pushed = []

    class _Camera:
        def publish_motion(self, detected):
            pushed.append(bool(detected))

    runtime.camera = _Camera()
    guard = runtime.switch_on
    detection = runtime.detection_on
    result = runtime.start_test_recording(0.25)
    assert result["ok"] is True and result["seconds"] == 0.25
    assert pushed == [True]
    assert runtime.test_recording_active()
    assert runtime.switch_on == guard and runtime.detection_on == detection
    time.sleep(0.3)
    runtime._tick(time.monotonic())
    assert not runtime.test_recording_active()
    assert pushed[-1] is False
    assert runtime.switch_on == guard and runtime.detection_on == detection


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_recording_session_init_segment_matches_the_selected_size():
    ring = FrameRing(1.0, 8)
    for _ in range(16):
        ring.push(np.zeros((480, 640, 3), dtype=np.uint8))
    target = selected_video(
        SimpleNamespace(
            recording=SimpleNamespace(media_containers=[SimpleNamespace(fragment_length_ms=4000)]),
            video=SimpleNamespace(
                profile=0,
                level=2,
                bitrate_kbps=400,
                iframe_interval_ms=4000,
                attributes=[SimpleNamespace(width=1280, height=720, frame_rate=15)],
            ),
        )
    )
    session = RecordingSession(
        frame_ring=ring,
        source_width=640,
        source_height=480,
        source_fps=8,
        target=target,
        audio=False,
        prebuffer_s=4.0,
    )
    assert session.start()
    try:
        init = None
        for _ in range(50):
            init, preroll, subscription = session.subscribe()
            if init:
                session.unsubscribe(subscription)
                break
            session.unsubscribe(subscription)
            time.sleep(0.1)
        assert init, "ffmpeg did not produce an initialization segment"
        info = describe_segment(init)
        assert info["boxes"].startswith("ftyp,moov")
        assert info["width"] == 1280 and info["height"] == 720
    finally:
        session.close()
