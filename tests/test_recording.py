"""Recording encode at the selected size, the test trigger, and HDS logging."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from reachy_homekit_camera.audio import wrap_adts, AdtsParser
from reachy_homekit_camera.encoder import ffmpeg_video_command
from reachy_homekit_camera.recording import (
    FrameRing,
    RecordingSession,
    ffmpeg_fmp4_command,
    preroll_audio_frames,
    selected_audio,
    selected_video,
    wrap_low_priority,
)
from reachy_homekit_camera.fmp4 import build_init_segment, describe_fragment, describe_segment
from reachy_homekit_camera.homekit_access import AccessLog


def test_ffmpeg_command_scales_to_the_selected_size():
    cmd = ffmpeg_video_command(640, 480, 8, 1920, 1080, 15, 700, 60, profile="high", level="4.0", threads=1)
    assert "scale=1920:1080:flags=fast_bilinear,fps=15" in cmd
    assert "keyint=60:min-keyint=60:scenecut=0:level=4.0" in cmd
    assert cmd[cmd.index("-profile:v") + 1] == "high"
    assert cmd[cmd.index("-level") + 1] == "4.0"
    assert cmd[cmd.index("-threads") + 1] == "1"
    # The live command must not appear: no scale when input already matches.
    same = ffmpeg_video_command(640, 480, 8, 640, 480, 8, 700, 16)
    assert all(not str(part).startswith("scale=") for part in same)
    assert "-threads" not in same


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
    ring = FrameRing(4.0, 8)
    for _ in range(24):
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
        packet = session.next_packet(timeout=8.0)
        assert packet is not None and packet.data, "ffmpeg did not produce an initialization segment"
        info = describe_segment(packet.data)
        assert info["boxes"].startswith("ftyp,moov")
        assert info["width"] == 1280 and info["height"] == 720
    finally:
        session.close()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_recording_session_init_segment_includes_aac(tmp_path):
    from reachy_homekit_camera.audio import AdtsParser

    adts = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=32000",
            "-t",
            "4",
            "-c:a",
            "aac",
            "-profile:a",
            "aac_low",
            "-b:a",
            "32k",
            "-f",
            "adts",
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    frames = AdtsParser().feed(adts)
    assert frames, "could not parse silent AAC for the test"

    ring = FrameRing(8.0, 8)
    for _ in range(48):
        ring.push(np.zeros((120, 160, 3), dtype=np.uint8))
    target = selected_video(
        SimpleNamespace(
            recording=SimpleNamespace(media_containers=[SimpleNamespace(fragment_length_ms=4000)]),
            video=SimpleNamespace(
                profile=0,
                level=2,
                bitrate_kbps=200,
                iframe_interval_ms=1000,
                attributes=[SimpleNamespace(width=320, height=240, frame_rate=15)],
            ),
        )
    )
    session = RecordingSession(
        frame_ring=ring,
        source_width=160,
        source_height=120,
        source_fps=8,
        target=target,
        audio=True,
        prebuffer_s=4.0,
        audio_preroll=frames,
        dump_dir=tmp_path / "hksv-dump",
    )
    assert session.start()
    try:
        packet = session.next_packet(timeout=8.0)
        assert packet is not None and packet.data, "ffmpeg did not produce an initialization segment"
        info = describe_segment(packet.data)
        assert info["boxes"].startswith("ftyp,moov")
        assert b"mp4a" in packet.data and b"esds" in packet.data and b"avcC" in packet.data
        assert info["width"] == 320 and info["height"] == 240
        fragment = session.next_packet(timeout=8.0)
        assert fragment is not None and fragment.data, "ffmpeg did not produce a media fragment"
        frag = describe_fragment(fragment.data)
        assert frag["has_audio_traf"] and frag["traf_count"] >= 2
    finally:
        session.close()
    report = session.last_dump
    assert report and report.get("audio_packets", 0) > 0
    assert report.get("silent") is False
    assert (tmp_path / "hksv-dump" / "00-init.mp4").is_file()
    assert (tmp_path / "hksv-dump" / "combined.mp4").is_file()


def test_preroll_audio_frames_keeps_the_prebuffer_window():
    frame = b"x" * 16
    # 32 kHz AAC-LC, 1024 samples/frame => 32 ms/frame; 4 s is 125 frames.
    frames = [frame + bytes([i % 256]) for i in range(200)]
    kept = preroll_audio_frames(frames, 4.0)
    assert len(kept) == 125
    assert kept[0] == frames[-125] and kept[-1] == frames[-1]
    assert preroll_audio_frames([], 4.0) == []


def test_selected_audio_reads_aac_lc_32khz_mono():
    chosen = selected_audio(
        SimpleNamespace(
            audio=SimpleNamespace(
                codec_type=0,
                channels=1,
                bitrate_mode=0,
                sample_rate=3,
                max_audio_bitrate_kbps=64,
            )
        )
    )
    assert chosen is not None
    assert chosen.codec == "AAC_LC"
    assert chosen.channels == 1
    assert chosen.sample_rate == 32000
    assert chosen.max_bitrate_kbps == 64


def test_ffmpeg_fmp4_command_uses_homekit_fragment_flags():
    cmd = ffmpeg_fmp4_command(640, 480, 8, 1920, 1080, 15, 1600, 60, profile="baseline", level="4.0", audio_fd=3, threads=1)
    assert "frag_keyframe+empty_moov+default_base_moof" in cmd
    assert "pipe:3" in cmd
    audio_input = cmd[cmd.index("pipe:0"): cmd.index("pipe:3") + 1]
    assert audio_input[audio_input.index("-f") + 1] == "aac"
    assert "adts" not in audio_input and "-ar" not in audio_input and "-ac" not in audio_input
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[cmd.index("-profile:a") + 1] == "aac_low"
    assert cmd[cmd.index("-muxdelay") + 1] == "0"
    assert cmd[cmd.index("-threads") + 1] == "1"
    assert cmd[cmd.index("-sws_flags") + 1] == "fast_bilinear"
    assert "format=yuv420p,scale=1920:1080:flags=fast_bilinear,fps=15" in cmd
    params = cmd[cmd.index("-x264-params") + 1]
    assert "keyint=60" in params and "rc-lookahead=0" in params and "ref=1" in params
    video_only = ffmpeg_fmp4_command(640, 480, 8, 1920, 1080, 15, 1600, 60)
    assert "-an" in video_only
    assert "pipe:3" not in video_only


def test_wrap_low_priority_prefixes_nice_when_available(monkeypatch):
    monkeypatch.setattr("reachy_homekit_camera.recording.shutil.which", lambda name: f"/usr/bin/{name}" if name in {"nice", "ionice"} else None)
    wrapped = wrap_low_priority(["ffmpeg", "-y"])
    assert wrapped[:6] == ["ionice", "-c", "2", "-n", "7", "nice"] or wrapped[:5] == ["ionice", "-c", "2", "-n", "7"]
    assert wrapped[-2:] == ["ffmpeg", "-y"]
    assert wrapped[wrapped.index("nice") + 1:wrapped.index("nice") + 3] == ["-n", "10"]


def test_wrap_adts_round_trips_a_raw_aac_frame():
    raw = bytes(range(16))
    packet = wrap_adts(raw)
    assert packet[0] == 0xFF and packet[1] == 0xF1
    assert AdtsParser().feed(packet) == [raw]


def test_recording_progress_waits_for_audio_and_a_full_preroll():
    from reachy_homekit_camera.nal import AnnexBParser
    from reachy_homekit_camera.pipeline import Pipeline

    def annex(*nals: bytes) -> bytes:
        return b"".join(b"\x00\x00\x00\x01" + nal for nal in nals)

    pipeline = Pipeline(15, 8.0, 4.0, 1920, 1080, audio=True)
    parser = AnnexBParser(15)
    for index in range(30):
        nals = [b"\x67\x42\x00\x28", b"\x68\xce", b"\x65\x88"] if index == 0 else [b"\x41\x9a"]
        for unit in parser.feed(annex(*nals)):
            pipeline.push(unit)
    progress = pipeline.recording_progress(audio=True)
    assert progress["ready"] is False
    assert progress["init"] is False and progress["has_mp4a"] is False
    assert progress["preroll_s"] < 4.0

    pipeline.push_audio(b"aac-frame")
    progress = pipeline.recording_progress(audio=True)
    assert progress["preroll_s"] < 4.0
    assert progress["ready"] is False

    for index in range(30, 70):
        nals = [b"\x65\x88"] if index % 60 == 0 else [b"\x41\x9a"]
        for unit in parser.feed(annex(*nals)):
            pipeline.push(unit)
    for unit in parser.flush():
        pipeline.push(unit)
    for _ in range(16):
        pipeline.push_audio(b"aac-frame")
    progress = pipeline.recording_progress(audio=True)
    assert progress["preroll_s"] >= 4.0 - 1e-3
    assert progress["has_mp4a"] is True
    assert progress["ready"] is True

    init, preroll, subscription = pipeline.subscribe_recording(audio=True, complete_fragments=True)
    assert init and b"mp4a" in init
    assert len(preroll) >= 1
    pipeline.unsubscribe_recording(subscription)


def test_complete_fragments_are_capped_at_fragment_length():
    from reachy_homekit_camera.pipeline import _complete_fragments
    from reachy_homekit_camera.prebuffer import AccessUnit

    def unit(key, duration=1 / 15):
        return AccessUnit(annexb=b"\x00", nals=(b"\x65" if key else b"\x41",), is_keyframe=key, t=0, duration_s=duration)

    units = [unit(i == 0) for i in range(70)]
    chunks, leftover = _complete_fragments(units, 4.0)
    assert len(chunks) == 1
    assert abs(sum(item.duration_s for item in chunks[0]) - 4.0) < 0.08
    assert len(leftover) == 10
