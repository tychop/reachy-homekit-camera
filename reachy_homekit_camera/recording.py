"""Encode a HomeKit Secure Video recording at the size the home hub selected."""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from reachy_homekit_camera.audio import AAC_FRAME_SAMPLES, AAC_SAMPLE_RATE, wrap_adts
from reachy_homekit_camera.encoder import ffmpeg_available
from reachy_homekit_camera.fmp4 import describe_audio_track, describe_fragment, describe_segment

log = logging.getLogger("reachy_guard.recording")

PROFILE_NAMES = {0: "baseline", 1: "main", 2: "high"}
LEVEL_NAMES = {0: "3.1", 1: "3.2", 2: "4.0"}


def _scalar(value: Any, default: int = 0) -> int:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class SelectedVideo:
    """The video the hub wrote in SelectedCameraRecordingConfiguration."""

    width: int
    height: int
    fps: int
    profile: str
    level: str
    profile_id: int
    level_id: int
    bitrate_kbps: int
    iframe_interval_ms: int
    fragment_s: float

    def as_dict(self) -> dict:
        return {
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "profile": self.profile,
            "level": self.level,
            "bitrate_kbps": self.bitrate_kbps,
            "iframe_interval_ms": self.iframe_interval_ms,
            "fragment_s": self.fragment_s,
        }


@dataclass(frozen=True)
class SelectedAudio:
    """The audio the hub wrote in SelectedCameraRecordingConfiguration."""

    codec: str
    channels: int
    sample_rate: int
    bitrate_mode: str
    max_bitrate_kbps: int
    codec_id: int
    sample_rate_id: int

    def as_dict(self) -> dict:
        return {
            "codec": self.codec,
            "channels": self.channels,
            "sample_rate": self.sample_rate,
            "bitrate_mode": self.bitrate_mode,
            "max_bitrate_kbps": self.max_bitrate_kbps,
        }


def selected_video(configuration: Any, default_fragment_s: float = 4.0) -> SelectedVideo | None:
    """Read the negotiated video from a HAP selected-recording object."""

    if configuration is None:
        return None
    try:
        video = configuration.video
        attr = video.attributes[0]
        width = int(attr.width) // 2 * 2
        height = int(attr.height) // 2 * 2
        fps = max(1, int(attr.frame_rate))
        profile_id = _scalar(video.profile, 0)
        level_id = _scalar(video.level, 0)
        profile = PROFILE_NAMES.get(profile_id, "baseline")
        level = LEVEL_NAMES.get(level_id, "3.1")
        # 1920x1080 is not a legal level 3.1 bitstream; use 4.0 when the size needs it.
        if height >= 1080 and level_id < 2:
            level = "4.0"
            level_id = 2
        bitrate = max(200, _scalar(getattr(video, "bitrate_kbps", 0), 0) or 700)
        iframe = max(1000, _scalar(getattr(video, "iframe_interval_ms", 0), 0) or 4000)
        fragment_s = default_fragment_s
        containers = getattr(getattr(configuration, "recording", None), "media_containers", None) or []
        if containers:
            fragment_s = max(fragment_s, int(containers[0].fragment_length_ms) / 1000.0)
        return SelectedVideo(
            width=width,
            height=height,
            fps=fps,
            profile=profile,
            level=level,
            profile_id=profile_id,
            level_id=level_id,
            bitrate_kbps=bitrate,
            iframe_interval_ms=iframe,
            fragment_s=fragment_s,
        )
    except Exception:  # noqa: BLE001
        log.warning("Could not read the selected recording configuration", exc_info=True)
        return None


_AUDIO_RATES = {0: 8_000, 1: 16_000, 2: 24_000, 3: 32_000, 4: 44_100, 5: 48_000}
_AUDIO_CODECS = {0: "AAC_LC", 1: "AAC_ELD"}
_AUDIO_BITRATE_MODES = {0: "variable", 1: "constant"}


