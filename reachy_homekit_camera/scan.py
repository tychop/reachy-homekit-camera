"""Scan the surroundings: a sweep over the whole safe yaw range, with pauses.

The 0.1.12 logs showed why the head seemed to look one way: the patrol had
four head-only stops at ±25° with 20 s in between, the body never turned, and
sound turns (about two a minute, mostly from one fixed source) kept pulling
the head back to the +35° clamp. The sweep below turns the body as well, so
the camera covers about 240° plus its field of view, and it stops at each
point long enough for motion detection to settle.
"""

from __future__ import annotations

from dataclasses import dataclass

from reachy_homekit_camera.patrol import Pose


@dataclass
class ScanConfig:
    enabled: bool = True
    yaw_min_deg: float = -120.0
    yaw_max_deg: float = 120.0
    step_deg: float = 40.0
    pitches_deg: tuple[float, ...] = (0.0, 8.0, -4.0)
    speed_deg_s: float = 30.0
    dwell_s: float = 3.0
    min_move_s: float = 0.8
    body_follow: bool = True
    body_limit_deg: float = 110.0
    body_follow_deg: float = 30.0


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def scan_stops(config: ScanConfig) -> list[float]:
    """Yaw stops from min to max, evenly spaced, never wider than `step_deg`."""

    low, high = sorted((float(config.yaw_min_deg), float(config.yaw_max_deg)))
    span = high - low
    if span <= 0:
        return [low]
    step = max(5.0, float(config.step_deg))
    count = max(1, int(-(-span // step)))
    return [round(low + span * index / count, 2) for index in range(count + 1)]


def scan_poses(config: ScanConfig) -> list[Pose]:
    """A ping-pong sweep (left to right and back), cycling the pitch at each stop."""

    stops = scan_stops(config)
    path = stops + stops[-2:0:-1] if len(stops) > 2 else stops
    pitches = list(config.pitches_deg) or [0.0]
    poses: list[Pose] = []
    for index, yaw in enumerate(path):
        previous = path[index - 1] if index else path[-1]
        move = abs(yaw - previous) / max(1.0, float(config.speed_deg_s))
        poses.append(
            Pose(
                yaw_deg=yaw,
                pitch_deg=float(pitches[index % len(pitches)]),
                body_yaw_deg=body_for(yaw, config) if config.body_follow else None,
                duration_s=max(float(config.min_move_s), move),
                hold_s=float(config.dwell_s),
            )
        )
    return poses


def body_for(yaw: float, config: ScanConfig) -> float:
    return clamp(float(yaw), -float(config.body_limit_deg), float(config.body_limit_deg))


def move_duration(from_yaw: float | None, to_yaw: float, config: ScanConfig, planned: float) -> float:
    """Keep the turn speed below `speed_deg_s`, also when the head starts somewhere else."""

    if from_yaw is None:
        return max(planned, float(config.min_move_s))
    needed = abs(float(to_yaw) - float(from_yaw)) / max(1.0, float(config.speed_deg_s))
    return min(5.0, max(planned, needed, float(config.min_move_s)))
