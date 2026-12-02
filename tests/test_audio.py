import shutil
import struct
import subprocess

import pytest

from reachy_homekit_camera.audio import AdtsParser, aac_command, audio_specific_config, opus_rtp_command
from reachy_homekit_camera.fmp4 import (
    AUDIO_TRACK_ID,
    AudioTrack,
    FrameSample,
    build_fragment,
    build_init_segment,
    iter_boxes,
)
from reachy_homekit_camera.nal import AnnexBParser
from reachy_homekit_camera.pipeline import Pipeline


def adts_frame(payload: bytes) -> bytes:
    length = 7 + len(payload)
    header = bytes(
        [
            0xFF,
            0xF1,  # MPEG-4, layer 0, no CRC
            (1 << 6) | (5 << 2),  # AAC-LC, 32 kHz
            (1 << 6) | (length >> 11),  # mono
            (length >> 3) & 0xFF,
            ((length & 0x7) << 5) | 0x1F,
            0xFC,
        ]
    )
    return header + payload


def find(data: bytes, path: list[bytes]) -> bytes | None:
    for tag, body in iter_boxes(data):
        if tag == path[0]:
            return body if len(path) == 1 else find(body, path[1:])
    return None


def annex(*nals: bytes) -> bytes:
    return b"".join(b"\x00\x00\x00\x01" + nal for nal in nals)


def test_adts_parser_splits_frames_across_chunk_boundaries():
    stream = adts_frame(b"abc") + adts_frame(b"defgh") + adts_frame(b"i")
    parser = AdtsParser()
    frames = []
    for index in range(0, len(stream), 5):
        frames += parser.feed(stream[index : index + 5])
    assert frames == [b"abc", b"defgh", b"i"][: len(frames)]
    assert frames[:2] == [b"abc", b"defgh"]


def test_audio_specific_config_is_aac_lc_32khz_mono():
    assert audio_specific_config() == bytes([0x12, 0x88])


def test_aac_encoder_resamples_the_16khz_capture_to_32khz():
    from reachy_homekit_camera.audio import aac_command

    command = aac_command("dev")
    assert command[command.index("-ar") + 1] == "32000"
    assert command[command.index("-sample_rate") + 1] == "16000"


def test_opus_command_uses_the_negotiated_srtp_parameters():
    stream = {
        "a_port": 50000,
        "a_ssrc": 77,
        "a_srtp_key": "KEYKEY",
        "a_payload_type": b"n",
        "a_sample_rate": 16,
        "a_packet_time": 20,
    }
    cmd = opus_rtp_command("reachymini_audio_src", stream, "192.0.2.5")
    assert cmd[cmd.index("-payload_type") + 1] == "110"
    assert cmd[cmd.index("-ssrc") + 1] == "77"
    assert cmd[cmd.index("-srtp_out_params") + 1] == "KEYKEY"
    assert cmd[cmd.index("-i") + 1] == "reachymini_audio_src"
    assert cmd[-1].startswith("srtp://192.0.2.5:50000?")
    assert "libopus" in cmd and "-vn" in cmd
    assert "-i" in aac_command("x")


def test_init_segment_has_an_aac_track_only_when_asked():
    sps, pps = b"\x67\x42\x00\x1e\xab", b"\x68\xce\x06"
    video_only = build_init_segment(sps, pps, 640, 480)
    both = build_init_segment(sps, pps, 640, 480, AudioTrack(audio_specific_config()))
    assert b"mp4a" not in video_only and b"esds" not in video_only
    assert b"mp4a" in both and b"esds" in both
    moov = find(both, [b"moov"])
    assert [tag for tag, _ in iter_boxes(moov)].count(b"trak") == 2
    trex = [body for tag, body in iter_boxes(find(moov, [b"mvex"])) if tag == b"trex"]
    assert [struct.unpack(">I", body[4:8])[0] for body in trex] == [1, AUDIO_TRACK_ID]


def test_fragment_places_audio_after_video_with_matching_offsets():
    video = [FrameSample(b"V" * 10, 11250, True), FrameSample(b"v" * 6, 11250, False)]
    audio = [FrameSample(b"A" * 4, 1024, True), FrameSample(b"B" * 3, 1024, True)]
    fragment = build_fragment(3, 90_000, video, 32_000, audio)
    boxes = list(iter_boxes(fragment))
    assert [tag for tag, _ in boxes] == [b"moof", b"mdat"]
    assert boxes[1][1] == b"V" * 10 + b"v" * 6 + b"A" * 4 + b"B" * 3
    trafs = [body for tag, body in iter_boxes(boxes[0][1]) if tag == b"traf"]
    assert len(trafs) == 2
    moof_size = 8 + len(boxes[0][1])
    offsets = []
    for traf in trafs:
        trun = find(traf, [b"trun"])
        offsets.append(struct.unpack(">I", trun[8:12])[0])
    assert offsets == [moof_size + 8, moof_size + 8 + 16]


def make_pipeline(audio: bool) -> tuple[Pipeline, list]:
    pipeline = Pipeline(8, 4.0, 2.0, 640, 480, audio=audio)
    parser = AnnexBParser(8)
    units = []
    for index in range(40):
        nals = [b"\x67\x42\x00\x1e", b"\x68\xce", b"\x65\x88"] if index % 16 == 0 else [b"\x41\x9a"]
        units += parser.feed(annex(*nals))
    return pipeline, units + parser.flush()


