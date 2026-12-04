"""Loop that keeps the schedule, switch, camera, head, and HomeKit together."""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

from reachy_sentry.aiming import PITCH_MAX_DEG, PITCH_MIN_DEG, TURN_S, absolute_look
from reachy_sentry.audio import AAC_FRAME_SAMPLES, AAC_SAMPLE_RATE, AacCapture, LevelMeter, ffmpeg_available as audio_available
from reachy_sentry.config import AppConfig
from reachy_sentry.controller import SentryController, SentrySettings
from reachy_sentry.encoder import H264Encoder, RtpSender, ffmpeg_available
from reachy_sentry.faces import FaceEncoder, FaceHit, Gallery
from reachy_sentry.presence import PresenceEngine, PresenceWatcher, plan_auto_sentry
from reachy_sentry.frames import bgr_to_jpeg, scale_bgr, sleep_jpeg
from reachy_sentry.patterns import PatternBook, describe_pattern, step_from_view
from reachy_sentry.sentry import is_sentry, selected_pattern
from reachy_sentry.homekit import make_driver, setup_uri
from reachy_sentry.motion_detect import measure, prepare
from reachy_sentry.motionlog import MotionLog
from reachy_sentry.persons import PersonWatcher
from reachy_sentry.pipeline import Pipeline
from reachy_sentry.recording import FrameRing, RecordingSession, preroll_audio_frames, selected_video
from reachy_sentry.scan import scan_poses
from reachy_sentry.tracking import split_yaw
from reachy_sentry.robot import MockRobot, MoveGate
from reachy_sentry.statefile import SwitchState

log = logging.getLogger("reachy_sentry")


def settings_from(config: AppConfig) -> SentrySettings:
    scanning = config.scan.enabled
    return SentrySettings(
        schedule=config.schedule,
        mask_tail_s=config.sentry.mask_tail_s,
        motion_hold_s=config.sentry.motion_hold_s,
        sensitivity=config.camera.sensitivity,
        sound_triggers_motion=config.sentry.sound_triggers_motion,
        head_yaw_limit_deg=config.sentry.head_yaw_limit_deg,
        body_yaw_limit_deg=config.sentry.body_yaw_limit_deg,
        look_duration_s=config.sentry.look_duration_s,
        doa_deadzone_deg=config.sentry.doa_deadzone_deg,
        motion_deadzone=config.sentry.motion_deadzone,
        wake_mask_s=config.sentry.wake_mask_s,
        patrol_interval_s=0.0 if scanning else config.patrol.interval_s,
        poses=scan_poses(config.scan) if scanning else list(config.patrol.poses),
        scan=config.scan if scanning else None,
        track=config.track if config.person.enabled else None,
        sound_repeat_limit=config.sentry.sound_repeat_limit,
        yaw_gain_deg=config.sentry.yaw_gain_deg,
        pitch_gain_deg=config.sentry.pitch_gain_deg,
    )


