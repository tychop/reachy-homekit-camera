"""Absolute look angles and gates for sound and motion.

`look_at_image` / `look_at_world` stack a new pose on the current one.
In the 0.1.5 log the measured yaw walked to −170°…95° while the patrol
points are ±25°. With detection off the patrol stayed inside −24°…22°,
so the Euler reader is right. The overshoot was real accumulation.
"""

from __future__ import annotations

from reachy_sentry.doa import doa_to_yaw

HEAD_YAW_LIMIT_DEG = 35.0
PITCH_MIN_DEG = -10.0
PITCH_MAX_DEG = 15.0
TURN_S = 1.0
ANTENNA_S = 1.0
ANTENNA_DEG = 15.0
DETECTION_DWELL_S = 2.0
SOUND_SUSTAIN_S = 1.5
SOUND_WINDOW_S = 2.0
SOUND_GAP_S = 0.55
SOUND_COOLDOWN_S = 10.0
SOUND_SPREAD_DEG = 25.0
MOTION_FRAMES = 3
FRAME_FRACTION = 0.60


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def absolute_look(
    current_yaw: float,
    current_pitch: float,
    offset_yaw: float,
    offset_pitch: float,
    yaw_min: float = -HEAD_YAW_LIMIT_DEG,
    yaw_max: float = HEAD_YAW_LIMIT_DEG,
) -> tuple[float, float]:
    """One absolute head pose: the current angle plus the offset, then clamped."""

    yaw = clamp(current_yaw + offset_yaw, yaw_min, yaw_max)
    pitch = clamp(current_pitch + offset_pitch, PITCH_MIN_DEG, PITCH_MAX_DEG)
    return yaw, pitch


def whole_frame(bbox: list[int] | None, width: int, height: int) -> bool:
    if not bbox or width <= 0 or height <= 0:
        return False
    area = bbox[2] * bbox[3]
    if area / float(width * height) > FRAME_FRACTION:
        return True
    return bbox[2] / float(width) > 0.75 and bbox[3] / float(height) > 0.75


class SoundTurnGate:
    """Only sustained speech with a stable direction."""

    def __init__(self) -> None:
        self.samples: list[tuple[float, float]] = []
        self.last_turn: float | None = None

    def note_turn(self, mono: float) -> None:
        self.last_turn = mono
        self.samples.clear()

    def consider(
        self,
        mono: float,
        speech: bool,
        doa_rad: float | None,
        moving: bool,
        loud: bool = False,
    ) -> float | None:
        """Direction in degrees, or None.

        A tick counts while the daemon reports speech, or while the microphone
        level says the room is loud. The direction is the array's current angle.
        Short ticks fall out of the window. A gap longer than `SOUND_GAP_S`
        breaks the run.
        """

        if moving:
            self.samples.clear()
            return None
        if self.last_turn is not None and mono - self.last_turn < SOUND_COOLDOWN_S:
            self.samples.clear()
            return None
        self.samples = [(t, angle) for t, angle in self.samples if mono - t <= SOUND_WINDOW_S]
        if self.samples and mono - self.samples[-1][0] > SOUND_GAP_S:
            self.samples.clear()
        if doa_rad is None or not (speech or loud):
            return None
        self.samples.append((mono, doa_to_yaw(doa_rad).desired_yaw_deg))
        if self.samples[-1][0] - self.samples[0][0] < SOUND_SUSTAIN_S:
            return None
        angles = [angle for _, angle in self.samples]
        if max(angles) - min(angles) > SOUND_SPREAD_DEG:
            return None
        self.samples.clear()
        return sum(angles) / len(angles)


class SoundHabituation:
    """Ignore a sound that keeps coming from the same world direction (a TV, a radio).

    Every accepted or ignored turn toward a direction is remembered for
    `window_s`. Once `limit` of them lie within `spread_deg`, that direction no
    longer turns the head, for as long as it keeps sounding.
    """

    def __init__(self, limit: int = 3, window_s: float = 180.0, spread_deg: float = 20.0) -> None:
        self.limit = int(limit)
        self.window_s = float(window_s)
        self.spread_deg = float(spread_deg)
        self.turns: list[tuple[float, float]] = []

    def repeated(self, mono: float, world_yaw: float) -> bool:
        self.turns = [(t, yaw) for t, yaw in self.turns if mono - t <= self.window_s]
        if self.limit <= 0:
            return False
        near = sum(1 for _, yaw in self.turns if abs(yaw - world_yaw) <= self.spread_deg)
        self.turns.append((mono, float(world_yaw)))
        return near >= self.limit


class MotionPersist:
    def __init__(self, frames: int = MOTION_FRAMES) -> None:
        self.frames = frames
        self.streak = 0

    def push(self, localized: bool) -> bool:
        self.streak = self.streak + 1 if localized else 0
        return self.streak >= self.frames
