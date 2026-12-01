"""Periodieke kijkrondes. Elke pose is yaw/pitch in graden, zoals `create_head_pose`."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Pose:
    yaw_deg: float
    pitch_deg: float
    body_yaw_deg: float | None
    duration_s: float
    hold_s: float


class Patrol:
    def __init__(self, poses: list[Pose], interval_s: float) -> None:
        self.poses = list(poses)
        self.interval_s = max(0.0, float(interval_s))
        self.index = 0
        self.next_mono = 0.0

    def defer(self, now: float, seconds: float) -> None:
        self.next_mono = max(self.next_mono, float(now) + max(0.0, seconds))

    def due(self, now: float) -> Pose | None:
        if not self.poses or now < self.next_mono:
            return None
        pose = self.poses[self.index % len(self.poses)]
        self.index += 1
        self.next_mono = float(now) + pose.duration_s + pose.hold_s + self.interval_s
        return pose
