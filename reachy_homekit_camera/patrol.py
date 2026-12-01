"""Periodic look-arounds. Each pose is yaw and pitch in degrees, like `create_head_pose`."""

from __future__ import annotations

from dataclasses import dataclass, replace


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
        self.listener = None
        # Optional (from_yaw, pose) -> move seconds, so a long turn is never fast.
        self.duration_fn = None

    def _emit(self, event: dict) -> None:
        listener = self.listener
        if listener is None:
            return
        try:
            listener(event)
        except Exception:  # noqa: BLE001 - logging must not stop the move
            pass

    def defer(self, now: float, seconds: float) -> None:
        before = self.next_mono
        self.next_mono = max(self.next_mono, float(now) + max(0.0, seconds))
        if self.next_mono != before:
            self._emit({"event": "defer", "at_mono": float(now), "seconds": float(seconds), "next_mono": self.next_mono})

    def resume_near(self, now: float, yaw: float | None) -> None:
        """Continue from the stop closest to `yaw`, right away (after tracking a person)."""

        if self.poses and yaw is not None:
            start = self.index % len(self.poses)
            order = [(start + step) % len(self.poses) for step in range(len(self.poses))]
            self.index = min(order, key=lambda i: abs(self.poses[i].yaw_deg - float(yaw)))
        self.next_mono = float(now)
        self._emit({"event": "resume", "at_mono": float(now), "index": self.index, "from_yaw_deg": yaw})

    def due(self, now: float, current_yaw: float | None = None) -> Pose | None:
        if not self.poses or now < self.next_mono:
            return None
        pose = self.poses[self.index % len(self.poses)]
        if self.duration_fn is not None:
            pose = replace(pose, duration_s=float(self.duration_fn(current_yaw, pose)))
        taken = self.index
        self.index += 1
        self.next_mono = float(now) + pose.duration_s + pose.hold_s + self.interval_s
        self._emit(
            {
                "event": "waypoint",
                "index": taken,
                "yaw_deg": pose.yaw_deg,
                "pitch_deg": pose.pitch_deg,
                "body_yaw_deg": pose.body_yaw_deg,
                "duration_s": pose.duration_s,
                "hold_s": pose.hold_s,
                "next_mono": self.next_mono,
            }
        )
        return pose