def selected_audio(configuration: Any) -> SelectedAudio | None:
    """Read the negotiated audio from a HAP selected-recording object."""

    if configuration is None:
        return None
    try:
        audio = configuration.audio
        codec_id = _scalar(getattr(audio, "codec_type", 0), 0)
        rate_id = _scalar(getattr(audio, "sample_rate", 3), 3)
        mode_id = _scalar(getattr(audio, "bitrate_mode", 0), 0)
        return SelectedAudio(
            codec=_AUDIO_CODECS.get(codec_id, "AAC_LC"),
            channels=max(1, _scalar(getattr(audio, "channels", 1), 1)),
            sample_rate=_AUDIO_RATES.get(rate_id, 32_000),
            bitrate_mode=_AUDIO_BITRATE_MODES.get(mode_id, "variable"),
            max_bitrate_kbps=max(0, _scalar(getattr(audio, "max_audio_bitrate_kbps", 0), 0)),
            codec_id=codec_id,
            sample_rate_id=rate_id,
        )
    except Exception:  # noqa: BLE001
        log.warning("Could not read the selected recording audio configuration", exc_info=True)
        return None


def preroll_audio_frames(frames: list[bytes], seconds: float) -> list[bytes]:
    """Keep only the last `seconds` of raw AAC frames so A/V preroll windows match."""

    if not frames or seconds <= 0:
        return []
    count = max(1, int(round(float(seconds) * AAC_SAMPLE_RATE / AAC_FRAME_SAMPLES)))
    return list(frames)[-count:]


class FrameRing:
    """Recent raw camera frames, used as the recording prebuffer."""

    def __init__(self, seconds: float, fps: int) -> None:
        self._frames: deque[np.ndarray] = deque(maxlen=max(4, int(seconds * max(1, fps)) + 4))
        self._lock = threading.Lock()
        self._listeners: list[Callable[[np.ndarray], None]] = []

    def push(self, frame: np.ndarray) -> None:
        copy = np.ascontiguousarray(frame)
        with self._lock:
            self._frames.append(copy)
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(copy)
            except Exception:  # noqa: BLE001
                log.debug("Recording frame listener failed", exc_info=True)

    def snapshot(self) -> list[np.ndarray]:
        with self._lock:
            return list(self._frames)

    def listen(self, listener: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unlisten(self, listener: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def __len__(self) -> int:
        return len(self._frames)





def wrap_low_priority(cmd: list[str]) -> list[str]:
    """Run the recording encode below live view and the detector."""

    prefix: list[str] = []
    if shutil.which("ionice"):
        prefix.extend(["ionice", "-c", "2", "-n", "7"])
    if shutil.which("nice"):
        prefix.extend(["nice", "-n", "10"])
    return prefix + cmd


def ffmpeg_fmp4_command(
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
    audio_fd: int | None = None,
    threads: int = 1,
) -> list[str]:
    """ffmpeg: raw BGR (and optional ADTS AAC) in, fragmented MP4 out."""

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-fflags",
        "+genpts",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{source_width}x{source_height}",
        "-r",
        str(max(1, source_fps)),
        "-thread_queue_size",
        "64",
        "-i",
        "pipe:0",
    ]
    if audio_fd is not None:
        cmd.extend(
            [
                "-f",
                "aac",
                "-thread_queue_size",
                "512",
                "-i",
                f"pipe:{audio_fd}",
            ]
        )
    if (source_width, source_height, source_fps) != (width, height, fps):
        # Convert to YUV at the source size, then upscale chroma-subsampled planes.
        cmd.extend(
            [
                "-sws_flags",
                "fast_bilinear",
                "-vf",
                f"format=yuv420p,scale={width}:{height}:flags=fast_bilinear,fps={max(1, fps)}",
            ]
        )
    if threads:
        cmd.extend(["-threads", str(int(threads)), "-filter_threads", "1"])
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
            (
                f"keyint={max(1, gop)}:min-keyint={max(1, gop)}:scenecut=0:level={level}"
                ":ref=1:rc-lookahead=0:sync-lookahead=0:bframes=0"
            ),
            "-b:v",
            f"{bitrate_kbps}k",
            "-maxrate",
            f"{bitrate_kbps}k",
            "-bufsize",
            f"{max(100, bitrate_kbps // 2)}k",
        ]
    )
    if audio_fd is not None:
        cmd.extend(
            [
                "-c:a",
                "aac",
                "-profile:a",
                "aac_low",
                "-ar",
                "32000",
                "-ac",
                "1",
                "-b:a",
                "32k",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
            ]
        )
    else:
        cmd.extend(["-an", "-map", "0:v:0"])
    cmd.extend(
        [
            "-muxdelay",
            "0",
            "-muxpreload",
            "0",
            "-f",
            "mp4",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-flush_packets",
            "1",
            "pipe:1",
        ]
    )
    return cmd


@dataclass
class Fmp4Packet:
    """One fMP4 packet for the HomeKit Data Stream (init or one moof+mdat)."""

    data: bytes
    is_last: bool = False


