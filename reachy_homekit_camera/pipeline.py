"""One H.264 chain: prebuffer, fMP4 fragments for HKSV, annex-B for live view."""

from __future__ import annotations

import math
import queue
import threading
from collections import deque

from reachy_homekit_camera.audio import AAC_FRAME_SAMPLES, audio_specific_config
from reachy_homekit_camera.audio import AAC_SAMPLE_RATE as SAMPLE_RATE
from reachy_homekit_camera.fmp4 import (
    AudioTrack,
    FrameSample,
    au_to_avcc,
    build_fragment,
    build_init_segment,
)
from reachy_homekit_camera.prebuffer import AccessUnit, Prebuffer

TIMESCALE = 90_000


class _Recording:
    """One HKSV subscriber. `audio` decides which fragment variant it gets."""

    def __init__(self, audio: bool) -> None:
        self.queue: queue.Queue[bytes | None] = queue.Queue(maxsize=16)
        self.audio = audio


class Pipeline:
    def __init__(
        self,
        fps: int,
        prebuffer_s: float,
        fragment_s: float,
        width: int,
        height: int,
        audio: bool = False,
    ) -> None:
        self.fps = max(1, int(fps))
        self.audio_enabled = bool(audio)
        self._audio_track = AudioTrack(audio_specific_config(), SAMPLE_RATE, 1) if audio else None
        # Raw AAC frames: a ring for the preroll, and the ones not yet in a fragment.
        self._audio_ring: deque[bytes] = deque(maxlen=int(prebuffer_s * SAMPLE_RATE / AAC_FRAME_SAMPLES) + 8)
        self._audio_pending: list[bytes] = []
        self._audio_base = 0
        self.init_segment_av: bytes | None = None
        self.fragment_s = fragment_s
        self.width = width
        self.height = height
        self.prebuffer = Prebuffer(prebuffer_s)
        self._lock = threading.Lock()
        self._sps: bytes | None = None
        self._pps: bytes | None = None
        self.init_segment: bytes | None = None
        self._pending: list[AccessUnit] = []
        self._pending_s = 0.0
        self._sequence = 1
        self._base = 0
        self._frame_ticks = max(1, TIMESCALE // self.fps)
        self._live: list[queue.Queue[bytes | None]] = []
        self._record: list[_Recording] = []

    def push(self, unit: AccessUnit) -> None:
        with self._lock:
            self.prebuffer.add(unit)
            if unit.sps:
                self._sps = unit.sps
            if unit.pps:
                self._pps = unit.pps
            if self.init_segment is None and self._sps and self._pps:
                self.init_segment = build_init_segment(self._sps, self._pps, self.width, self.height)
                if self._audio_track is not None:
                    self.init_segment_av = build_init_segment(
                        self._sps, self._pps, self.width, self.height, self._audio_track
                    )
            for subscriber in self._live:
                _offer(subscriber, unit.annexb)
            if self.init_segment is None:
                return
            self._pending.append(unit)
            self._pending_s += unit.duration_s
            if self._pending_s >= self.fragment_s:
                self._flush_locked()

    def subscribe_live(self) -> tuple[queue.Queue[bytes | None], list[bytes]]:
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=180)
        with self._lock:
            prime = [unit.annexb for unit in self.prebuffer.snapshot()]
            self._live.append(q)
        return q, prime

    def unsubscribe_live(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._live:
                self._live.remove(q)

    def push_audio(self, frame: bytes) -> None:
        """One raw AAC-LC frame (1024 samples at 32 kHz)."""

        if not self.audio_enabled:
            return
        with self._lock:
            self._audio_ring.append(frame)
            self._audio_pending.append(frame)
            # Without a video fragment to flush into, do not let the list grow.
            if len(self._audio_pending) > self._audio_ring.maxlen * 2:
                del self._audio_pending[: -self._audio_ring.maxlen]

    @property
    def audio_ready(self) -> bool:
        return self.audio_enabled and self.init_segment_av is not None and len(self._audio_ring) > 0

    def recording_progress(self, audio: bool = False) -> dict:
        """Peek at whether a recording stream can start, without subscribing."""

        with self._lock:
            return self._recording_progress_locked(audio)

    def _recording_progress_locked(self, audio: bool) -> dict:
        with_audio = (not audio) or self.audio_ready
        if audio:
            init = self.init_segment_av if self.audio_ready else None
        else:
            init = self.init_segment
        units = self.prebuffer.snapshot()
        duration = sum(unit.duration_s for unit in units)
        ready = init is not None and with_audio and duration >= self.fragment_s - 1e-3
        return {
            "init": init is not None,
            "audio": with_audio,
            "has_mp4a": bool(init and b"mp4a" in init),
            "preroll_s": duration,
            "preroll_frames": len(units),
            "ready": ready,
        }

    def subscribe_recording(self, audio: bool = False, *, complete_fragments: bool = False):
        """Returns (init segment, preroll fragments, subscription).

        With `audio` the init segment has an AAC track and every fragment carries
        the matching audio samples. It falls back to video only while no audio
        has arrived yet, unless `complete_fragments` is set: then it waits for
        audio (returns no init) and only muxes keyframe-aligned fragments that
        are not longer than `fragment_s`. The subscription's `.queue` delivers
        the later fragments.
        """

        with self._lock:
            with_audio = bool(audio) and self.audio_ready
            subscription = _Recording(with_audio)
            # Start the audio clock where the video clock is, then run both on their own counts.
            self._audio_base = self._base * SAMPLE_RATE // TIMESCALE
            if complete_fragments and audio and not with_audio:
                init = None
                preroll = []
            else:
                init = self.init_segment_av if with_audio else self.init_segment
                units = self.prebuffer.snapshot()
                if complete_fragments:
                    chunks, leftover = _complete_fragments(units, self.fragment_s)
                    preroll = []
                    for chunk in chunks:
                        preroll.extend(self._mux(chunk, self._preroll_audio(chunk) if with_audio else None))
                    self._pending = leftover
                    self._pending_s = sum(unit.duration_s for unit in leftover)
                    # Audio for leftover stays pending; audio used in preroll is the matching tail.
                    if leftover:
                        self._audio_pending = []
                    else:
                        self._audio_pending = []
                else:
                    preroll = self._mux(units, self._preroll_audio(units) if with_audio else None)
                    self._pending = []
                    self._pending_s = 0.0
                    self._audio_pending = []
            self._record.append(subscription)
        return init, preroll, subscription

    def unsubscribe_recording(self, subscription: _Recording) -> None:
        with self._lock:
            if subscription in self._record:
                self._record.remove(subscription)
            _offer(subscription.queue, None)

    def close(self) -> None:
        with self._lock:
            if self._pending and self.init_segment is not None:
                self._flush_locked()
            for q in self._live + [item.queue for item in self._record]:
                _offer(q, None)
            self._live.clear()
            self._record.clear()

    def _flush_locked(self) -> None:
        units = self._pending
        self._pending = []
        self._pending_s = 0.0
        audio = self._audio_pending
        self._audio_pending = []
        if not units:
            return
        if any(item.audio for item in self._record) and audio:
            with_audio = self._mux(units, audio)
            video_only = self._mux(units, None, advance=False)
        else:
            with_audio = []
            video_only = self._mux(units, None)
        for subscription in self._record:
            for piece in with_audio if subscription.audio and with_audio else video_only:
                _offer(subscription.queue, piece)

    def _preroll_audio(self, units: list[AccessUnit]) -> list[bytes]:
        """The newest audio frames that cover as much time as the preroll video."""

        seconds = sum(unit.duration_s for unit in units)
        count = min(len(self._audio_ring), math.ceil(seconds * SAMPLE_RATE / AAC_FRAME_SAMPLES))
        frames = list(self._audio_ring)
        return frames[len(frames) - count :] if count else []

    def _mux(self, units: list[AccessUnit], audio: list[bytes] | None, advance: bool = True) -> list[bytes]:
        if not units or self.init_segment is None:
            return []
        samples = [
            FrameSample(au_to_avcc(unit.nals), self._frame_ticks, unit.is_keyframe) for unit in units
        ]
        audio_samples = [FrameSample(frame, AAC_FRAME_SAMPLES, True) for frame in audio or []]
        fragment = build_fragment(self._sequence, self._base, samples, self._audio_base, audio_samples)
        if advance:
            self._sequence += 1
            self._base += self._frame_ticks * len(units)
            self._audio_base += AAC_FRAME_SAMPLES * len(audio_samples)
        return [fragment] if fragment else []


def _offer(q: queue.Queue, item) -> None:
    try:
        q.put_nowait(item)
    except queue.Full:
        try:
            q.get_nowait()
        except queue.Empty:
            pass
        try:
            q.put_nowait(item)
        except queue.Full:
            pass


def _complete_fragments(units: list, fragment_s: float) -> tuple[list, list]:
    """Split keyframe-aligned units into fragments no longer than fragment_s.

    Leftover frames (shorter than one fragment) are returned for the pending list.
    """

    chunks: list[list] = []
    current: list = []
    current_s = 0.0
    limit = max(0.1, float(fragment_s))
    for unit in units:
        if current and unit.is_keyframe and current_s >= limit - 1e-3:
            chunks.append(current)
            current = []
            current_s = 0.0
        # Do not start a fragment that would already exceed the limit with this one frame.
        if current and current_s + unit.duration_s > limit + 1e-3 and current_s >= limit * 0.95:
            chunks.append(current)
            current = []
            current_s = 0.0
        current.append(unit)
        current_s += unit.duration_s
        if current_s >= limit - 1e-3:
            chunks.append(current)
            current = []
            current_s = 0.0
    return chunks, current