def test_recording_with_audio_gets_the_av_init_and_audio_in_every_fragment():
    pipeline, units = make_pipeline(audio=True)
    for index, unit in enumerate(units[:20]):
        pipeline.push(unit)
        pipeline.push_audio(b"aac%d" % index)
        pipeline.push_audio(b"aad%d" % index)
    init, preroll, subscription = pipeline.subscribe_recording(audio=True)
    assert b"mp4a" in init and preroll
    assert subscription.audio
    for unit in units[20:37]:
        pipeline.push(unit)
        pipeline.push_audio(b"later")
    fragment = subscription.queue.get_nowait()
    trafs = [tag for tag, _ in iter_boxes(find(fragment, [b"moof"]))]
    assert trafs.count(b"traf") == 2
    assert b"later" in fragment


def test_recording_without_audio_stays_video_only_even_when_the_mic_runs():
    pipeline, units = make_pipeline(audio=True)
    for unit in units[:20]:
        pipeline.push(unit)
        pipeline.push_audio(b"x")
    init, preroll, subscription = pipeline.subscribe_recording(audio=False)
    assert b"mp4a" not in init and not subscription.audio
    for unit in units[20:37]:
        pipeline.push(unit)
        pipeline.push_audio(b"x")
    fragment = subscription.queue.get_nowait()
    assert [tag for tag, _ in iter_boxes(find(fragment, [b"moof"]))].count(b"traf") == 1


def test_audio_request_falls_back_to_video_before_any_audio_arrives():
    pipeline, units = make_pipeline(audio=True)
    for unit in units[:20]:
        pipeline.push(unit)
    init, _preroll, subscription = pipeline.subscribe_recording(audio=True)
    assert b"mp4a" not in init and not subscription.audio


def test_preroll_is_not_sent_twice():
    pipeline, units = make_pipeline(audio=False)
    for unit in units[:20]:
        pipeline.push(unit)
    _init, _preroll, subscription = pipeline.subscribe_recording()
    for unit in units[20:37]:
        pipeline.push(unit)
    fragment = subscription.queue.get_nowait()
    trun = find(find(fragment, [b"moof"]), [b"traf", b"trun"])
    assert struct.unpack(">I", trun[4:8])[0] == 16  # sample count: only the new units


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg")
def test_muxed_file_is_readable_with_both_streams(tmp_path):
    video = tmp_path / "v.h264"
    audio = tmp_path / "a.adts"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=8", "-t", "6", "-c:v", "libx264",
         "-profile:v", "baseline", "-x264-params", "keyint=16:min-keyint=16:scenecut=0", "-pix_fmt", "yuv420p",
         "-f", "h264", str(video)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=32000", "-t", "6", "-ac", "1",
         "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "32k", "-f", "adts", str(audio)],
        check=True,
    )
    units = AnnexBParser(8).feed(video.read_bytes())
    frames = AdtsParser().feed(audio.read_bytes())
    pipeline = Pipeline(8, 4.0, 2.0, 640, 480, audio=True)
    for index, unit in enumerate(units[:20]):
        pipeline.push(unit)
        pipeline.push_audio(frames[index * 2])
        pipeline.push_audio(frames[index * 2 + 1])
    init, preroll, subscription = pipeline.subscribe_recording(audio=True)
    data = bytearray(init)
    for piece in preroll:
        data += piece
    for index, unit in enumerate(units[20:-1]):
        pipeline.push(unit)
        pipeline.push_audio(frames[40 + index * 2])
        pipeline.push_audio(frames[41 + index * 2])
    while not subscription.queue.empty():
        data += subscription.queue.get()
    path = tmp_path / "av.mp4"
    path.write_bytes(bytes(data))
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_type", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "h264,video" in probe and "aac,audio" in probe
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], check=True)


def test_rtp_sender_starts_audio_next_to_video_and_stops_both(monkeypatch):
    import reachy_homekit_camera.encoder as encoder

    started = []

    class FakeProc:
        stdin = None

        def __init__(self, cmd, **kwargs):
            started.append(cmd)
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(encoder.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(encoder, "ffmpeg_available", lambda: True)
    pipeline = Pipeline(8, 4.0, 2.0, 640, 480)
    sender = encoder.RtpSender(8, "reachymini_audio_src")
    session = {}
    stream = {
        "address": "192.0.2.9",
        "v_port": 50001,
        "v_ssrc": 5,
        "v_srtp_key": "VK",
        "a_port": 50002,
        "a_ssrc": 6,
        "a_srtp_key": "AK",
        "a_payload_type": b"n",
    }
    assert sender.start(session, stream, pipeline)
    assert len(started) == 2
    assert "-an" in started[0] and "-vn" in started[1]
    assert started[1][-1].startswith("srtp://192.0.2.9:50002")
    audio = session["audio_proc"]
    sender.stop(session, pipeline)
    assert audio.terminated and "audio_proc" not in session
    # Without an audio device nothing extra starts.
    started.clear()
    assert encoder.RtpSender(8).start({}, stream, pipeline)
    assert len(started) == 1
