"""One H.264 chain: prebuffer, fMP4 fragments for HKSV, annex-B for live view."""

from __future__ import annotations

import queue
import threading

from reachy_homekit_camera.fmp4 import FrameSample, au_to_avcc, build_fragment, build_init_segment
from reachy_homekit_camera.prebuffer import AccessUnit, Prebuffer

TIMESCALE = 90_000


class Pipeline:
    def __init__(self, fps: int, prebuffer_s: float, fragment_s: float, width: int, height: int) -> None:
        self.fps = max(1, int(fps))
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
        self._record: list[queue.Queue[bytes | None]] = []

    def push(self, unit: AccessUnit) -> None:
        with self._lock:
            self.prebuffer.add(unit)
            if unit.sps:
                self._sps = unit.sps
            if unit.pps:
                self._pps = unit.pps
            if self.init_segment is None and self._sps and self._pps:
                self.init_segment = build_init_segment(self._sps, self._pps, self.width, self.height)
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

    def subscribe_recording(self) -> tuple[bytes | None, list[bytes], queue.Queue[bytes | None]]:
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=16)
        with self._lock:
            init = self.init_segment
            preroll = self._mux(self.prebuffer.snapshot())
            self._record.append(q)
        return init, preroll, q

    def unsubscribe_recording(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._record:
                self._record.remove(q)
            _offer(q, None)

    def close(self) -> None:
        with self._lock:
            if self._pending and self.init_segment is not None:
                self._flush_locked()
            for q in self._live + self._record:
                _offer(q, None)
            self._live.clear()
            self._record.clear()

    def _flush_locked(self) -> None:
        units = self._pending
        self._pending = []
        self._pending_s = 0.0
        if not units:
            return
        fragment = self._mux(units)
        for subscriber in self._record:
            for piece in fragment:
                _offer(subscriber, piece)

    def _mux(self, units: list[AccessUnit]) -> list[bytes]:
        if not units or self.init_segment is None:
            return []
        samples = [
            FrameSample(au_to_avcc(unit.nals), self._frame_ticks, unit.is_keyframe) for unit in units
        ]
        fragment = build_fragment(self._sequence, self._base, samples)
        self._sequence += 1
        self._base += self._frame_ticks * len(units)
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
