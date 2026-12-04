"""Robot adapter. The SDK methods called here are in the Pollen docs.

If the installed SDK does not have one, the call path catches that and falls
back. `enable_motors` before `wake_up` (Pollen troubleshooting: wake_up plays
the sound but does not enable torque), `look_at_world` / `look_at_image` /
`goto_target` / `create_head_pose` / `goto_sleep` / `media.get_frame` /
`media.get_DoA` / `media.play_sound` are documented. REST:
`POST /api/motors/set_mode/enabled` and `GET /api/motors/status`. Also
`GET /api/state/doa` comes from the official direction-of-arrival example
(`angle`, `speech_detected`). `GET /api/daemon/status` →
`backend_status.motor_control_mode` comes from the Home Assistant integration
docs (awake = enabled or gravity_compensation).
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import numpy as np

log = logging.getLogger("reachy_sentry.robot")


class RobotError(RuntimeError):
    pass


class MoveGate:
    """One move at a time, outside the camera loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.busy = False

    def submit(self, fn) -> bool:
        with self._lock:
            if self.busy:
                return False
            self.busy = True

        def run() -> None:
            try:
                fn()
            except Exception:  # noqa: BLE001 - a hardware error must not kill the loop
                log.exception("Move failed")
            finally:
                with self._lock:
                    self.busy = False

        threading.Thread(target=run, name="reachy-move", daemon=True).start()
        return True


class MockRobot:
    """A waking camera and head, without hardware. Frames are BGR uint8."""

    def __init__(self, width: int = 640, height: int = 480) -> None:
        self.width = width
        self.height = height
        self.awake = True
        self.yaw_deg = 0.0
        self.pitch_deg = 0.0
        self.z_mm = 0.0
        self.antennas_deg = [0.0, 0.0]
        self.events: list[str] = []
        self.sounds: list[str] = []
        self._lock = threading.Lock()
        self._motion_until = 0.0
        self._speech: tuple[float, bool] | None = None
        self.face = "known"
        self.host = "mock"

    def wake(self) -> None:
        with self._lock:
            self.awake = True
            self.events.append("wake")

    def sleep(self) -> None:
        with self._lock:
            self.awake = False
            self.events.append("sleep")

    def is_awake(self) -> bool | None:
        return self.awake

    def goto_pose(
        self,
        yaw_deg: float,
        pitch_deg: float,
        body_yaw_deg: float | None,
        duration_s: float,
        z_mm: float | None = None,
    ) -> None:
        with self._lock:
            self.yaw_deg = yaw_deg
            self.pitch_deg = pitch_deg
            if z_mm is not None:
                self.z_mm = float(z_mm)
            self.events.append(f"pose:{yaw_deg:.1f}")

    def look_at_sound(self, angle_rad: float, duration_s: float) -> None:
        from reachy_sentry.doa import doa_to_yaw

        target = doa_to_yaw(angle_rad)
        self.goto_pose(target.head_yaw_deg, 0.0, target.body_yaw_deg, duration_s)
        with self._lock:
            self.events.append(f"sound:{angle_rad:.3f}")

    def look_at_pixel(self, u: int, v: int, duration_s: float, frame_w: int, frame_h: int) -> None:
        from reachy_sentry.doa import offset_to_yaw_pitch

        cx = (u / max(1, frame_w - 1)) * 2 - 1
        cy = (v / max(1, frame_h - 1)) * 2 - 1
        yaw, pitch = offset_to_yaw_pitch(cx, cy)
        self.goto_pose(yaw, pitch, None, duration_s)
        with self._lock:
            self.events.append(f"pixel:{u},{v}")

    def play_sound(self, path: str) -> None:
        with self._lock:
            self.sounds.append(path)
            self.events.append("soundfile")

    def wiggle_antennas(self) -> None:
        with self._lock:
            self.events.append("antennas")

    def move_antennas_deg(self, antennas_deg: list[float], duration_s: float) -> None:
        with self._lock:
            self.antennas_deg = [float(value) for value in antennas_deg]
            self.events.append("antennas")

    def get_frame(self):
        with self._lock:
            if not self.awake:
                return None
            yaw = self.yaw_deg
            motion = time.monotonic() < self._motion_until
            face = self.face
        image = np.zeros((self.height, self.width, 3), dtype=np.uint8)
        image[:] = (32, 40, 34)
        shift = int(max(-200, min(200, yaw * 3)))
        x = int(self.width * 0.15) + shift
        x = max(0, min(self.width - 30, x))
        image[40:200, x : x + 18] = (70, 90, 60)
        if face == "known":
            image[180:300, 250:390] = (190, 150, 120)
            image[200:230, 280:310] = (250, 250, 250)
            image[200:230, 340:370] = (250, 250, 250)
            image[250:270, 300:350] = (40, 30, 30)
        else:
            image[170:320, 220:420] = (40, 40, 180)
            image[180:300, 230:280] = (10, 10, 10)
        if motion:
            # A large patch, otherwise it misses the sensitivity threshold.
            if int(time.monotonic() * 3) % 2:
                image[40:420, 40:260] = (20, 30, 220)
            else:
                image[40:420, 380:600] = (20, 30, 220)
        return image

    def get_doa(self) -> tuple[float, bool] | None:
        with self._lock:
            return self._speech

    def poke_motion(self, seconds: float = 2.0) -> None:
        with self._lock:
            self._motion_until = time.monotonic() + seconds

    def poke_speech(self, angle_rad: float, seconds: float = 1.5) -> None:
        with self._lock:
            self._speech = (angle_rad, True)
            self._speech_until = time.monotonic() + seconds

    def clear_speech_if_expired(self) -> None:
        with self._lock:
            until = getattr(self, "_speech_until", 0.0)
            if time.monotonic() > until:
                self._speech = None

    def sample_pose(self) -> dict | None:
        with self._lock:
            return {
                "roll_deg": 0.0,
                "pitch_deg": self.pitch_deg,
                "yaw_deg": self.yaw_deg,
                "z_mm": self.z_mm,
                "body_yaw_deg": None,
                "body_yaw_source": None,
            }


