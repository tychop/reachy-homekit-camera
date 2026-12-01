"""Ring of recent H.264 access units, the prebuffer HKSV wants before the event."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class AccessUnit:
    annexb: bytes
    nals: tuple[bytes, ...]
    is_keyframe: bool
    t: float
    duration_s: float
    sps: bytes | None = None
    pps: bytes | None = None


class Prebuffer:
    def __init__(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("seconds moet ≥ 0 zijn.")
        self.seconds = float(seconds)
        self._items: deque[AccessUnit] = deque()

    def __len__(self) -> int:
        return len(self._items)

    def add(self, unit: AccessUnit) -> None:
        self._items.append(unit)
        cutoff = unit.t - self.seconds
        while self._items and self._items[0].t < cutoff:
            self._items.popleft()

    def snapshot(self) -> list[AccessUnit]:
        """Units inside the window, starting at the oldest keyframe in it.

        Without a keyframe the list is empty: a recording must be able to start on an IDR.
        """

        items = list(self._items)
        for index, unit in enumerate(items):
            if unit.is_keyframe:
                return items[index:]
        return []

    def duration(self) -> float:
        shot = self.snapshot()
        if not shot:
            return 0.0
        return shot[-1].t - shot[0].t + shot[-1].duration_s
