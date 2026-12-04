"""Microphone audio for the HomeKit live view and HKSV recordings.

The Reachy Mini audio card is already open in the daemon, so this module never
opens the hardware device directly. It reads the shared ALSA `dsnoop` capture
(`reachymini_audio_src` in the robot's /etc/asound.conf), which any number of
readers can use at the same time. Nothing here plays sound.

Two consumers:

* Live view: one Opus ffmpeg per HomeKit session, sent as SRTP (see encoder.py).
* HKSV: one always-on AAC-LC ffmpeg. Its ADTS output is split into raw AAC
  frames, which the pipeline muxes next to the H.264 samples.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from collections.abc import Callable

log = logging.getLogger("reachy_sentry.audio")

SAMPLE_RATE = 16_000
# HomeKit Secure Video recordings use AAC-LC at 32 kHz. HAP-NodeJS based cameras that record
# (homebridge-camera-ffmpeg, Scrypted) offer only that rate; with 16 kHz the hub never selected a
# recording configuration. The microphone is still captured at 16 kHz and resampled for AAC.
AAC_SAMPLE_RATE = 32_000
AAC_FRAME_SAMPLES = 1024
# MPEG-4 sampling frequency index for 32 kHz.
_ADTS_RATE_INDEX = 5
OPUS_FRAME_MS = (10, 20, 40, 60)


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def capture_input(device: str) -> list[str]:
    """ffmpeg input options for the shared stereo capture at 16 kHz."""

    return [
        "-f",
        "alsa",
        "-channels",
        "2",
        "-sample_rate",
        str(SAMPLE_RATE),
        "-i",
        device,
        "-ac",
        "1",
    ]


def opus_rtp_command(device: str, stream: dict, address: str) -> list[str]:
    """ffmpeg command: microphone to Opus to SRTP, using the negotiated audio parameters."""

    payload = stream.get("a_payload_type", 110)
    if isinstance(payload, (bytes, bytearray)):
        payload = payload[0] if payload else 110
    rate_khz = int(stream.get("a_sample_rate") or 16)
    if rate_khz not in (8, 12, 16, 24):
        rate_khz = 16
    packet_ms = int(stream.get("a_packet_time") or 20)
    if packet_ms not in OPUS_FRAME_MS:
        packet_ms = 20
    port = int(stream["a_port"])
    ssrc = int(stream["a_ssrc"])
    key = str(stream["a_srtp_key"])
    url = f"srtp://{address}:{port}?rtcpport={port}&localrtcpport={port}&pkt_size=188"
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        *capture_input(device),
        "-vn",
        "-c:a",
        "libopus",
        "-application",
        "lowdelay",
        "-ar",
        str(rate_khz * 1000),
        "-b:a",
        "24k",
        "-vbr",
        "off",
        "-frame_duration",
        str(packet_ms),
        "-payload_type",
        str(int(payload)),
        "-ssrc",
        str(ssrc),
        "-f",
        "rtp",
        "-srtp_out_suite",
        "AES_CM_128_HMAC_SHA1_80",
        "-srtp_out_params",
        key,
        url,
    ]


def aac_command(device: str) -> list[str]:
    """ffmpeg command: microphone to AAC-LC (mono, 32 kHz) as an ADTS stream on stdout."""

    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        *capture_input(device),
        "-vn",
        "-ar",
        str(AAC_SAMPLE_RATE),
        "-c:a",
        "aac",
        "-profile:a",
        "aac_low",
        "-b:a",
        "32k",
        "-f",
        "adts",
        "pipe:1",
    ]


class AdtsParser:
    """Splits an ADTS stream into raw AAC frames (header removed)."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf.extend(data)
        frames: list[bytes] = []
        while True:
            start = self._sync()
            if start < 0:
                # Keep a possible first half of the sync word.
                del self._buf[:-1]
                break
            if start:
                del self._buf[:start]
            if len(self._buf) < 7:
                break
            header_len = 7 if self._buf[1] & 0x01 else 9
            length = ((self._buf[3] & 0x03) << 11) | (self._buf[4] << 3) | (self._buf[5] >> 5)
            if length < header_len:
                del self._buf[:1]
                continue
            if len(self._buf) < length:
                break
            frames.append(bytes(self._buf[header_len:length]))
            del self._buf[:length]
        return frames

    def _sync(self) -> int:
        buf = self._buf
        for index in range(len(buf) - 1):
            if buf[index] == 0xFF and (buf[index + 1] & 0xF6) == 0xF0:
                return index
        return -1


