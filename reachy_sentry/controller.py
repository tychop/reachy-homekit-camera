"""One tick of the guard loop. Pure: no robot, no HomeKit, no threads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from reachy_sentry.aiming import (
    ANTENNA_S,
    DETECTION_DWELL_S,
    TURN_S,
    MotionPersist,
    SoundHabituation,
    SoundTurnGate,
    whole_frame,
)
from reachy_sentry.doa import norm_to_pixel, offset_to_yaw_pitch
from reachy_sentry.sentry import Schedule, sentry_reason, is_sentry
from reachy_sentry.motion_mask import MotionMask
from reachy_sentry.patrol import Patrol, Pose
from reachy_sentry.patterns import Pattern, PatternPlayer, ResolvedStep
from reachy_sentry.scan import ScanConfig, move_duration
from reachy_sentry.tracking import PersonTracker, TrackConfig


@dataclass
class HeadCommand:
    kind: str
    duration_s: float
    yaw_deg: float = 0.0
    pitch_deg: float = 0.0
    body_yaw_deg: float | None = None
    antennas_deg: tuple[float, float] | None = None
    keep_yaw: bool = False
    keep_pitch: bool = False
    keep_body: bool = False
    z_mm: float | None = None
    keep_z: bool = True
    doa_rad: float | None = None
    u: int | None = None
    v: int | None = None
    wiggle: bool = False


@dataclass
class Decision:
    sentry: bool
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
    sentry_reason: str | None = None
    person: bool = False
    person_acquired: bool = False
    tracking: bool = False
    person_box: list[int] | None = None


@dataclass
class SentrySettings:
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
    scan: ScanConfig | None = None
    track: TrackConfig | None = None
    sound_repeat_limit: int = 3
    sound_repeat_window_s: float = 180.0
    sound_repeat_spread_deg: float = 20.0

    def threshold(self) -> float:
        """Higher sensitivity means a lower threshold on the mean absolute difference."""

        sensitivity = min(1.0, max(0.0, self.sensitivity))
        return 30.0 - sensitivity * 28.0


def _notify(
    *,
    sentry: bool,
    switch_on: bool,
    schedule_open: bool,
    detection_enabled: bool,
    masked: bool,
    visual_ready: bool,
    sound: bool,
    covers_frame: bool,
    unstable: bool,
    person: bool = False,
) -> tuple[bool, str]:
    """HomeKit motion only for a local blob, and only while sentry.

    Sentry is the switch or an open schedule. Sound does not count.
    """

    if not switch_on and not schedule_open:
        return False, "sentry off and outside the schedule"
    if not sentry:
        return False, "not on sentry"
    if not detection_enabled:
        return False, "detection off"
    # Person sightings only come from frames taken after the head stopped, so no mask check.
    if person:
        return True, "person"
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
    if not decision.sentry:
        return "not on sentry"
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
        return "scan stop"
    if head.kind == "pattern":
        return "pattern step"
    if head.kind == "track":
        return "following a person"
    return head.kind


class SentryController:
    def __init__(self, settings: SentrySettings) -> None:
        self.settings = settings
        self.mask = MotionMask(settings.mask_tail_s)
        self.patrol = Patrol(settings.poses or [], settings.patrol_interval_s)
        if settings.scan is not None:
            scan = settings.scan
            self.patrol.duration_fn = lambda yaw, pose: move_duration(yaw, pose.yaw_deg, scan, pose.duration_s)
        self.tracker = PersonTracker(settings.track or TrackConfig(enabled=False))
        self.sound_habit = SoundHabituation(
            settings.sound_repeat_limit, settings.sound_repeat_window_s, settings.sound_repeat_spread_deg
        )
        self.player: PatternPlayer | None = None
        self.switch_on = False
        self.detection_enabled = True
        self.was_sentry = False
        self.motion_until = 0.0
        self.person_event_mono = -1e9
        self.sound_gate = SoundTurnGate()
        self.motion_persist = MotionPersist()

    def set_switch(self, on: bool) -> None:
        self.switch_on = bool(on)

    def use_pattern(self, pattern: Pattern | None) -> None:
        """Switch patterns without restarting the app. The same pattern does not rewind."""

        if pattern is None:
            self.player = None
            return
        if self.player is not None and self.player.pattern == pattern:
            return
        self.player = PatternPlayer(pattern)

    def prime(self, robot_awake: bool | None) -> None:
        """Remember whether the robot was already awake.

        The first tick is the difference from the desired guard state:
        awake but not on sentry can sleep; asleep and sentry should wake;
        already awake and sentry does not play a second wake pose.
        """

        self.was_sentry = bool(robot_awake)

    def tick(
        self,
        now: datetime,
        mono: float,
        *,
        motion_score: float | None = None,
        cx: float | None = None,
        cy: float | None = None,
        speech: bool = False,
        loud: bool = False,
        doa_rad: float | None = None,
        frame_w: int = 640,
        frame_h: int = 480,
        bbox: list[int] | None = None,
        region: str | None = None,
        uniform: bool = False,
        person=None,
        person_analysed_mono: float = -1.0,
        head_yaw: float | None = None,
    ) -> Decision:
        settings = self.settings
        schedule_open = settings.schedule.allows(now)
        sentry = is_sentry(self.switch_on, settings.schedule, now)
        reason = sentry_reason(self.switch_on, schedule_open)
        wake = sentry and not self.was_sentry
        sleep = self.was_sentry and not sentry
        self.was_sentry = sentry

        if wake:
            self.mask.begin_movement(mono, settings.wake_mask_s)
            self.patrol.defer(mono, settings.patrol_interval_s)
            if self.player is not None:
                self.player.defer(mono, settings.patrol_interval_s)

        settled_mono = self.mask.blocked_until
        masked = self.mask.active(mono)
        act = self.detection_enabled
        track_on = bool(self.settings.track and self.settings.track.enabled)
        fresh = None
        acquired = lost = False
        # Sentry is the switch or an open window. A scheduled pattern is interrupted
        # the same way as the switch-on pattern. Off, with no window, does not follow.
        if sentry and act and track_on:
            fresh, acquired, lost = self.tracker.update(mono, person, person_analysed_mono, settled_mono)
        else:
            self.tracker.reset()
        tracking = self.tracker.tracking(mono)
        person_visible = self.tracker.visible(mono)
        if lost:
            if self.player is not None:
                self.player.resume_near(mono, head_yaw)
            else:
                self.patrol.resume_near(mono, head_yaw)
        above = motion_score is not None and motion_score >= settings.threshold()
        covers_frame = whole_frame(bbox, frame_w, frame_h) or uniform
        localized = above and cx is not None and not covers_frame
        visual_ready = self.motion_persist.push(localized and act and not masked)
        speech_flag = bool(speech) and doa_rad is not None
        loud_flag = bool(loud) and doa_rad is not None
        pattern_hears = self.player is not None and bool(self.player.pattern.on_sound)
        sound_offset = None
        # A pattern's own sound list is not the Detection switch. Detection still
        # gates HomeKit motion, person tracking, and the old scan turn.
        if pattern_hears or (act and settings.sound_triggers_motion):
            blocked = masked if self.player is not None else (masked or not sentry)
            sound_offset = self.sound_gate.consider(
                mono, speech_flag, doa_rad, moving=blocked, loud=loud_flag
            )
        else:
            self.sound_gate.samples.clear()
        habituated = False
        if sound_offset is not None and tracking:
            # Do not look away from a person because of a sound.
            sound_offset = None
        if sound_offset is not None and head_yaw is not None:
            if self.sound_habit.repeated(mono, head_yaw + sound_offset):
                habituated = True
                sound_offset = None
        if not act:
            self.motion_until = 0.0
        notify, notify_why = _notify(
            sentry=sentry,
            switch_on=self.switch_on,
            schedule_open=schedule_open,
            detection_enabled=act,
            masked=masked,
            visual_ready=visual_ready,
            sound=sound_offset is not None,
            covers_frame=bool(covers_frame and above),
            unstable=bool(above and not visual_ready and not covers_frame),
            person=person_visible,
        )
        # Sound turns the head, but never raises a HomeKit or detection event.
        rising = False
        person_now = notify and notify_why == "person"
        if not notify:
            if not sentry or not act:
                self.motion_until = 0.0
        elif person_now:
            # One visit is one HomeKit event. While the person stays around, the motion stays on and
            # its hold is extended; a person found back within track.repeat_s of the last sighting
            # does not flip the sensor again, so the hub never sees a burst of short pulses.
            repeat_s = settings.track.repeat_s if settings.track else 0.0
            if mono < self.motion_until:
                self.motion_until = mono + settings.motion_hold_s
                self.person_event_mono = mono
            elif acquired and mono - self.person_event_mono >= repeat_s:
                rising = True
                self.motion_until = mono + settings.motion_hold_s
                self.person_event_mono = mono
            elif acquired:
                self.person_event_mono = mono
        elif mono >= self.motion_until:
            rising = True
            self.motion_until = mono + settings.motion_hold_s
        latched = (notify and not person_now) or (sentry and act and mono < self.motion_until)

        head: HeadCommand | None = None
        if not masked and (sentry or self.player is not None):
            head = self._choose_head(
                mono,
                visual=visual_ready and act,
                sound_offset=sound_offset if (act or pattern_hears) else None,
                cx=cx,
                cy=cy,
                doa_rad=doa_rad,
                frame_w=frame_w,
                frame_h=frame_h,
                fresh=fresh,
                acquired=acquired,
                tracking=tracking,
                head_yaw=head_yaw,
                on_duty=sentry,
            )
            if head is not None:
                if head.kind == "sound":
                    self.sound_gate.note_turn(mono)
                if head.kind == "track":
                    extra = ANTENNA_S if head.wiggle else 0.0
                    dwell = 0.0
                else:
                    extra = 0.0 if head.kind in {"pose", "pattern"} else ANTENNA_S
                    dwell = 0.0 if head.kind in {"pose", "pattern"} else DETECTION_DWELL_S
                self.mask.begin_movement(mono, head.duration_s + extra)
                if head.kind != "pattern":
                    self.patrol.defer(mono, head.duration_s + extra + dwell)
                    if self.player is not None:
                        self.player.defer(mono, head.duration_s + extra + dwell)

        decision = Decision(
            sentry=sentry,
            schedule_open=schedule_open,
            wake=wake,
            sleep=sleep,
            motion_latched=latched,
            motion_rising=rising and sentry,
            suppressed=bool(above or speech_flag) and masked and sentry,
            visual=visual_ready,
            speech=sound_offset is not None,
            masked=masked,
            head=head,
            notify_why=notify_why,
            sentry_reason=reason,
            person=person_visible and notify,
            person_acquired=acquired,
            tracking=tracking,
            person_box=None if fresh is None else fresh.box.as_list(),
        )
        why = _detector_why(decision)
        if not self.detection_enabled and (above or speech_flag):
            why = "detection off"
        elif covers_frame and above and (decision.head is None or decision.head.kind not in {"sound", "pixel"}):
            why = "motion across the whole frame"
        elif above and not visual_ready and act:
            why = "motion not stable yet"
        elif habituated:
            why = "repeated sound from the same direction"
        elif tracking and decision.head is None:
            why = "following a person: centered or waiting for a still frame"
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
            person=None if fresh is None else {"box": fresh.box.as_list(), "score": round(fresh.box.score, 3),
                                                "cx": round(fresh.cx, 3), "cy": round(fresh.cy, 3)},
            tracking=tracking,
            lost=lost,
        )
        return decision

    def _trace_detector(self, decision: Decision, **fields) -> None:
        tracer = getattr(self, "trace", None)
        if tracer is None:
            return
        head = decision.head
        if head is None and not decision.sentry and not decision.motion_rising and not decision.suppressed:
            return
        if (
            head is None
            and decision.sentry
            and fields.get("motion_score") is None
            and not decision.masked
            and fields.get("person") is None
            and not fields.get("lost")
        ):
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
                    "sentry": decision.sentry,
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
                    "person": fields.get("person"),
                    "tracking": fields.get("tracking"),
                    "person_lost": fields.get("lost"),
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
        fresh=None,
        acquired: bool = False,
        tracking: bool = False,
        head_yaw: float | None = None,
        on_duty: bool = False,
    ) -> HeadCommand | None:
        settings = self.settings
        player = self.player
        if tracking:
            track = settings.track or TrackConfig()
            if fresh is None:
                return None
            if acquired or abs(fresh.cx) >= track.deadzone or abs(fresh.cy) >= track.deadzone:
                yaw, pitch = offset_to_yaw_pitch(
                    fresh.cx * track.gain, fresh.cy * track.gain, settings.yaw_gain_deg, settings.pitch_gain_deg
                )
                return HeadCommand(
                    kind="track",
                    duration_s=track.move_s,
                    yaw_deg=yaw,
                    pitch_deg=pitch,
                    wiggle=acquired,
                )
            return None
        if player is not None:
            heard = (
                sound_offset is not None
                and player.pattern.on_sound
                and not self.sound_habit.repeated(mono, sound_offset)
            )
            if heard and player.begin_sound(mono, sound_offset):
                self.sound_gate.note_turn(mono)
            elif on_duty and visual and cx is not None and cy is not None:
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
            resolved = player.due(mono)
            if resolved is None:
                return None
            return _pattern_command(resolved)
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
        pose = self.patrol.due(mono, head_yaw)
        if pose is None:
            return None
        return HeadCommand(
            kind="pose",
            duration_s=pose.duration_s,
            yaw_deg=pose.yaw_deg,
            pitch_deg=pose.pitch_deg,
            body_yaw_deg=pose.body_yaw_deg,
        )


def _pattern_command(step: ResolvedStep) -> HeadCommand:
    return HeadCommand(
        kind="pattern",
        duration_s=step.move_s if step.move_s > 0 else 0.25,
        yaw_deg=0.0 if step.yaw_deg is None else step.yaw_deg,
        pitch_deg=0.0 if step.pitch_deg is None else step.pitch_deg,
        body_yaw_deg=step.body_yaw_deg,
        antennas_deg=step.antennas_deg,
        z_mm=step.z_mm,
        keep_yaw=step.yaw_deg is None,
        keep_pitch=step.pitch_deg is None,
        keep_body=step.body_yaw_deg is None,
        keep_z=step.z_mm is None,
    )
