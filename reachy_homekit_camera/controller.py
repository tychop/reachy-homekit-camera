"""One tick of the guard loop. Pure: no robot, no HomeKit, no threads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from reachy_homekit_camera.doa import doa_to_yaw, norm_to_pixel, offset_to_yaw_pitch
from reachy_homekit_camera.guard import Schedule, is_guarding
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


def _detector_why(decision: Decision) -> str:
    if not decision.guarding:
        return "not guarding"
    if decision.masked and decision.head is None:
        return "masked during own movement"
    head = decision.head
    if head is None:
        return "no turn: below threshold, inside the dead zone, or patrol is waiting"
    if head.kind == "sound":
        return "spraak buiten dode zone"
    if head.kind == "pixel":
        return "beeldzwaartepunt buiten dode zone"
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

    def set_switch(self, on: bool) -> None:
        self.switch_on = bool(on)

    def prime(self, robot_awake: bool | None) -> None:
        """Zet de vorige toestand op 'robot is wakker'.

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
    ) -> Decision:
        settings = self.settings
        schedule_open = settings.schedule.allows(now)
        guarding = is_guarding(self.switch_on, settings.schedule, now)
        wake = guarding and not self.was_guarding
        sleep = self.was_guarding and not guarding
        self.was_guarding = guarding

        if wake:
            self.mask.begin_movement(mono, settings.wake_mask_s)
            self.patrol.defer(mono, settings.patrol_interval_s)

        masked = self.mask.active(mono)
        visual = motion_score is not None and motion_score >= settings.threshold()
        speech_hit = bool(speech) and doa_rad is not None
        act = self.detection_enabled
        if not act:
            self.motion_until = 0.0
        detected = act and (visual or (speech_hit and settings.sound_triggers_motion)) and not masked

        rising = False
        if not guarding:
            self.motion_until = 0.0
        elif detected and mono >= self.motion_until:
            rising = True
            self.motion_until = mono + settings.motion_hold_s
        latched = guarding and mono < self.motion_until

        head: HeadCommand | None = None
        if guarding and not masked:
            head = self._choose_head(
                mono,
                visual=visual and act,
                speech_hit=speech_hit and act,
                cx=cx,
                cy=cy,
                doa_rad=doa_rad,
                frame_w=frame_w,
                frame_h=frame_h,
            )
            if head is not None:
                self.mask.begin_movement(mono, head.duration_s)
                self.patrol.defer(mono, head.duration_s)

        decision = Decision(
            guarding=guarding,
            schedule_open=schedule_open,
            wake=wake,
            sleep=sleep,
            motion_latched=latched,
            motion_rising=rising and guarding,
            suppressed=bool(visual or speech_hit) and masked and guarding,
            visual=visual,
            speech=speech_hit,
            masked=masked,
            head=head,
        )
        why = _detector_why(decision)
        if not self.detection_enabled and (visual or speech_hit):
            why = "detection off"
        self._trace_detector(
            decision,
            motion_score=motion_score,
            cx=cx,
            cy=cy,
            speech=speech_hit,
            doa_rad=doa_rad,
            bbox=bbox,
            region=region,
            why=why,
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
                }
            )
        except Exception:  # noqa: BLE001
            pass

    def _choose_head(
        self,
        mono: float,
        *,
        visual: bool,
        speech_hit: bool,
        cx: float | None,
        cy: float | None,
        doa_rad: float | None,
        frame_w: int,
        frame_h: int,
    ) -> HeadCommand | None:
        settings = self.settings
        if speech_hit and doa_rad is not None:
            target = doa_to_yaw(
                doa_rad,
                head_limit_deg=settings.head_yaw_limit_deg,
                body_limit_deg=settings.body_yaw_limit_deg,
            )
            if abs(target.desired_yaw_deg) >= settings.doa_deadzone_deg:
                return HeadCommand(
                    kind="sound",
                    duration_s=settings.look_duration_s,
                    yaw_deg=target.head_yaw_deg,
                    body_yaw_deg=target.body_yaw_deg,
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
                    duration_s=settings.look_duration_s,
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