class AacCapture:
    """Always-on microphone to AAC. Calls `on_frame(raw_aac_frame)` from a reader thread."""

    def __init__(self, device: str, on_frame: Callable[[bytes], None]) -> None:
        self.device = device
        self.on_frame = on_frame
        self.running = False
        self.error = ""
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> bool:
        if self.running:
            return True
        if not ffmpeg_available():
            self.error = "ffmpeg is missing"
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="aac-capture", daemon=True)
        self._thread.start()
        self.running = True
        return True

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None:
            _terminate(proc)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self.running = False

    def _run(self) -> None:
        """Keep one ffmpeg alive. A failed open is retried slowly and never stops the video."""

        failures = 0
        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    aac_command(self.device),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as exc:
                self.error = str(exc)
                log.error("Audio capture did not start: %s", exc)
                self._stop.wait(30)
                continue
            self._proc = proc
            parser = AdtsParser()
            frames = 0
            while not self._stop.is_set():
                chunk = proc.stdout.read(512) if proc.stdout else b""
                if not chunk:
                    break
                for frame in parser.feed(chunk):
                    frames += 1
                    self.on_frame(frame)
            _terminate(proc)
            message = ""
            if proc.stderr:
                message = proc.stderr.read().decode("utf-8", "replace").strip()[-300:]
            self._proc = None
            if self._stop.is_set():
                break
            failures = 0 if frames else failures + 1
            self.error = message or "audio capture stopped"
            log.warning("Audio capture ended after %d frames: %s", frames, self.error)
            self._stop.wait(min(60, 2 * failures + 1))


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=1)


def wrap_adts(frame: bytes, sample_rate: int = AAC_SAMPLE_RATE, channels: int = 1) -> bytes:
    """Wrap one raw AAC-LC frame in a 7-byte ADTS header, for an ffmpeg ADTS input."""

    if sample_rate != AAC_SAMPLE_RATE:
        raise ValueError("wrap_adts only builds a 32 kHz header, the HKSV recording rate.")
    length = 7 + len(frame)
    profile = 1  # AAC LC (MPEG-4 object type 2)
    header = bytes(
        [
            0xFF,
            0xF1,
            ((profile & 0x03) << 6) | (_ADTS_RATE_INDEX << 2) | ((channels >> 2) & 0x01),
            ((channels & 0x03) << 6) | ((length >> 11) & 0x03),
            (length >> 3) & 0xFF,
            ((length & 0x07) << 5) | 0x1F,
            0xFC,
        ]
    )
    return header + frame


# About -21 dBFS. Room hiss stays under it. A nearby voice, clap, or bark crosses it.
LOUD_RMS = 3000.0


class LevelMeter:
    """Loudness from the shared microphone. The daemon's speech flag is not required."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._rms = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        if self._thread is not None or not ffmpeg_available():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="reachy-level", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        self._thread = None

    def heard(self) -> bool:
        with self._lock:
            return self._rms >= LOUD_RMS

    def _run(self) -> None:
        import struct

        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            *capture_input(self.device),
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "pipe:1",
        ]
        try:
            self._proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            log.debug("Loudness meter did not start", exc_info=True)
            return
        pipe = self._proc.stdout
        if pipe is None:
            return
        chunk = 1600 * 2
        while not self._stop.is_set():
            data = pipe.read(chunk)
            if not data:
                break
            count = len(data) // 2
            if count == 0:
                continue
            samples = struct.unpack("<" + "h" * count, data[: count * 2])
            rms = (sum(sample * sample for sample in samples) / count) ** 0.5
            with self._lock:
                self._rms = rms
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()


def audio_specific_config() -> bytes:

    """AudioSpecificConfig for AAC-LC, 32 kHz, mono (what AacCapture produces)."""

    value = (2 << 11) | (_ADTS_RATE_INDEX << 7) | (1 << 3)
    return value.to_bytes(2, "big")