class SdkRobot:
    """Thin wrapper around an already connected `ReachyMini` from `ReachyMiniApp.run`."""

    def __init__(self, mini: Any, base_url: str) -> None:
        self.mini = mini
        self.base_url = base_url.rstrip("/")
        self.host = base_url
        self._doa_at = 0.0
        self._doa: tuple[float, bool] | None = None
        self.motion_trace = None

    def wake(self) -> None:
        """Enable torque, then the wake pose. Otherwise you only hear the sound."""

        self._enable_motors()
        try:
            self.mini.wake_up()
        except Exception as exc:  # noqa: BLE001
            self._trace_failure("wake", exc)
            raise
        self._trace(
            {"kind": "sound", "which": "wake_up.wav", "reason": "sdk wake_up plays wake_up.wav"},
            "sound wake_up.wav reason=sdk wake_up",
        )
        mode = read_motor_mode(self.base_url)
        if mode == "disabled":
            log.error(
                "motor_control_mode is still disabled after enable_motors + wake_up. "
                "The head stays in the sleep pose and the camera looks into the body."
            )
        else:
            log.info("motor_control_mode after wake: %s", mode)

    def _enable_motors(self) -> None:
        url = f"{self.base_url}/api/motors/set_mode/enabled"
        if not post_json(url, {}):
            log.warning("POST %s failed", url)
        enable = getattr(self.mini, "enable_motors", None)
        if not callable(enable):
            log.warning("SDK has no enable_motors(); only the REST mode was set")
            return
        try:
            enable()
        except Exception:  # noqa: BLE001
            log.exception("enable_motors() failed")

    def sleep(self) -> None:
        try:
            self.mini.goto_sleep()
        except Exception as exc:  # noqa: BLE001
            self._trace_failure("sleep", exc)
            raise
        self._trace(
            {"kind": "sound", "which": "go_sleep.wav", "reason": "sdk goto_sleep plays go_sleep.wav"},
            "sound go_sleep.wav reason=sdk goto_sleep",
        )

    def is_awake(self) -> bool | None:
        return read_awake(self.base_url)

    def goto_pose(
        self,
        yaw_deg: float,
        pitch_deg: float,
        body_yaw_deg: float | None,
        duration_s: float,
        z_mm: float | None = None,
    ) -> None:
        pose = _head_pose(yaw_deg, pitch_deg, z_mm)
        body = None if body_yaw_deg is None else math.radians(body_yaw_deg)
        try:
            _goto_target(self.mini, pose, body, duration_s)
        except Exception as exc:  # noqa: BLE001
            if _late_move_tick(exc):
                self._recovered_goto("goto", exc)
                return
            self._trace_failure("goto", exc)
            raise

    def look_at_sound(self, angle_rad: float, duration_s: float) -> None:
        """Official direction-of-arrival example: head point [sin θ, cos θ, 0], then `look_at_world`."""

        try:
            point = [math.sin(angle_rad), math.cos(angle_rad), 0.0]
            world = point
            get_pose = getattr(self.mini, "get_current_head_pose", None)
            if get_pose is not None:
                current = get_pose()
                rotation = current[:3, :3]
                world = [
                    float(rotation[0, 0] * point[0] + rotation[0, 1] * point[1]),
                    float(rotation[1, 0] * point[0] + rotation[1, 1] * point[1]),
                    float(rotation[2, 0] * point[0] + rotation[2, 1] * point[1]),
                ]
            self.mini.look_at_world(world[0], world[1], world[2], duration=duration_s)
            return
        except Exception as exc:  # noqa: BLE001
            self._trace_failure("sound-turn", exc)
            log.exception("look_at_world failed, falling back to yaw")
        from reachy_sentry.doa import doa_to_yaw

        target = doa_to_yaw(angle_rad)
        self.goto_pose(target.head_yaw_deg, 0.0, target.body_yaw_deg, duration_s)

    def look_at_pixel(self, u: int, v: int, duration_s: float, frame_w: int, frame_h: int) -> None:
        try:
            self.mini.look_at_image(int(u), int(v), duration=duration_s)
            return
        except Exception as exc:  # noqa: BLE001
            self._trace_failure("detector", exc)
            log.info("look_at_image is unavailable, falling back to yaw/pitch")
        from reachy_sentry.doa import offset_to_yaw_pitch

        cx = (u / max(1, frame_w - 1)) * 2 - 1
        cy = (v / max(1, frame_h - 1)) * 2 - 1
        yaw, pitch = offset_to_yaw_pitch(cx, cy)
        self.goto_pose(yaw, pitch, None, duration_s)

    def play_sound(self, path: str) -> None:
        self.mini.media.play_sound(path)

    def wiggle_antennas(self) -> None:
        """Small antenna move, no sound. body_yaw=None so the body does not snap to 0."""

        from reachy_sentry.aiming import ANTENNA_DEG

        amp = math.radians(ANTENNA_DEG)
        self._move_antennas([amp, -amp], 0.5)
        time.sleep(0.05)
        self._move_antennas([0.0, 0.0], 0.5)

    def move_antennas_deg(self, antennas_deg: list[float], duration_s: float) -> None:
        self._move_antennas([math.radians(float(value)) for value in antennas_deg], duration_s)

    def _move_antennas(self, antennas: list[float], duration: float) -> None:
        duration = _move_duration(duration)
        try:
            self.mini.goto_target(antennas=antennas, duration=duration, body_yaw=None, method="minjerk")
        except (TypeError, ValueError):
            try:
                self.mini.goto_target(antennas=antennas, duration=duration, body_yaw=None)
            except Exception as exc:  # noqa: BLE001
                if _late_move_tick(exc):
                    self._recovered_goto("antennas", exc)
                    return
                self._trace_failure("antennas", exc)
                raise
        except Exception as exc:  # noqa: BLE001
            if _late_move_tick(exc):
                self._recovered_goto("antennas", exc)
                return
            self._trace_failure("antennas", exc)
            raise

    def sample_pose(self) -> dict | None:
        """Measured pose. The first joint is the yaw before the Stewart motors (SDK comment)."""

        roll = pitch = yaw = None
        z_mm = None
        pose_error = None
        getter = getattr(self.mini, "get_current_head_pose", None)
        if callable(getter):
            try:
                from reachy_sentry.motionlog import rpy_deg_from_matrix

                matrix = getter()
                roll, pitch, yaw = rpy_deg_from_matrix(matrix)
                z_mm = float(matrix[2, 3]) * 1000.0
            except Exception as exc:  # noqa: BLE001
                pose_error = f"{type(exc).__name__}: {exc}"
        body = None
        joints = None
        antennas = None
        joint_getter = getattr(self.mini, "get_current_joint_positions", None)
        if callable(joint_getter):
            try:
                head, antenna_positions = joint_getter()
                joints = [float(value) for value in head]
                antennas = [float(value) for value in antenna_positions]
                if joints:
                    body = math.degrees(joints[0])
            except Exception as exc:  # noqa: BLE001
                pose_error = f"{type(exc).__name__}: {exc}"
        if roll is None and body is None and pose_error is None:
            return None
        return {
            "roll_deg": roll,
            "pitch_deg": pitch,
            "yaw_deg": yaw,
            "z_mm": z_mm,
            "body_yaw_deg": body,
            "body_yaw_source": "get_current_joint_positions()[0] rad, SDK comment: yaw before the Stewart platform",
            "head_joints_rad": joints,
            "antennas_rad": antennas,
            "error": pose_error,
        }

    def _trace(self, record: dict, summary: str | None = None) -> None:
        tracer = getattr(self, "motion_trace", None)
        if tracer is None:
            return
        try:
            tracer(record, summary)
        except Exception:  # noqa: BLE001
            log.debug("motion trace failed", exc_info=True)

    def _recovered_goto(self, source: str, exc: BaseException) -> None:
        """The daemon raises this when the clock is read just past duration. The pose is already there."""

        text = f"{type(exc).__name__}: {exc}"
        self._trace(
            {"kind": "goto", "source": source, "recovered": True, "error": text},
            f"goto recovered {source}: the move ended just after its duration",
        )

    def _trace_failure(self, source: str, exc: BaseException) -> None:
        text = f"{type(exc).__name__}: {exc}"
        from reachy_sentry.motionlog import is_ik_error

        kind = "ik" if is_ik_error(text) else "exception"
        self._trace({"kind": kind, "source": source, "error": text}, f"{kind} {source}: {text}")

    def get_frame(self):
        media = getattr(self.mini, "media", None)
        if media is None or not hasattr(media, "get_frame"):
            return None
        try:
            return media.get_frame()
        except Exception:  # noqa: BLE001
            log.debug("get_frame failed", exc_info=True)
            return None

    def get_doa(self) -> tuple[float, bool] | None:
        media = getattr(self.mini, "media", None)
        if media is not None and hasattr(media, "get_DoA"):
            try:
                value = media.get_DoA()
            except Exception:  # noqa: BLE001
                value = None
            parsed = _parse_doa(value)
            if parsed is not None:
                return parsed
        now = time.monotonic()
        if now - self._doa_at < 0.4:
            return self._doa
        self._doa_at = now
        self._doa = read_doa(self.base_url)
        return self._doa


