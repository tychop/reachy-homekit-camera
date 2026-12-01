"""Suppress HomeKit motion while the head itself is moving, plus a tail."""

from __future__ import annotations


class MotionMask:
    """Houdt een monotonic deadline bij. `now < deadline` betekent onderdrukt.

    The comparison is strict: at the exact end time an event is
    weer toegestaan.
    """

    def __init__(self, tail_s: float) -> None:
        if tail_s < 0:
            raise ValueError("tail_s moet ≥ 0 zijn.")
        self.tail_s = float(tail_s)
        self.blocked_until = 0.0

    def begin_movement(self, now: float, duration_s: float) -> float:
        """Extend the mask until this move ends, plus the tail."""

        until = float(now) + max(0.0, float(duration_s)) + self.tail_s
        if until > self.blocked_until:
            self.blocked_until = until
        return self.blocked_until

    def active(self, now: float) -> bool:
        return float(now) < self.blocked_until

    def allow(self, now: float, detected: bool) -> bool:
        return bool(detected) and not self.active(now)