class RecordingSession:
    """On-demand ffmpeg fMP4 encode at the size the home hub selected."""

    def __init__(
        self,
        frame_ring: FrameRing,
        source_width: int,
        source_height: int,
        source_fps: int,
        target: SelectedVideo,
        audio: bool = False,
        prebuffer_s: float = 4.0,
        audio_preroll: list[bytes] | None = None,
        dump_dir: Path | str | None = None,
    ) -> None:
        self.frame_ring = frame_ring
        self.source_width = source_width
        self.source_height = source_height
        self.source_fps = source_fps
        self.target = target
        self.audio_requested = bool(audio)
        self.prebuffer_s = prebuffer_s
        self._audio_preroll = list(audio_preroll or [])
        self.dump_dir = Path(dump_dir) if dump_dir else None
        self.gop = max(1, int(round(target.fps * target.iframe_interval_ms / 1000.0)))
        self._lock = threading.Lock()
        self._closed = False
        self._proc: subprocess.Popen | None = None
        self._audio_fd: int | None = None
        self._packets: queue.Queue[Fmp4Packet | None] = queue.Queue(maxsize=8)
        self._feeder: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._audio_written = 0
        self._dumped: list[bytes] = []
        self._dump_meta: list[dict] = []
        self.last_dump: dict | None = None

    def start(self) -> bool:
        if not ffmpeg_available():
            log.warning("ffmpeg is missing; cannot encode a recording at the selected size")
            return False
        audio_fd = None
        write_fd = None
        if self.audio_requested:
            read_fd, write_fd = os.pipe()
            os.set_inheritable(read_fd, True)
            audio_fd = read_fd
        cmd = wrap_low_priority(
            ffmpeg_fmp4_command(
                self.source_width,
                self.source_height,
                self.source_fps,
                self.target.width,
                self.target.height,
                self.target.fps,
                self.target.bitrate_kbps,
                self.gop,
                self.target.profile,
                self.target.level,
                audio_fd=audio_fd,
                threads=1,
            )
        )
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=() if audio_fd is None else (audio_fd,),
            )
        except OSError:
            log.exception("Recording ffmpeg did not start")
            if audio_fd is not None:
                os.close(audio_fd)
            if write_fd is not None:
                os.close(write_fd)
            return False
        initial_preroll = len(self._audio_preroll)
        if audio_fd is not None:
            os.close(audio_fd)
            self._audio_fd = write_fd
            # Fill the AAC pipe before ffmpeg probes it, so start is not racing the feeder.
            kept: list[bytes] = []
            writing = True
            for frame in self._audio_preroll:
                if writing:
                    try:
                        os.write(write_fd, wrap_adts(frame))
                        continue
                    except OSError:
                        writing = False
                kept.append(frame)
            self._audio_preroll = kept
        if self.audio_requested:
            self._audio_written += max(0, initial_preroll - len(self._audio_preroll))
        self._prepare_dump()
        log.info(
            "Recording fMP4 started: %dx%d@%d %s@L%s %d kbit/s, source %dx%d@%d, keyframe every %s ms, audio=%s preroll_aac=%d written=%d dump=%s",
            self.target.width,
            self.target.height,
            self.target.fps,
            self.target.profile,
            self.target.level,
            self.target.bitrate_kbps,
            self.source_width,
            self.source_height,
            self.source_fps,
            self.target.iframe_interval_ms,
            self.audio_requested,
            initial_preroll if self.audio_requested else 0,
            self._audio_written,
            str(self.dump_dir) if self.dump_dir else "off",
        )
        self._stderr = threading.Thread(target=self._read_stderr, name="hksv-ffmpeg-err", daemon=True)
        self._stderr.start()
        self._reader = threading.Thread(target=self._read_boxes, name="hksv-fmp4", daemon=True)
        self._reader.start()
        preroll = self.frame_ring.snapshot()
        self._feeder = threading.Thread(
            target=self._feed, args=(preroll, list(self._audio_preroll)), name="hksv-feed", daemon=True
        )
        self._feeder.start()
        return True

    def _feed(self, preroll: list, audio_preroll: list[bytes]) -> None:
        interval = 1.0 / max(1, self.source_fps * 2)
        # Audio first so ffmpeg can start the AAC track before the first video GOP ends.
        for frame in audio_preroll:
            if self._closed:
                return
            self.push_audio(frame)
        for frame in preroll:
            if self._closed:
                return
            self._submit_video(frame)
            time.sleep(interval)
        if self._closed:
            return
        seen = len(preroll)
        extra = self.frame_ring.snapshot()
        for frame in extra[seen:]:
            if self._closed:
                return
            self._submit_video(frame)
        self.frame_ring.listen(self._submit_video)

    def _submit_video(self, frame: np.ndarray) -> None:
        proc = self._proc
        if self._closed or proc is None or proc.stdin is None:
            return
        if frame.shape[0] != self.source_height or frame.shape[1] != self.source_width:
            return
        try:
            proc.stdin.write(frame.tobytes())
            proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self._closed = True

    def push_audio(self, frame: bytes) -> None:
        fd = self._audio_fd
        if not self.audio_requested or self._closed or fd is None:
            return
        try:
            os.write(fd, wrap_adts(frame))
            self._audio_written += 1
        except OSError:
            self._audio_fd = None

    def next_packet(self, timeout: float = 8.0) -> Fmp4Packet | None:
        """Block until the next fMP4 packet, or None if the session has ended."""

        try:
            return self._packets.get(timeout=timeout)
        except queue.Empty:
            return None

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in iter(proc.stderr.readline, b""):
                text = line.decode("utf-8", "replace").strip()
                if text:
                    log.warning("Recording ffmpeg: %s", text)
        except Exception:  # noqa: BLE001
            log.debug("Recording ffmpeg stderr ended", exc_info=True)

    def _read_boxes(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._offer(None)
            return
        init = bytearray()
        sent_init = False
        fragment: bytearray | None = None
        try:
            while not self._closed:
                box = _read_box(proc.stdout)
                if box is None:
                    break
                tag = box[4:8]
                if not sent_init:
                    init += box
                    if tag == b"moov":
                        self._offer(Fmp4Packet(bytes(init)))
                        sent_init = True
                elif tag == b"moof":
                    fragment = bytearray(box)
                elif fragment is not None:
                    fragment += box
                    if tag == b"mdat":
                        self._offer(Fmp4Packet(bytes(fragment)))
                        fragment = None
        except Exception:  # noqa: BLE001
            log.warning("Recording fMP4 reader failed", exc_info=True)
        finally:
            self._offer(None)

    def _offer(self, packet: Fmp4Packet | None) -> None:
        if packet is not None and packet.data:
            self._dump_packet(packet.data)
        try:
            self._packets.put_nowait(packet)
        except queue.Full:
            try:
                self._packets.get_nowait()
            except queue.Empty:
                pass
            try:
                self._packets.put_nowait(packet)
            except queue.Full:
                pass

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.frame_ring.unlisten(self._submit_video)
        fd = self._audio_fd
        self._audio_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._finalize_dump()
        self._offer(None)

    def _prepare_dump(self) -> None:
        path = self.dump_dir
        if path is None:
            return
        try:
            if path.exists():
                for child in path.iterdir():
                    if child.is_file():
                        child.unlink()
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.warning("Could not prepare the recording dump directory %s", path, exc_info=True)
            self.dump_dir = None

    def _dump_packet(self, data: bytes) -> None:
        self._dumped.append(data)
        index = len(self._dumped) - 1
        if index == 0:
            meta = describe_segment(data)
            meta.update(describe_audio_track(data))
            meta["kind"] = "init"
            log.info(
                "Recording dump init %s bytes mp4a=%s rate=%s channels=%s aac_object=%s",
                meta.get("bytes"),
                meta.get("mp4a"),
                meta.get("sample_rate"),
                meta.get("channels"),
                meta.get("aac_object_type"),
            )
        else:
            meta = describe_fragment(data)
            meta["kind"] = "fragment"
            log.info(
                "Recording dump fragment %d %s bytes trafs=%s audio_traf=%s samples=%s",
                index,
                meta.get("bytes"),
                meta.get("traf_count"),
                meta.get("has_audio_traf"),
                [t.get("samples") for t in meta.get("trafs") or []],
            )
        self._dump_meta.append(meta)
        path = self.dump_dir
        if path is None:
            return
        name = "00-init.mp4" if index == 0 else f"{index:02d}-fragment.m4s"
        try:
            (path / name).write_bytes(data)
        except OSError:
            log.warning("Could not write recording dump %s", name, exc_info=True)

    def _finalize_dump(self) -> None:
        if not self._dumped:
            return
        combined = b"".join(self._dumped)
        report: dict[str, Any] = {
            "packets": len(self._dumped),
            "audio_requested": self.audio_requested,
            "audio_frames_written": self._audio_written,
            "init": self._dump_meta[0] if self._dump_meta else None,
            "fragments": [m for m in self._dump_meta if m.get("kind") == "fragment"],
            "fragments_with_audio_traf": sum(1 for m in self._dump_meta if m.get("has_audio_traf")),
        }
        path = self.dump_dir
        if path is not None:
            try:
                (path / "combined.mp4").write_bytes(combined)
            except OSError:
                log.warning("Could not write combined recording dump", exc_info=True)
                path = None
        if path is not None and combined:
            report.update(_probe_recording_dump(path / "combined.mp4"))
            try:
                (path / "session.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            except OSError:
                log.warning("Could not write recording dump session.json", exc_info=True)
        self.last_dump = report
        log.info(
            "Recording dump finished: packets=%s audio_frames=%s audio_packets=%s mean_volume=%s fragments_with_audio=%s",
            report.get("packets"),
            report.get("audio_frames_written"),
            report.get("audio_packets"),
            report.get("mean_volume_db"),
            report.get("fragments_with_audio_traf"),
        )


def _probe_recording_dump(path: Path) -> dict:
    """ffprobe + volumedetect on a dumped fMP4, for logs and session.json."""

    result: dict[str, Any] = {"audio_packets": 0, "video_packets": 0, "mean_volume_db": None, "max_volume_db": None, "silent": None}
    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-hide_banner",
                "-show_streams",
                "-show_packets",
                "-of",
                "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            check=False,
        )
        info = json.loads(probe.stdout or b"{}")
    except Exception:  # noqa: BLE001
        log.debug("ffprobe on the recording dump failed", exc_info=True)
        return result
    packets = info.get("packets") or []
    result["audio_packets"] = sum(1 for item in packets if item.get("codec_type") == "audio")
    result["video_packets"] = sum(1 for item in packets if item.get("codec_type") == "video")
    streams = []
    for item in info.get("streams") or []:
        streams.append(
            {
                "index": item.get("index"),
                "codec_type": item.get("codec_type"),
                "codec_name": item.get("codec_name"),
                "profile": item.get("profile"),
                "sample_rate": item.get("sample_rate"),
                "channels": item.get("channels"),
                "duration": item.get("duration"),
                "time_base": item.get("time_base"),
            }
        )
    result["streams"] = streams
    audio_times = [
        float(item.get("dts_time") or item.get("pts_time") or 0)
        for item in packets
        if item.get("codec_type") == "audio"
    ]
    video_times = [
        float(item.get("dts_time") or item.get("pts_time") or 0)
        for item in packets
        if item.get("codec_type") == "video"
    ]
    if audio_times:
        result["audio_pts"] = {"start": min(audio_times), "end": max(audio_times)}
    if video_times:
        result["video_pts"] = {"start": min(video_times), "end": max(video_times)}
    try:
        volume = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=8,
            check=False,
        )
        text = (volume.stderr or b"").decode("utf-8", "replace")
        for line in text.splitlines():
            if "mean_volume:" in line:
                result["mean_volume_db"] = float(line.rsplit(":", 1)[1].strip().split()[0])
            elif "max_volume:" in line:
                result["max_volume_db"] = float(line.rsplit(":", 1)[1].strip().split()[0])
    except Exception:  # noqa: BLE001
        log.debug("volumedetect on the recording dump failed", exc_info=True)
    mean = result.get("mean_volume_db")
    result["silent"] = mean is None or mean <= -80.0 or result["audio_packets"] == 0
    return result


def _read_box(stream) -> bytes | None:
    """Read one top-level MP4 box from a binary stream. None at EOF."""

    header = _read_exact(stream, 8)
    if header is None:
        return None
    size = int.from_bytes(header[:4], "big")
    if size == 1:
        extra = _read_exact(stream, 8)
        if extra is None:
            return None
        header += extra
        size = int.from_bytes(header[8:16], "big")
    if size < len(header):
        return None
    # A 4 s 1600 kbit/s fragment is about 800 KiB; cap well above that.
    if size > 16 * 1024 * 1024:
        log.warning("Dropping an oversized MP4 box (%s bytes)", size)
        return None
    body = _read_exact(stream, size - len(header))
    if body is None:
        return None
    return header + body


def _read_exact(stream, count: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < count:
        chunk = stream.read(count - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)