def _parse_doa(value) -> tuple[float, bool] | None:
    if not value:
        return None
    try:
        angle, speech = value
        return float(angle), bool(speech)
    except (TypeError, ValueError):
        return None


def _head_pose(yaw_deg: float, pitch_deg: float, z_mm: float | None = None):
    from reachy_mini.utils import create_head_pose

    # create_head_pose z is meters. z_mm omitted keeps the function default, which is 0.
    z = None if z_mm is None else float(z_mm) / 1000.0
    if z is None:
        return create_head_pose(yaw=yaw_deg, pitch=pitch_deg, degrees=True)
    return create_head_pose(z=z, yaw=yaw_deg, pitch=pitch_deg, degrees=True)


def _move_duration(duration: float) -> float:
    """A duration outside (0, …] makes the daemon raise `time value is out of range [0,1]`."""

    if not math.isfinite(duration) or duration <= 0:
        return 0.5
    return max(0.25, min(float(duration), 5.0))


def _late_move_tick(exc: BaseException) -> bool:
    return "time value is out of range" in str(exc)


def _goto_target(mini, pose, body_yaw, duration: float) -> None:
    kwargs = {"head": pose, "duration": _move_duration(duration), "body_yaw": body_yaw}
    try:
        mini.goto_target(method="minjerk", **kwargs)
        return
    except (TypeError, ValueError):
        log.info("goto_target rejected method='minjerk', trying the enum")
    try:
        from reachy_mini.utils.interpolation import InterpolationTechnique

        mini.goto_target(method=InterpolationTechnique.MIN_JERK, **kwargs)
    except Exception:  # noqa: BLE001
        mini.goto_target(**kwargs)


def read_json(url: str, timeout: float = 0.8):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None


def read_doa(base_url: str) -> tuple[float, bool] | None:
    data = read_json(f"{base_url}/api/state/doa", timeout=0.4)
    if not isinstance(data, dict) or "angle" not in data:
        return None
    try:
        return float(data["angle"]), bool(data.get("speech_detected"))
    except (TypeError, ValueError):
        return None


def post_json(url: str, payload: dict, timeout: float = 2.0) -> bool:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= getattr(response, "status", 0) < 300
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def read_motor_mode(base_url: str) -> str | None:
    """`enabled`, `disabled` or `gravity_compensation`, or None if the daemon is silent."""

    motors = read_json(f"{base_url}/api/motors/status", timeout=0.6)
    if isinstance(motors, dict) and isinstance(motors.get("mode"), str):
        return motors["mode"]
    data = read_json(f"{base_url}/api/daemon/status", timeout=0.6)
    if not isinstance(data, dict):
        return None
    mode = (data.get("backend_status") or {}).get("motor_control_mode")
    return mode if isinstance(mode, str) else None


def read_awake(base_url: str) -> bool | None:
    mode = read_motor_mode(base_url)
    if mode is None:
        return None
    return mode in {"enabled", "gravity_compensation"}
