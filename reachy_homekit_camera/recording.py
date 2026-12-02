"""Encode a HomeKit Secure Video recording at the size the home hub selected."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from reachy_homekit_camera.encoder import H264Encoder, ffmpeg_available
from reachy_homekit_camera.pipeline import Pipeline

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


class RecordingSession:
    """One on-demand ffmpeg encode that matches the selected recording size."""

    def __init__(
        self,
        frame_ring: FrameRing,
        source_width: int,
        source_height: int,
        source_fps: int,
        target: SelectedVideo,
        audio: bool = False,
        prebuffer_s: float = 4.0,
    ) -> None:
        self.frame_ring = frame_ring
        self.source_width = source_width
        self.source_height = source_height
        self.source_fps = source_fps
        self.target = target
        self.audio_requested = bool(audio)
        self.prebuffer_s = prebuffer_s
        gop = max(1, int(round(target.fps * target.iframe_interval_ms / 1000.0)))
        # Keep 8 s of encoded video so a 4 s keyframe-aligned preroll remains
        # after the ring slides past the first GOP.
        self.pipeline = Pipeline(
            target.fps,
            max(8.0, prebuffer_s, target.fragment_s * 2),
            target.fragment_s,
            target.width,
            target.height,
            audio=self.audio_requested,
        )
        self.encoder = H264Encoder(
            self.pipeline,
            target.width,
            target.height,
            target.fps,
            target.bitrate_kbps,
            gop,
            source_width=source_width,
            source_height=source_height,
            source_fps=source_fps,
            profile=target.profile,
            level=target.level,
            threads=1,
        )
        self._lock = threading.Lock()
        self._closed = False
        self._feeder: threading.Thread | None = None

    def start(self) -> bool:
        if not ffmpeg_available():
            log.warning("ffmpeg is missing; cannot encode a recording at the selected size")
            return False
        if not self.encoder.start():
            return False
        log.info(
            "Recording encode started: %dx%d@%d %s@L%s %d kbit/s, source %dx%d@%d, keyframe every %s ms, 1 thread",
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
        )
        # Feed the prebuffer at about 2x real time so the first fragment is ready
        # before the hub's timeout, without dumping every frame in one burst.
        preroll = self.frame_ring.snapshot()
        self._feeder = threading.Thread(target=self._feed, args=(preroll,), name="hksv-feed", daemon=True)
        self._feeder.start()
        return True

    def _feed(self, preroll: list) -> None:
        interval = 1.0 / max(1, self.source_fps * 2)
        for frame in preroll:
            if self._closed:
                return
            self.encoder.submit(frame)
            time.sleep(interval)
        if self._closed:
            return
        # Frames that arrived while the prebuffer was being sent, then live frames.
        seen = len(preroll)
        extra = self.frame_ring.snapshot()
        for frame in extra[seen:]:
            if self._closed:
                return
            self.encoder.submit(frame)
        self.frame_ring.listen(self.encoder.submit)

    def ready(self) -> dict:
        return self.pipeline.recording_progress(audio=self.audio_requested)

    def push_audio(self, frame: bytes) -> None:
        if self.audio_requested and not self._closed:
            self.pipeline.push_audio(frame)

    def subscribe(self):
        return self.pipeline.subscribe_recording(audio=self.audio_requested, complete_fragments=True)

    def unsubscribe(self, subscription) -> None:
        self.pipeline.unsubscribe_recording(subscription)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.frame_ring.unlisten(self.encoder.submit)
        self.encoder.stop()
        self.pipeline.close()
