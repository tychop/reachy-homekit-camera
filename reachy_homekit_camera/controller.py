"""One tick of the guard loop. Pure: no robot, no HomeKit, no threads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from reachy_homekit_camera.aiming import (
    ANTENNA_S,
    DETECTION_DWELL_S,
    TURN_S,
    MotionPersist,
    SoundTurnGate,
    whole_frame,
)
from reachy_homekit_camera.doa import norm_to_pixel, offset_to_yaw_pitch
from reachy_homekit_camera.guard import Schedule, guard_reason, is_guarding
from reachy_homekit_camera.motion_mask import MotionMask
from reachy_homekit_camera.patrol import Patrol, Pose


@dataclass
class HeadCommand:
    kind: str
    duration_s: float
    yaw_deg: float = 0.0
    pitch_deg: float = 0.0
    body_yaw_deg: float | None = None
    doa_rad: float | None = None
    u: int | None = None
    v: int | None = None


@dataclass
class Decision:
    guarding: bool
    schedule_open: bool
    wake: bool
    sleep: bool
    motion_latched: bool
    motion_rising: bool
    suppressed: bool
    visual: bool
    speech: bool
    masked: bool
    head: HeadCommand | None
    notify_why: str = ""
    guard_reason: str | None = None


@dataclass
class GuardSettings:
    schedule: Schedule
    mask_tail_s: float = 0.7
    motion_hold_s: float = 8.0
    sensitivity: float = 0.55
    sound_triggers_motion: bool = True
    head_yaw_limit_deg: float = 40.0
    body_yaw_limit_deg: float = 160.0
    look_duration_s: float = 0.6
    doa_deadzone_deg: float = 8.0
    motion_deadzone: float = 0.18
    wake_mask_s: float = 4.0
    patrol_interval_s: float = 20.0
    poses: list[Pose] | None = None
    yaw_gain_deg: float = 35.0
    pitch_gain_deg: float = 20.0

    def threshold(self) -> float:
        """Higher sensitivity means a lower threshold on the mean absolute difference."""

        sensitivity = min(1.0, max(0.0, self.sensitivity))
        return 30.0 - sensitivity * 28.0


def _notify(
    *,
    guarding: bool,
    switch_on: bool,
    schedule_open: bool,
    detection_enabled: bool,
    masked: bool,
    visual_ready: bool,
    sound: bool,
    covers_frame: bool,
    unstable: bool,
) -> tuple[bool, str]:
    """HomeKit motion only for a local blob, and only while guarding.

    Guarding is the switch (nobody home) or an open schedule. Sound does not count.
    """

    if not switch_on and not schedule_open:
        return False, "guard off and outside the schedule"
    if not guarding:
        return False, "not guarding"
    if not detection_enabled:
        return False, "detection off"
    if masked and (visual_ready or sound or covers_frame or unstable):
        return False, "own movement"
    if visual_ready:
        return True, "local motion"
    if sound:
        return False, "sound only"
    if covers_frame:
        return False, "motion across the whole frame"
    if unstable:
        return False, "motion not stable yet"
    return False, "no motion"


def _detector_why(decision: Decision) -> str:
    if not decision.guarding:
        return "not guarding"
    if decision.masked and decision.head is None:
        return "masked during own movement"
    head = decision.head
    if head is None:
        return "no turn: below threshold, inside the dead zone, or patrol is waiting"
    if head.kind == "sound":
        return "speech outside the dead zone"
    if head.kind == "pixel":
        return "image centroid outside the dead zone"
    if head.kind == "pose":
        return "patrol waypoint"
    return head.kind


class GuardController:
    def __init__(self, settings: GuardSettings) -> None:
        self.settings = settings
        self.mask = MotionMask(settings.mask_tail_s)
        self.patrol = Patrol(settings.poses or [], settings.patrol_interval_s)
        self.switch_on = False
        self.detection_enabled = True
        self.was_guarding = False
        self.motion_until = 0.0
        self.sound_gate = SoundTurnGate()
        self.motion_persist = MotionPersist()

    def set_switch(self, on: bool) -> None:
        self.switch_on = bool(on)

    def prime(self, robot_awake: bool | None) -> None:
        """Remember whether the robot was already awake.

        The first tick is the difference from the desired guard state:
        awake but not guarding can sleep; asleep and guarding should wake;
        already awake and guarding does not play a second wake pose.
        """

        self.was_guarding = bool(robot_awake)

    def tick(
        self,
        now: datetime,
        mono: float,
        *,
        motion_score: float | None = None,
        cx: float | None = None,
        cy: float | None = None,
        speech: bool = False,
        doa_rad: float | None = None,
        frame_w: int = 640,
        frame_h: int = 480,
        bbox: list[int] | None = None,
        region: str | None = None,
        uniform: bool = False,
    ) -> Decision:
        settings = self.settings
        schedule_open = settings.schedule.allows(now)
        guarding = is_guarding(self.switch_on, settings.schedule, now)
        reason = guard_reason(self.switch_on, schedule_open)
        wake = guarding and not self.was_guarding
        sleep = self.was_guarding and not guarding
        self.was_guarding = guarding

        if wake:
            self.mask.begin_movement(mono, settings.wake_mask_s)
            self.patrol.defer(mono, settings.patrol_interval_s)

        masked = self.mask.active(mono)
        act = self.detection_enabled
        above = motion_score is not None and motion_score >= settings.threshold()
        covers_frame = whole_frame(bbox, frame_w, frame_h) or uniform
        localized = above and cx is not None and not covers_frame
        visual_ready = self.motion_persist.push(localized and act and not masked)
        speech_flag = bool(speech) and doa_rad is not None
        sound_offset = None
        if act and settings.sound_triggers_motion:
            sound_offset = self.sound_gate.consider(mono, speech_flag, doa_rad, moving=masked or not guarding)
        else:
            self.sound_gate.samples.clear()
        if not act:
            self.motion_until = 0.0
        notify, notify_why = _notify(
            guarding=guarding,
            switch_on=self.switch_on,
            schedule_open=schedule_open,
            detection_enabled=act,
            masked=masked,
            visual_ready=visual_ready,
            sound=sound_offset is not None,
            covers_frame=bool(covers_frame and above),
            unstable=bool(above and not visual_ready and not covers_frame),
        )
        # Sound turns the head, but never raises a HomeKit or detection event.
        rising = False
        if not notify:
            if not guarding or not act:
                self.motion_until = 0.0
        elif mono >= self.motion_until:
            rising = True
            self.motion_until = mono + settings.motion_hold_s
        latched = notify or (guarding and act and mono < self.motion_until)

        head: HeadCommand | None = None
        if guarding and not masked:
            head = self._choose_head(
                mono,
                visual=visual_ready and act,
                sound_offset=sound_offset if act else None,
                cx=cx,
                cy=cy,
                doa_rad=doa_rad,
                frame_w=frame_w,
                frame_h=frame_h,
            )
            if head is not None:
                if head.kind == "sound":
                    self.sound_gate.note_turn(mono)
                extra = 0.0 if head.kind == "pose" else ANTENNA_S
                dwell = 0.0 if head.kind == "pose" else DETECTION_DWELL_S
                self.mask.begin_movement(mono, head.duration_s + extra)
                self.patrol.defer(mono, head.duration_s + extra + dwell)

        decision = Decision(
            guarding=guarding,
            schedule_open=schedule_open,
            wake=wake,
            sleep=sleep,
            motion_latched=latched,
            motion_rising=rising and guarding,
            suppressed=bool(above or speech_flag) and masked and guarding,
            visual=visual_ready,
            speech=sound_offset is not None,
            masked=masked,
            head=head,
            notify_why=notify_why,
            guard_reason=reason,
        )
        why = _detector_why(decision)
        if not self.detection_enabled and (above or speech_flag):
            why = "detection off"
        elif covers_frame and above and (decision.head is None or decision.head.kind not in {"sound", "pixel"}):
            why = "motion across the whole frame"
        elif above and not visual_ready and act:
            why = "motion not stable yet"
        elif speech_flag and sound_offset is None and act and not masked:
            why = "sound too short or unstable"
        self._trace_detector(
            decision,
            motion_score=motion_score,
            cx=cx,
            cy=cy,
            speech=speech_flag,
            uniform=covers_frame,
            doa_rad=doa_rad,
            bbox=bbox,
            region=region,
            why=why,
            notify_why=notify_why,
            notify=notify,
        )
        return decision

    def _trace_detector(self, decision: Decision, **fields) -> None:
        tracer = getattr(self, "trace", None)
        if tracer is None:
            return
        head = decision.head
        if head is None and not decision.guarding and not decision.motion_rising and not decision.suppressed:
            return
        if head is None and decision.guarding and fields.get("motion_score") is None and not decision.masked:
            return
        try:
            tracer(
                {
                    "kind": "detector",
                    "motion_score": fields.get("motion_score"),
                    "cx": fields.get("cx"),
                    "cy": fields.get("cy"),
                    "speech": fields.get("speech"),
                    "doa_rad": fields.get("doa_rad"),
                    "uniform": fields.get("uniform"),
                    "bbox": fields.get("bbox"),
                    "region": fields.get("region"),
                    "detection_enabled": self.detection_enabled,
                    "guarding": decision.guarding,
                    "masked": decision.masked,
                    "suppressed": decision.suppressed,
                    "motion_rising": decision.motion_rising,
                    "chosen": None if head is None else head.kind,
                    "yaw_deg": None if head is None else head.yaw_deg,
                    "pitch_deg": None if head is None else head.pitch_deg,
                    "body_yaw_deg": None if head is None else head.body_yaw_deg,
                    "why": fields.get("why"),
                    "notify": fields.get("notify"),
                    "notify_why": fields.get("notify_why"),
                }
            )
        except Exception:  # noqa: BLE001
            pass

    def _choose_head(
        self,
        mono: float,
        *,
        visual: bool,
        sound_offset: float | None,
        cx: float | None,
        cy: float | None,
        doa_rad: float | None,
        frame_w: int,
        frame_h: int,
    ) -> HeadCommand | None:
        settings = self.settings
        if sound_offset is not None:
            yaw = sound_offset if abs(sound_offset) >= settings.doa_deadzone_deg else 0.0
            return HeadCommand(
                kind="sound",
                duration_s=TURN_S,
                yaw_deg=yaw,
                body_yaw_deg=None,
                doa_rad=doa_rad,
            )
        if visual and cx is not None and cy is not None:
            if abs(cx) >= settings.motion_deadzone or abs(cy) >= settings.motion_deadzone:
                yaw, pitch = offset_to_yaw_pitch(
                    cx, cy, settings.yaw_gain_deg, settings.pitch_gain_deg
                )
                u, v = norm_to_pixel(cx, cy, frame_w, frame_h)
                return HeadCommand(
                    kind="pixel",
                    duration_s=TURN_S,
                    yaw_deg=yaw,
                    pitch_deg=pitch,
                    u=u,
                    v=v,
                )
        pose = self.patrol.due(mono)
        if pose is None:
            return None
        return HeadCommand(
            kind="pose",
            duration_s=pose.duration_s,
            yaw_deg=pose.yaw_deg,
            pitch_deg=pose.pitch_deg,
            body_yaw_deg=pose.body_yaw_deg,
        )
