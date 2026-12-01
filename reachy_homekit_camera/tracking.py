"""Follow a person: keep the newest detection centered, give up after a pause."""

from __future__ import annotations

from dataclasses import dataclass

from reachy_homekit_camera.scan import ScanConfig, body_for, clamp


@dataclass
class TrackConfig:
    enabled: bool = True
    lost_s: float = 4.0
    deadzone: float = 0.12
    gain: float = 0.7
    move_s: float = 0.7
    visible_s: float = 1.5
    repeat_s: float = 60.0


class PersonTracker:
    """State only. The controller asks it what to do on every tick.

    A sighting only counts when its frame was captured after the last own move
    ended, so the box always refers to where the head is now.
    """

    def __init__(self, config: TrackConfig) -> None:
        self.config = config
        self.last_seen: float | None = None
        self.used_mono = -1.0
        self.active = False

    def tracking(self, mono: float) -> bool:
        return self.active and self.last_seen is not None and mono - self.last_seen <= self.config.lost_s

    def visible(self, mono: float) -> bool:
        return self.last_seen is not None and mono - self.last_seen <= self.config.visible_s

    def update(self, mono: float, sighting, analysed_mono: float, settled_mono: float):
        """Returns (fresh sighting or None, acquired, lost).

        `acquired` is True on the first sighting after not tracking, `lost`
        once when the person has been gone for `lost_s`.
        """

        was = self.active
        fresh = None
        if analysed_mono > self.used_mono and analysed_mono >= settled_mono:
            self.used_mono = analysed_mono
            if sighting is not None:
                fresh = sighting
                self.last_seen = mono
        acquired = fresh is not None and not was
        if fresh is not None:
            self.active = True
        lost = was and fresh is None and not self.tracking(mono)
        if lost:
            self.reset()
        return fresh, acquired, lost

    def reset(self) -> None:
        self.last_seen = None
        self.active = False


def split_yaw(
    target_yaw: float,
    body_yaw: float | None,
    scan: ScanConfig,
) -> tuple[float, float | None]:
    """World head yaw inside the scan range, plus a body yaw when the body should follow.

    The body only moves when the head would be more than `body_follow_deg`
    away from it, so small tracking corrections are head-only and quiet.
    """

    low, high = sorted((float(scan.yaw_min_deg), float(scan.yaw_max_deg)))
    yaw = clamp(float(target_yaw), low, high)
    if not scan.body_follow:
        return yaw, None
    current = 0.0 if body_yaw is None else float(body_yaw)
    if abs(yaw - current) <= float(scan.body_follow_deg):
        return yaw, None
    return yaw, body_for(yaw, scan)