class Runtime:
    def __init__(self, config: AppConfig, robot, stop_event: threading.Event, advertise_ip: str) -> None:
        self.config = config
        self.robot = robot
        self.stop = stop_event
        self.advertise_ip = advertise_ip
        self.controller = SentryController(settings_from(config))
        camera = config.camera
        self.audio_enabled = bool(camera.audio) and audio_available()
        self.pipeline = Pipeline(
            camera.fps, camera.prebuffer_s, camera.fragment_s, camera.width, camera.height, audio=self.audio_enabled
        )
        self.frame_ring = FrameRing(max(4.0, camera.prebuffer_s), camera.fps)
        self.audio_ring: deque = deque(maxlen=int(8 * AAC_SAMPLE_RATE / AAC_FRAME_SAMPLES) + 8)
        self.audio = AacCapture(camera.audio_device, self._push_audio) if self.audio_enabled else None
        self.level = LevelMeter(camera.audio_device) if camera.audio else None
        self._recording_session: RecordingSession | None = None
        self._test_motion_until = 0.0
        self._test_recording_seconds = 0.0
        self.encoder = H264Encoder(
            self.pipeline, camera.width, camera.height, camera.fps, camera.bitrate_kbps, camera.gop_frames
        )
        self.rtp = RtpSender(camera.fps, camera.audio_device if self.audio_enabled else None)
        self.gallery = Gallery(config.data_dir() / "faces.json", config.faces.threshold, config.faces.max_samples)
        self.face_encoder = FaceEncoder()
        self._sleep_jpeg = sleep_jpeg(camera.width, camera.height)
        self.latest_jpeg = self._sleep_jpeg
        self.latest_frame = None
        self._prev = None
        self._motion_published = False
        self._lock = threading.Lock()
        self._enroll_until = 0.0
        self.face = FaceHit(None, False, 0.0)
        self.last_event: dict | None = None
        self.decision_view: dict = {}
        self.switch_state = SwitchState(config.data_dir() / "switch.json")
        self.switch_on = self.switch_state.load_sentry()
        self.controller.set_switch(self.switch_on)
        self.detection_on = self.switch_state.load_detection()
        self.controller.detection_enabled = self.detection_on
        self._detection_char = None
        self._sentry_char = None
        self._applying_char = False
        self.presence = PresenceEngine(self.config.presence.grace_s)
        self._presence_watcher = PresenceWatcher(
            self.config.presence, self.presence, self._on_presence_transition
        )
        self.mover = MoveGate()
        self.driver = None
        self.camera = None
        self.homekit_root = None
        self.homekit_error = ""
        self._thread: threading.Thread | None = None
        self._idle_since: float | None = None
        self._asleep = False
        self._sample_thread: threading.Thread | None = None
        self.motion = MotionLog(config.data_dir() / "motion.jsonl")
        self._pose: dict | None = None
        self._pose_mono = 0.0
        self.pattern_book = PatternBook(config.config_file().parent / "patterns.yaml")
        self._patterns_ready = False
        self.active_pattern = ""
        self._person_frame = None
        self.persons: PersonWatcher | None = None
        if config.person.enabled and not isinstance(robot, MockRobot):
            self.persons = PersonWatcher(
                lambda: self._person_frame,
                config.data_dir(),
                pace=self._person_pace,
                size=config.person.input_size,
                threads=config.person.threads,
                score_threshold=config.person.score,
                min_height_fraction=config.person.min_height,
            )
        self.controller.trace = self._trace_detector
        self.controller.patrol.listener = self._trace_patrol
        setattr(self.robot, "motion_trace", self._motion_trace)

    @property
    def mock(self) -> bool:
        return isinstance(self.robot, MockRobot)

    def _ensure_patterns(self) -> None:
        if not self._patterns_ready:
            self.pattern_book.ensure()
            self._patterns_ready = True
        else:
            self.pattern_book.reload_if_changed()

    def pattern_names(self) -> list[str]:
        self._ensure_patterns()
        return list(self.pattern_book.patterns)

    def set_patterns(self, on: str, off: str) -> None:
        self._ensure_patterns()
        names = self.pattern_book.patterns
        if on not in names or off not in names:
            raise ValueError("Choose a pattern from the list.")
        self.config.sentry.pattern_on = on
        self.config.sentry.pattern_off = off
        from reachy_sentry.config import save_config

        save_config(self.config)
        self._select_pattern()

    def save_view(self, name: str) -> None:
        self._ensure_patterns()
        sample = None
        try:
            sample = self.robot.sample_pose()
        except Exception:  # noqa: BLE001
            sample = None
        sample = sample or self._pose
        if not sample:
            raise RuntimeError("No pose yet. Wake the robot and wait for a picture.")
        yaw = float(sample.get("yaw_deg") or 0.0)
        pitch = float(sample.get("pitch_deg") or 0.0)
        body = sample.get("body_yaw_deg")
        antennas = sample.get("antennas_rad") or sample.get("antennas_deg")
        if isinstance(antennas, (list, tuple)) and len(antennas) == 2:
            if sample.get("antennas_rad") is not None:
                pair = (math.degrees(float(antennas[0])), math.degrees(float(antennas[1])))
            else:
                pair = (float(antennas[0]), float(antennas[1]))
        else:
            pair = (0.0, 0.0)
        step = step_from_view(yaw, pitch, None if body is None else float(body), pair)
        self.pattern_book.save_view(name or "saved-viewpoints", step)
        self._select_pattern()

    def _select_pattern(self, now: datetime | None = None) -> None:
        self._ensure_patterns()
        moment = now or datetime.now(ZoneInfo(self.config.schedule.timezone))
        name = selected_pattern(
            self.switch_on,
            self.config.schedule,
            moment,
            self.config.sentry.pattern_on,
            self.config.sentry.pattern_off,
        )
        pattern = self.pattern_book.patterns.get(name)
        if pattern is None and "sweep" in self.pattern_book.patterns:
            name = "sweep"
            pattern = self.pattern_book.patterns["sweep"]
        self.active_pattern = name
        self.controller.use_pattern(pattern)

    def set_switch(self, on: bool, *, source: str = "manual") -> None:
        on = bool(on)
        if self._applying_char:
            return
        if source != "auto":
            self.presence.note_manual_switch("sentry")
        if self.switch_on != on:
            self.switch_on = on
            self.controller.set_switch(self.switch_on)
            self.switch_state.save_sentry(self.switch_on)
        self._sync_char(self._sentry_char, self.switch_on)

    def set_detection(self, on: bool, *, source: str = "manual") -> None:
        on = bool(on)
        if self._applying_char:
            return
        if source != "auto":
            self.presence.note_manual_switch("detection")
        if self.detection_on != on:
            self.detection_on = on
            self.controller.detection_enabled = self.detection_on
            self.switch_state.save_detection(self.detection_on)
        self._sync_char(self._detection_char, self.detection_on)

    def set_run_after_reboot(self, on: bool) -> bool:
        """Persist Run after reboot and create or remove the user @reboot line."""

        from reachy_sentry.config import save_config
        from reachy_sentry.support import apply_reboot

        enabled = bool(on)
        apply_reboot(enabled, self.config.data_dir() / "reachy-sentry-autostart.py", self.config.robot.port)
        self.config.sentry.run_after_reboot = enabled
        save_config(self.config)
        return enabled

    def _sync_char(self, char, value: bool) -> None:
        if char is None or bool(char.value) == bool(value):
            return
        self._applying_char = True
        try:
            char.set_value(value)
        finally:
            self._applying_char = False

    def set_manual_presence(self, home: bool) -> dict:
        transition = self.presence.set_manual(bool(home))
        self._apply_away_mode(transition)
        return self.presence_status()

    def replace_presence_settings(self, payload: dict) -> dict:
        from reachy_sentry.config import replace_presence, save_config

        was_auto = self.config.presence.auto_sentry
        settings = replace_presence(self.config, payload)
        save_config(self.config)
        self.presence.grace_s = settings.grace_s
        self._presence_watcher.apply_settings(settings)
        if settings.auto_sentry and not was_auto and self.presence.state == "away":
            self._apply_away_mode("away")
        if not settings.auto_sentry and was_auto:
            self.presence.auto_owned.clear()
        return self.presence_status()

    def presence_status(self) -> dict:
        public = self.presence.public()
        settings = self.config.presence
        public.update(
            {
                "auto_sentry": settings.auto_sentry,
                "grace_s": settings.grace_s,
                "devices": [{"name": item.name, "address": item.address} for item in settings.devices],
            }
        )
        return public

    def _on_presence_transition(self, transition: str) -> None:
        self._apply_away_mode(transition)

    def _apply_away_mode(self, transition: str | None) -> None:
        if not self.config.presence.auto_sentry or not transition:
            return
        changes = plan_auto_sentry(self.presence, transition, self.switch_on, self.detection_on)
        if "sentry" in changes:
            self.set_switch(changes["sentry"], source="auto")
        if "detection" in changes:
            self.set_detection(changes["detection"], source="auto")

    def _push_audio(self, frame: bytes) -> None:
        self.audio_ring.append(frame)
        self.pipeline.push_audio(frame)
        session = self._recording_session
        if session is not None:
            session.push_audio(frame)

    def test_recording_active(self) -> bool:
        return self._test_motion_until > time.monotonic()

    def start_test_recording(self, seconds: float = 12.0) -> dict:
        """Push HomeKit motion TRUE for a short time, without changing Sentry or Detection."""

        duration = min(60.0, max(0.2, float(seconds)))
        self._test_recording_seconds = duration
        self._test_motion_until = time.monotonic() + duration
        if self.camera is not None:
            self._motion_published = True
            self.camera.publish_motion(True)
        log.info("Test recording: HomeKit motion TRUE for %.1f s", duration)
        return {"ok": True, "seconds": duration}

    def test_recording_status(self) -> dict:
        remaining = max(0.0, self._test_motion_until - time.monotonic()) if self._test_motion_until else 0.0
        return {
            "active": remaining > 0,
            "seconds": self._test_recording_seconds,
            "remaining_s": round(remaining, 2),
        }

    def open_recording_session(self, configuration, audio: bool) -> RecordingSession | None:
        self.close_recording_session()
        camera = self.config.camera
        target = selected_video(configuration, max(4.0, camera.fragment_s))
        if target is None:
            log.warning("No selected recording configuration; cannot encode a recording")
            return None
        prebuffer_s = max(4.0, camera.prebuffer_s)
        dump_dir = None
        dump_flag = os.environ.get("REACHY_SENTRY_DUMP_RECORDING", "1")
        if camera.dump_recordings and dump_flag not in {"0", "false", "False"}:
            dump_dir = self.config.data_dir() / "hksv-dump"
        session = RecordingSession(
            frame_ring=self.frame_ring,
            source_width=camera.width,
            source_height=camera.height,
            source_fps=camera.fps,
            target=target,
            audio=bool(audio),
            prebuffer_s=prebuffer_s,
            audio_preroll=preroll_audio_frames(list(self.audio_ring), prebuffer_s) if audio else [],
            dump_dir=dump_dir,
        )
        # Register first so live AAC frames are written while ffmpeg starts.
        self._recording_session = session
        if not session.start():
            self._recording_session = None
            return None
        return session

    def close_recording_session(self, session: RecordingSession | None = None) -> None:
        current = self._recording_session
        if session is not None and current is not session:
            session.close()
            return
        self._recording_session = None
        if current is not None:
            current.close()

    def wake_for_enroll(self) -> None:
        self._enroll_until = time.monotonic() + self.config.sentry.enroll_wake_s
        self.mover.submit(self.robot.wake)

    def enroll_current(self, name: str) -> str:
        frame = self.latest_frame
        if frame is None:
            raise RuntimeError("No picture yet. The camera starts once the robot is awake.")
        embedding = self.face_encoder.embed(frame)
        if not embedding:
            raise RuntimeError("No face in the picture.")
        person = self.gallery.enroll(name, embedding)
        return person.id

    def start_background(self) -> None:
        """Wake at startup, even when Sentry is off.

        `prime(True)` stops the first tick from immediately sending sleep.
        The mask covers the wake move when guarding is already on.
        """

        if self.audio is not None:
            self.audio.start()
        if self.level is not None:
            self.level.start()
        if self.persons is not None:
            self.persons.start()
        self._presence_watcher.start()
        self._idle_since = None
        self._asleep = False
        self.controller.prime(True)
        self.controller.mask.begin_movement(time.monotonic(), self.config.sentry.wake_mask_s)
        self.mover.submit(self.robot.wake)
        self._sample_thread = threading.Thread(target=self._sample_loop, name="reachy-pose", daemon=True)
        self._sample_thread.start()
        self._thread = threading.Thread(target=self._loop, name="reachy-sentry", daemon=True)
        self._thread.start()

    def stay_awake(self, mono: float, busy: bool) -> bool:
        """True while the camera should stay on.

        `idle_sleep_s` 0 (the default) means stay awake for the whole app run.
        A positive value is how many seconds without guarding (and without an
        enrollment window) before the robot may sleep.
        """

        limit = float(self.config.sentry.idle_sleep_s)
        if self.test_recording_active():
            busy = True
        if limit <= 0:
            self._idle_since = None
            return True
        if busy:
            self._idle_since = None
            return True
        if self._idle_since is None:
            self._idle_since = mono
        return (mono - self._idle_since) < limit

    def run_homekit(self) -> None:
        try:
            driver, camera, _switch = make_driver(self)
            self.camera = camera
            root = self.homekit_root
            pin = driver.state.pincode
            self.homekit_error = ""
            log.info("HomeKit code %s", pin.decode() if isinstance(pin, bytes) else pin)
            if root is not None:
                try:
                    log.info("Setup URI %s", setup_uri(root))
                except Exception:  # noqa: BLE001
                    log.exception("Setup URI failed; HomeKit still starts")
            driver.start()
        except Exception as exc:  # noqa: BLE001
            self.homekit_error = str(exc)
            log.exception("HomeKit did not start")
            self.stop.wait()

    def close(self) -> None:
        self.stop.set()
        if self.audio is not None:
            self.audio.stop()
        if self.level is not None:
            self.level.stop()
        if self.persons is not None:
            self.persons.stop()
        self._presence_watcher.stop()
        self.close_recording_session()
        self.encoder.stop()
        self.pipeline.close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self._sample_thread is not None:
            self._sample_thread.join(timeout=1)

    def snapshot_jpeg(self) -> bytes:
        data = self.latest_jpeg or self._sleep_jpeg
        if data:
            return data
        return sleep_jpeg(self.config.camera.width, self.config.camera.height)

    def status(self) -> dict:
        with self._lock:
            view = dict(self.decision_view)
            face = self.face
            event = self.last_event
        pin = None
        uri = None
        paired = False
        if self.driver is not None:
            raw = self.driver.state.pincode
            pin = raw.decode() if isinstance(raw, bytes) else str(raw)
            paired = bool(self.driver.state.paired)
            if self.homekit_root is not None:
                try:
                    uri = setup_uri(self.homekit_root)
                except Exception:  # noqa: BLE001
                    uri = None
        return {
            "ready": True,
            "mock": self.mock,
            "sentry": view.get("sentry", False),
            "switch": self.switch_on,
            "detection": self.detection_on,
            "run_after_reboot": self.config.sentry.run_after_reboot,
            "schedule_open": view.get("schedule_open", False),
            "sentry_reason": view.get("sentry_reason"),
            "pattern": self.active_pattern,
            "pattern_on": self.config.sentry.pattern_on,
            "pattern_off": self.config.sentry.pattern_off,
            "patterns": self.pattern_names(),
            "pattern_descriptions": {
                name: describe_pattern(name, self.pattern_book.patterns.get(name))
                for name in self.pattern_names()
            },
            "patterns_error": self.pattern_book.error or "",
            "motion": view.get("motion", False),
            "suppressed": view.get("suppressed", False),
            "masked": view.get("masked", False),
            "face": {"name": face.name, "known": face.known, "score": round(face.score, 3)},
            "last_event": event,
            "faces": self.gallery.public_list(),
            "detector": self.face_encoder.detector,
            "encoder": {"running": self.encoder.running, "ffmpeg": ffmpeg_available()},
            "audio": {
                "enabled": self.audio_enabled,
                "running": bool(self.audio and self.audio.running and not self.audio.error),
                "error": self.audio.error if self.audio else "",
            },
            "person": {
                "enabled": self.persons is not None,
                **(self.persons.status() if self.persons is not None else {}),
                "tracking": bool(view.get("tracking")),
                "box": view.get("person_box"),
            },
            "test_recording": self.test_recording_status(),
            "homekit": {
                "pin": None if paired else pin,
                "uri": None if paired else uri,
                "paired": paired,
                "port": self.config.homekit.port,
                "error": self.homekit_error,
                "bridge": self.config.homekit.bridge,
                "recording": self._hksv_status(),
            },
            "advertise_ip": self.advertise_ip,
            "sensitivity": self.config.camera.sensitivity,
            "presence": self.presence_status(),
            "schedule": _schedule_public(self.config),
            "timezone": self.config.schedule.timezone,
            "web_port": self.config.web.port,
        }

    def _hksv_status(self) -> dict | None:
        if self.camera is None or not hasattr(self.camera, "hksv_status"):
            return None
        try:
            return self.camera.hksv_status()
        except Exception:  # noqa: BLE001
            return None

    def _loop(self) -> None:
        period = 1.0 / max(1, self.config.camera.fps)
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self._tick(started)
            except Exception:  # noqa: BLE001
                log.exception("Tick failed")
            remaining = period - (time.monotonic() - started)
            if remaining > 0:
                self.stop.wait(remaining)

    def _tick(self, mono: float) -> None:
        if isinstance(self.robot, MockRobot):
            self.robot.clear_speech_if_expired()
        now = datetime.now(ZoneInfo(self.config.schedule.timezone))
        self._select_pattern(now)
        enroll = mono < self._enroll_until
        sentry_now = is_sentry(
            self.controller.switch_on, self.controller.settings.schedule, now
        )
        want_video = self.stay_awake(mono, sentry_now or enroll)
        frame = None
        score = None
        cx = cy = None
        bbox = None
        region = None
        uniform = False
        if want_video:
            raw = self.robot.get_frame()
            if raw is not None:
                frame = scale_bgr(raw, self.config.camera.width, self.config.camera.height)
                self.latest_frame = frame
                self.frame_ring.push(frame)
                self._person_frame = (frame, mono)
                self.latest_jpeg = bgr_to_jpeg(frame)
                gray = prepare(frame)
                view = measure(
                    self._prev,
                    gray,
                    step=4,
                    frame_height=frame.shape[0],
                    frame_width=frame.shape[1],
                )
                score, cx, cy, bbox, region = view.score, view.cx, view.cy, view.bbox, view.region
                uniform = view.uniform
                self._prev = gray
            else:
                self.latest_frame = None
                self.latest_jpeg = self._sleep_jpeg
                self._prev = None
        else:
            self.latest_frame = None
            self.latest_jpeg = self._sleep_jpeg
            self._prev = None
        doa = self.robot.get_doa() if want_video else None
        speech = False
        angle = None
        if doa is not None:
            angle, speech = doa
        loud = bool(self.level and self.level.heard())
        sighting, analysed = self.persons.latest() if self.persons is not None else (None, -1.0)
        head_yaw = self._cached_angles()[0] if want_video else None
        decision = self.controller.tick(
            now,
            mono,
            motion_score=score,
            cx=cx,
            cy=cy,
            speech=speech,
            loud=loud,
            doa_rad=angle,
            frame_w=self.config.camera.width,
            frame_h=self.config.camera.height,
            bbox=bbox,
            region=region,
            uniform=uniform,
            person=sighting,
            person_analysed_mono=analysed,
            head_yaw=head_yaw,
        )
        if want_video and self._asleep:
            self._asleep = False
            self.mover.submit(self.robot.wake)
        elif not want_video and not self._asleep:
            self._asleep = True
            self.encoder.stop()
            self.mover.submit(self.robot.sleep)
        if decision.sentry:
            if not self.encoder.running:
                self.encoder.start()
            if frame is not None:
                self.encoder.submit(frame)
        elif self.encoder.running and not enroll:
            self.encoder.stop()
        if decision.head is not None and want_video:
            self._look(decision.head)
        if self.camera is not None:
            want_motion = True if self.test_recording_active() else bool(decision.motion_latched)
            if want_motion != self._motion_published:
                self._motion_published = want_motion
                self.camera.publish_motion(want_motion)
        if decision.motion_rising and (decision.visual or decision.person):
            box = decision.person_box if decision.person else bbox
            thumb = self._save_event_jpeg(frame, box) if frame is not None else None
            self.motion.note(
                {
                    "kind": "detection",
                    "trigger": "person" if decision.person else "motion",
                    "person_box": decision.person_box,
                    "motion_score": score,
                    "cx": cx,
                    "cy": cy,
                    "bbox": bbox,
                    "region": region,
                    "thumbnail": thumb,
                    "notify_why": decision.notify_why,
                },
                (
                    f"detection person box={decision.person_box} image={thumb}"
                    if decision.person
                    else f"detection score={score} region={region} bbox={bbox} image={thumb}"
                ),
            )
            self._alert(mono, frame, decision)
        with self._lock:
            self.decision_view = {
                "sentry": decision.sentry,
                "schedule_open": decision.schedule_open,
                "sentry_reason": decision.sentry_reason,
                "motion": decision.motion_latched,
                "suppressed": decision.suppressed,
                "masked": decision.masked,
                "tracking": decision.tracking,
                "person_box": decision.person_box or self.decision_view.get("person_box") if decision.tracking else None,
            }

    def _save_event_jpeg(self, frame, bbox: list[int] | None) -> str | None:
        try:
            crop = frame
            if bbox:
                x, y, width, height = bbox
                y0 = max(0, y - height // 5)
                x0 = max(0, x - width // 5)
                y1 = min(frame.shape[0], y + height + height // 5)
                x1 = min(frame.shape[1], x + width + width // 5)
                if y1 > y0 and x1 > x0:
                    crop = frame[y0:y1, x0:x1]
            side = max(crop.shape[0], crop.shape[1], 1)
            if side > 160:
                scale = 160 / side
                crop = scale_bgr(crop, max(1, int(crop.shape[1] * scale)), max(1, int(crop.shape[0] * scale)))
            directory = self.config.data_dir() / "events"
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%S%f")
            path = directory / f"{stamp}.jpg"
            path.write_bytes(bgr_to_jpeg(crop, quality=55))
            files = sorted(directory.glob("*.jpg"))
            for old in files[:-50]:
                old.unlink(missing_ok=True)
            return str(path)
        except Exception:  # noqa: BLE001
            log.exception("Saving the detection thumbnail failed")
            return None

    def _sample_loop(self) -> None:
        while not self.stop.wait(0.2):
            if self._asleep:
                continue
            try:
                sample = self.robot.sample_pose()
            except Exception as exc:  # noqa: BLE001
                self.motion.write({"kind": "exception", "source": "pose-sample", "error": f"{type(exc).__name__}: {exc}"})
                continue
            if sample:
                self._pose = sample
                self._pose_mono = time.monotonic()
                self.motion.write({"kind": "pose", **sample})

    def _trace_detector(self, record: dict) -> None:
        # Every tick goes in the jsonl file. A suppressed notification also goes in the journal.
        why = record.get("notify_why")
        summary = None
        if record.get("notify") is False and why in {
            "sentry off and outside the schedule",
            "detection off",
            "sound only",
        }:
            summary = f"notification suppressed: {why}"
        if summary:
            self.motion.note(record, summary)
        else:
            self.motion.write(record)

    def _trace_patrol(self, event: dict) -> None:
        self.motion.note(
            {"kind": "patrol", **event},
            f"patrol {event.get('event')} index={event.get('index')} yaw={event.get('yaw_deg')}",
        )

    def _motion_trace(self, record: dict, summary: str | None = None) -> None:
        self.motion.note(record, summary)

    def _person_pace(self) -> float | None:
        """Seconds between person checks, or None to skip (moving, asleep, or not guarding)."""

        view = self.decision_view
        if self._asleep or not view.get("sentry") or not self.detection_on:
            return None
        if self.mover.busy or self.controller.mask.active(time.monotonic()):
            return None
        person = self.config.person
        return person.track_interval_s if view.get("tracking") else person.scan_interval_s

    def _current_height_mm(self) -> float:
        try:
            sample = self.robot.sample_pose()
        except Exception:  # noqa: BLE001
            sample = None
        value = (sample or {}).get("z_mm")
        if isinstance(value, (int, float)):
            return float(value)
        return 0.0

    def _look_pattern(self, head) -> None:
        current_yaw, current_pitch, current_body = self._current_angles(with_body=True)
        yaw = current_yaw if head.keep_yaw else head.yaw_deg
        pitch = current_pitch if head.keep_pitch else head.pitch_deg
        pitch = max(PITCH_MIN_DEG, min(PITCH_MAX_DEG, float(pitch or 0.0)))
        body = None if head.keep_body else head.body_yaw_deg
        z_mm = self._current_height_mm() if head.keep_z else head.z_mm
        antennas = None if head.antennas_deg is None else [float(value) for value in head.antennas_deg]
        move_head = not (head.keep_yaw and head.keep_pitch and head.keep_body and head.keep_z)
        duration = head.duration_s
        self.motion.note(
            {
                "kind": "command",
                "source": "pattern",
                "pattern": self.active_pattern,
                "yaw_deg": yaw,
                "pitch_deg": pitch,
                "body_yaw_deg": body,
                "z_mm": z_mm,
                "antennas_deg": antennas,
                "duration_s": duration,
            },
            f"pattern {self.active_pattern} yaw={'keep' if head.keep_yaw else f'{float(yaw or 0):.1f}'}",
        )

        def run() -> None:
            if move_head:
                self.robot.goto_pose(float(yaw or 0.0), pitch, body, duration, z_mm=z_mm)
            if antennas is not None:
                if move_head:
                    time.sleep(0.05)
                self.robot.move_antennas_deg(antennas, duration if not move_head else min(float(duration), 0.8))

        self.mover.submit(run)

    def _look(self, head) -> None:
        if head.kind == "pattern":
            self._look_pattern(head)
            return
        source = {"pose": "scan", "pixel": "detector", "sound": "sound-turn", "track": "track"}.get(
            head.kind, head.kind
        )
        current_yaw, current_pitch, current_body = self._current_angles(with_body=True)
        scan = self.config.scan
        if head.kind == "pose":
            yaw, pitch = head.yaw_deg, head.pitch_deg
            offset_yaw = None
            body = head.body_yaw_deg
        else:
            low, high = sorted((scan.yaw_min_deg, scan.yaw_max_deg)) if scan.enabled else (-35.0, 35.0)
            yaw, pitch = absolute_look(current_yaw, current_pitch, head.yaw_deg, head.pitch_deg, low, high)
            pitch = max(PITCH_MIN_DEG, min(PITCH_MAX_DEG, pitch))
            offset_yaw = head.yaw_deg
            body = split_yaw(yaw, current_body, scan)[1] if scan.enabled else None
        wiggle = head.kind in {"sound", "pixel"} or head.wiggle
        antennas = [15.0, -15.0] if wiggle else None
        duration = TURN_S if head.kind in {"sound", "pixel"} else head.duration_s
        self.motion.note(
            {
                "kind": "command",
                "source": source,
                "roll_deg": 0.0,
                "pitch_deg": pitch,
                "yaw_deg": yaw,
                "offset_yaw_deg": offset_yaw,
                "current_yaw_deg": current_yaw,
                "body_yaw_deg": body,
                "antennas_deg": antennas,
                "duration_s": duration,
                "method": "minjerk",
                "doa_rad": head.doa_rad,
                "pixel_u": head.u,
                "pixel_v": head.v,
            },
            (
                f"command {source} yaw={yaw:.1f} pitch={pitch:.1f} "
                f"body={'keep' if body is None else f'{body:.1f}'} "
                f"duration={duration:.2f}s minjerk"
            ),
        )

        def run() -> None:
            self.robot.goto_pose(yaw, pitch, body, duration)
            if wiggle:
                # The previous goto_target has to be finished. Starting the next
                # one immediately makes the daemon overlap two tasks.
                time.sleep(0.05)
                self.robot.wiggle_antennas()

        self.mover.submit(run)

    def _cached_angles(self) -> tuple[float | None, float | None, float | None]:
        """The 5 Hz pose sample, when it is recent. No extra SDK call in the camera loop."""

        sample = self._pose
        if not sample or time.monotonic() - self._pose_mono > 1.0:
            return None, None, None
        return tuple(  # type: ignore[return-value]
            float(sample[key]) if isinstance(sample.get(key), (int, float)) else None
            for key in ("yaw_deg", "pitch_deg", "body_yaw_deg")
        )

    def _current_angles(self, with_body: bool = False):
        try:
            sample = self.robot.sample_pose()
        except Exception:  # noqa: BLE001
            sample = None
        values = []
        for key in ("yaw_deg", "pitch_deg", "body_yaw_deg"):
            value = (sample or {}).get(key)
            values.append(float(value) if isinstance(value, (int, float)) else (None if key == "body_yaw_deg" else 0.0))
        return tuple(values) if with_body else (values[0], values[1])

    def _alert(self, mono: float, frame, decision) -> None:
        hit = FaceHit(None, False, 0.0)
        # Haar is relatively expensive (~90 ms on 640x480). Run it only when
        # the person detector already found someone, not on every motion tick.
        if frame is not None and getattr(decision, "person", False):
            try:
                embedding = self.face_encoder.embed(frame)
                hit = self.gallery.match(embedding)
            except Exception:  # noqa: BLE001
                log.exception("Face recognition failed")
        self.face = hit
        kind = "person" if decision.person else ("sound" if decision.speech and not decision.visual else "motion")
        self.last_event = {
            "at": datetime.now(ZoneInfo(self.config.schedule.timezone)).isoformat(timespec="seconds"),
            "kind": kind,
            "known": hit.known,
            "name": hit.name,
        }
def _schedule_public(config: AppConfig) -> list[dict]:
    from reachy_sentry.sentry import format_clock

    names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    return [
        {
            "days": [names[index] for index in sorted(window.days)],
            "start": format_clock(window.start_minute),
            "end": format_clock(window.end_minute),
        }
        for window in config.schedule.windows
    ]
