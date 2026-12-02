"""One software H.264 encode (ffmpeg libx264). The hardware encoder stays with the daemon.

The daemon already encodes the WebRTC path with v4l2h264enc. This app reads
raw frames through the SDK (IPC) and encodes a small stream in software, so
HomeKit does not ask for a second hardware encoder. Without ffmpeg there is
still a snapshot and motion detection, but no live view and no HKSV fragments.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading

import numpy as np

from reachy_homekit_camera.audio import opus_rtp_command
from reachy_homekit_camera.nal import AnnexBParser
from reachy_homekit_camera.pipeline import Pipeline

log = logging.getLogger("reachy_guard.encoder")


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def ffmpeg_video_command(
    source_width: int,
    source_height: int,
    source_fps: int,
    width: int,
    height: int,
    fps: int,
    bitrate_kbps: int,
    gop: int,
    profile: str = "baseline",
    level: str = "3.1",
    threads: int | None = None,
) -> list[str]:
    """libx264 command: raw BGR in, annex-B H.264 out. Scales when the output size differs."""

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{source_width}x{source_height}",
        "-r",
        str(max(1, source_fps)),
        "-i",
        "pipe:0",
        "-an",
    ]
    if (source_width, source_height, source_fps) != (width, height, fps):
        cmd.extend(["-vf", f"scale={width}:{height}:flags=fast_bilinear,fps={max(1, fps)}"])
    x264 = f"keyint={max(1, gop)}:min-keyint={max(1, gop)}:scenecut=0:level={level}"
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-profile:v",
            profile,
            "-level",
            level,
            "-pix_fmt",
            "yuv420p",
            "-x264-params",
            x264,
            "-b:v",
            f"{bitrate_kbps}k",
            "-maxrate",
            f"{bitrate_kbps}k",
            "-bufsize",
            f"{max(100, bitrate_kbps // 2)}k",
            "-f",
            "h264",
            "pipe:1",
        ]
    )
    if threads is not None and int(threads) > 0:
        # Keep the recording encode to one core unless the caller asks for more.
        idx = cmd.index("-c:v")
        cmd[idx:idx] = ["-threads", str(int(threads)), "-filter_threads", "1"]
    return cmd


class H264Encoder:
    def __init__(
        self,
        pipeline: Pipeline,
        width: int,
        height: int,
        fps: int,
        bitrate_kbps: int,
        gop: int,
        source_width: int | None = None,
        source_height: int | None = None,
        source_fps: int | None = None,
        profile: str = "baseline",
        level: str = "3.1",
        threads: int | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.width = width
        self.height = height
        self.fps = fps
        self.source_width = int(source_width or width)
        self.source_height = int(source_height or height)
        self.source_fps = int(source_fps or fps)
        self.bitrate_kbps = bitrate_kbps
        self.gop = max(1, gop)
        self.profile = profile
        self.level = level
        self.threads = threads
        self._proc: subprocess.Popen | None = None
        self._writer: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._frames: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.running = False

    def start(self) -> bool:
        if self.running:
            return True
        if not ffmpeg_available():
            log.warning("ffmpeg is missing. Install it on the robot for live view and HKSV.")
            return False
        cmd = ffmpeg_video_command(
            self.source_width,
            self.source_height,
            self.source_fps,
            self.width,
            self.height,
            self.fps,
            self.bitrate_kbps,
            self.gop,
            self.profile,
            self.level,
            self.threads,
        )
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            log.exception("ffmpeg did not start")
            return False
        self._stop.clear()
        self.running = True
        self._reader = threading.Thread(target=self._read, name="h264-read", daemon=True)
        self._reader.start()
        return True

    def submit(self, frame: np.ndarray) -> None:
        if not self.running or frame.shape[0] != self.source_height or frame.shape[1] != self.source_width:
            return
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(frame.tobytes())
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self.running = False

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        self._proc = None
        self.running = False
        if proc is None:
            return
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _read(self) -> None:
        proc = self._proc
        parser = AnnexBParser(self.fps)
        if proc is None or proc.stdout is None:
            return
        # read1 returns as soon as any data is available. read(4096) would wait
        # for a full 4 KiB buffer (or EOF), which delays the first keyframe.
        while not self._stop.is_set():
            chunk = proc.stdout.read1(4096)
            if not chunk:
                break
            for unit in parser.feed(chunk):
                self.pipeline.push(unit)
        for unit in parser.flush():
            self.pipeline.push(unit)


class RtpSender:
    """Copies annex-B into SRTP (no second video encode) and adds microphone audio as Opus."""

    def __init__(self, fps: int, audio_device: str | None = None) -> None:
        self.fps = fps
        self.audio_device = audio_device

    def start(self, session: dict, stream: dict, pipeline: Pipeline) -> bool:
        if not ffmpeg_available():
            return False
        address = str(stream.get("address") or session.get("address") or "")
        try:
            import ipaddress

            ipaddress.ip_address(address)
        except ValueError:
            log.error("RTP address is not an IP: %s", address)
            return False
        payload = stream.get("v_payload_type", 99)
        if isinstance(payload, (bytes, bytearray)):
            payload = payload[0] if payload else 99
        port = int(stream["v_port"])
        ssrc = int(stream["v_ssrc"])
        key = stream["v_srtp_key"]
        url = (
            f"srtp://{address}:{port}?rtcpport={port}&localrtcpport={port}&pkt_size=1378"
        )
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-fflags",
            "nobuffer",
            "-f",
            "h264",
            "-r",
            str(self.fps),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "copy",
            "-payload_type",
            str(int(payload)),
            "-ssrc",
            str(ssrc),
            "-f",
            "rtp",
            "-srtp_out_suite",
            "AES_CM_128_HMAC_SHA1_80",
            "-srtp_out_params",
            str(key),
            url,
        ]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            log.exception("RTP ffmpeg did not start")
            return False
        q, prime = pipeline.subscribe_live()
        session["rtp_proc"] = proc
        session["rtp_queue"] = q
        thread = threading.Thread(target=_pump, args=(proc, q, prime), name="rtp-pump", daemon=True)
        session["rtp_thread"] = thread
        thread.start()
        self._start_audio(session, stream, address)
        return True

    def _start_audio(self, session: dict, stream: dict, address: str) -> None:
        """Microphone to SRTP on the negotiated audio port. Video keeps running if this fails."""

        if not self.audio_device or "a_port" not in stream or "a_srtp_key" not in stream:
            return
        try:
            cmd = opus_rtp_command(self.audio_device, stream, address)
            session["audio_proc"] = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except (OSError, KeyError, ValueError):
            log.exception("Audio ffmpeg did not start; the live view has no sound")

    def stop(self, session: dict, pipeline: Pipeline) -> None:
        audio = session.pop("audio_proc", None)
        if audio is not None and audio.poll() is None:
            audio.terminate()
            try:
                audio.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                audio.kill()
        q = session.pop("rtp_queue", None)
        if q is not None:
            pipeline.unsubscribe_live(q)
            try:
                q.put_nowait(None)
            except Exception:  # noqa: BLE001
                pass
        proc = session.pop("rtp_proc", None)
        if proc is not None:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()


def _pump(proc: subprocess.Popen, q, prime: list[bytes]) -> None:
    stdin = proc.stdin
    if stdin is None:
        return
    try:
        for chunk in prime:
            stdin.write(chunk)
        while True:
            item = q.get()
            if item is None or proc.poll() is not None:
                break
            stdin.write(item)
    except (BrokenPipeError, OSError):
        pass
    finally:
        try:
            stdin.close()
        except OSError:
            pass
