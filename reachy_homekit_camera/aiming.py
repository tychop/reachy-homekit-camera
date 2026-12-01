"""Absolute look angles and gates for sound and motion.

`look_at_image` / `look_at_world` stack a new pose on the current one.
In the 0.1.5 log the measured yaw walked to −170°…95° while the patrol
points are ±25°. With detection off the patrol stayed inside −24°…22°,
−24°…22°, dus de euler-uitlezing klopt. De overshoot was echte opbouw.
"""

from __future__ import annotations

from reachy_homekit_camera.doa import doa_to_yaw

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
) -> tuple[float, float]:
    """One absolute head pose: the current angle plus the offset, then clamped."""

    yaw = clamp(current_yaw + offset_yaw, -HEAD_YAW_LIMIT_DEG, HEAD_YAW_LIMIT_DEG)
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

    def consider(self, mono: float, speech: bool, doa_rad: float | None, moving: bool) -> float | None:
        """Offset in graden, of None.

        The daemon does not report a sound level, only `speech_detected`. A tick
        counts only while that flag is on. Short ticks fall out of the window.
        een gat groter dan `SOUND_GAP_S` breekt de reeks.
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
        if not speech or doa_rad is None:
            return None
        self.samples.append((mono, doa_to_yaw(doa_rad).desired_yaw_deg))
        if self.samples[-1][0] - self.samples[0][0] < SOUND_SUSTAIN_S:
            return None
        angles = [angle for _, angle in self.samples]
        if max(angles) - min(angles) > SOUND_SPREAD_DEG:
            return None
        self.samples.clear()
        return sum(angles) / len(angles)


class MotionPersist:
    def __init__(self, frames: int = MOTION_FRAMES) -> None:
        self.frames = frames
        self.streak = 0

    def push(self, localized: bool) -> bool:
        self.streak = self.streak + 1 if localized else 0
        return self.streak >= self.frames
