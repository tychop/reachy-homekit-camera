"""Configuration. The default host is reachy-mini.local; fallbacks are listed explicitly."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from reachy_sentry.sentry import Schedule, ScheduleError, Window, schedule_from_dict, window_from_dict
from reachy_sentry.host import DEFAULT_HOST, DOCUMENTED_FALLBACKS
from reachy_sentry.presence import PresenceDevice, PresenceSettings
from reachy_sentry.legacy import (
    previous_detection_name,
    previous_known_text,
    previous_switch_name,
    previous_unknown_text,
)
from reachy_sentry.patrol import Pose
from reachy_sentry.scan import ScanConfig
from reachy_sentry.tracking import TrackConfig

CONFIG_ENV = "REACHY_SENTRY_CONFIG"


class ConfigError(ValueError):
    pass


@dataclass
class RobotConfig:
    host: str = DEFAULT_HOST
    fallbacks: tuple[str, ...] = DOCUMENTED_FALLBACKS
    port: int = 8000
    prefer_localhost: bool = True


@dataclass
class HomeKitConfig:
    name: str = "Reachy Mini"
    bridge_name: str = "Reachy Sentry"
    switch_name: str = "Sentry"
    detection_name: str = "Detection"
    port: int = 51827
    bridge: bool = False
    pin: str | None = None
    advertise_ip: str | None = None


@dataclass
class CameraConfig:
    width: int = 640
    height: int = 480
    fps: int = 8
    bitrate_kbps: int = 700
    gop_frames: int = 16
    prebuffer_s: float = 4.0
    fragment_s: float = 4.0
    sensitivity: float = 0.55
    audio: bool = True
    audio_device: str = "reachymini_audio_src"
    # Last HKSV session is written under data_dir/hksv-dump for inspection.
    dump_recordings: bool = True


@dataclass
class SentryConfig:
    timezone: str = "Europe/Amsterdam"
    sleep_when_idle: bool = False
    idle_sleep_s: float = 0.0
    motion_hold_s: float = 8.0
    alert_cooldown_s: float = 25.0
    mask_tail_s: float = 0.7
    enroll_wake_s: float = 120.0
    head_yaw_limit_deg: float = 40.0
    body_yaw_limit_deg: float = 160.0
    look_duration_s: float = 0.6
    doa_deadzone_deg: float = 8.0
    motion_deadzone: float = 0.18
    wake_mask_s: float = 4.0
    sound_triggers_motion: bool = True
    sound_repeat_limit: int = 3
    yaw_gain_deg: float = 35.0
    pitch_gain_deg: float = 20.0
    run_after_reboot: bool = False
    pattern_on: str = "sweep"
    pattern_off: str = "pet"


@dataclass
class PatrolConfig:
    interval_s: float = 20.0
    poses: list[Pose] = field(default_factory=list)


@dataclass
class PersonConfig:
    enabled: bool = True
    input_size: int = 320
    threads: int = 1
    score: float = 0.45
    min_height: float = 0.12
    track_interval_s: float = 0.5
    scan_interval_s: float = 1.0


@dataclass
class FaceConfig:
    threshold: float = 0.82
    max_samples: int = 5


@dataclass
class WebConfig:
    host: str = "0.0.0.0"
    port: int = 8091


@dataclass
class AlertConfig:
    say: bool = False
    unknown_text: str = "Unknown person detected"
    known_text: str = "{name} was seen"


@dataclass
class AppConfig:
    robot: RobotConfig = field(default_factory=RobotConfig)
    homekit: HomeKitConfig = field(default_factory=HomeKitConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    sentry: SentryConfig = field(default_factory=SentryConfig)
    schedule: Schedule = field(default_factory=lambda: _empty_schedule("Europe/Amsterdam"))
    schedule_edited: bool = False
    patrol: PatrolConfig = field(default_factory=PatrolConfig)
    scan: ScanConfig = field(default_factory=ScanConfig)
    person: PersonConfig = field(default_factory=PersonConfig)
    track: TrackConfig = field(default_factory=TrackConfig)
    faces: FaceConfig = field(default_factory=FaceConfig)
    presence: PresenceSettings = field(default_factory=PresenceSettings)
    web: WebConfig = field(default_factory=WebConfig)
    alert: AlertConfig = field(default_factory=AlertConfig)
    config_path: Path | None = None

    def data_dir(self) -> Path:
        override = os.environ.get("REACHY_SENTRY_DATA")
        path = Path(override).expanduser() if override else Path.home() / ".local" / "share" / "reachy-sentry"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def config_file(self) -> Path:
        if self.config_path is not None:
            return self.config_path
        return Path.home() / ".config" / "reachy-sentry" / "config.yaml"


def _empty_schedule(timezone: str) -> Schedule:
    return Schedule(timezone, ())


def _legacy_all_day(schedule: Schedule) -> bool:
    """The all-week window older versions wrote as the default."""

    if len(schedule.windows) != 1:
        return False
    window = schedule.windows[0]
    return window.days == frozenset(range(7)) and window.start_minute == 0 and window.end_minute == 24 * 60


def default_poses() -> list[Pose]:
    return [
        Pose(25, 6, None, 1.2, 2.0),
        Pose(0, 0, None, 1.0, 1.5),
        Pose(-25, -4, None, 1.2, 2.0),
        Pose(0, 8, None, 1.0, 1.5),
    ]


def _pose(raw: dict) -> Pose:
    try:
        return Pose(
            yaw_deg=float(raw.get("yaw", 0)),
            pitch_deg=float(raw.get("pitch", 0)),
            body_yaw_deg=None if raw.get("body_yaw") is None else float(raw["body_yaw"]),
            duration_s=float(raw.get("duration_s", 1.0)),
            hold_s=float(raw.get("hold_s", 1.0)),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid patrol pose: {raw}") from exc


def from_dict(raw: dict, path: Path | None = None) -> AppConfig:
    robot = raw.get("robot") or {}
    homekit = raw.get("homekit") or {}
    camera = raw.get("camera") or {}
    duty = raw.get("sentry") if isinstance(raw.get("sentry"), dict) else (raw.get("guard") or {})
    patrol = raw.get("patrol") or {}
    scan = raw.get("scan") or {}
    person = raw.get("person") or {}
    track = raw.get("track") or {}
    faces = raw.get("faces") or {}
    web = raw.get("web") or {}
    alert = raw.get("alert") or {}
    presence_raw = raw.get("presence") or {}
    timezone = str(duty.get("timezone") or "Europe/Amsterdam")
    schedule_raw = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else {}
    edited = bool(schedule_raw.get("edited"))
    try:
        if "schedule" in raw and raw["schedule"] is not None:
            schedule = schedule_from_dict(raw["schedule"], timezone)
        else:
            schedule = _empty_schedule(timezone)
    except ScheduleError as exc:
        raise ConfigError(str(exc)) from exc
    if not edited and _legacy_all_day(schedule):
        schedule = _empty_schedule(schedule.timezone)
    poses_raw = patrol.get("poses")
    poses = [_pose(item) for item in poses_raw] if poses_raw else default_poses()
    fallbacks = tuple(str(item) for item in robot.get("fallbacks") or DOCUMENTED_FALLBACKS)
    pin = homekit.get("pin")
    return AppConfig(
        robot=RobotConfig(
            host=str(robot.get("host") or DEFAULT_HOST),
            fallbacks=fallbacks,
            port=int(robot.get("port") or 8000),
            prefer_localhost=bool(robot.get("prefer_localhost", True)),
        ),
        homekit=HomeKitConfig(
            name=str(homekit.get("name") or "Reachy Mini"),
            bridge_name=_display_name(homekit.get("bridge_name"), "Reachy Sentry"),
            switch_name=_display_name(homekit.get("switch_name"), "Sentry", previous_switch_name(), "Guard"),
            detection_name=_display_name(homekit.get("detection_name"), "Detection", previous_detection_name()),
            port=int(homekit.get("port") or 51827),
            bridge=bool(homekit.get("bridge", False)),
            pin=str(pin) if pin else None,
            advertise_ip=homekit.get("advertise_ip") or None,
        ),
        camera=CameraConfig(
            width=int(camera.get("width") or 640),
            height=int(camera.get("height") or 480),
            fps=int(camera.get("fps") or 8),
            bitrate_kbps=int(camera.get("bitrate_kbps") or 700),
            gop_frames=int(camera.get("gop_frames") or 16),
            prebuffer_s=float(camera.get("prebuffer_s") or 4),
            fragment_s=max(4.0, float(camera.get("fragment_s") or 4)),
            sensitivity=float(camera.get("sensitivity") if camera.get("sensitivity") is not None else 0.55),
            audio=bool(camera.get("audio", True)),
            audio_device=str(camera.get("audio_device") or "reachymini_audio_src"),
            dump_recordings=bool(camera.get("dump_recordings", True)),
        ),
        sentry=SentryConfig(
            timezone=timezone,
            sleep_when_idle=bool(duty.get("sleep_when_idle", False)),
            idle_sleep_s=float(0 if duty.get("idle_sleep_s") is None else duty.get("idle_sleep_s")),
            motion_hold_s=float(duty.get("motion_hold_s") or 8),
            alert_cooldown_s=float(duty.get("alert_cooldown_s") or 25),
            mask_tail_s=float(duty.get("mask_tail_s") if duty.get("mask_tail_s") is not None else 0.7),
            enroll_wake_s=float(duty.get("enroll_wake_s") or 120),
            head_yaw_limit_deg=float(duty.get("head_yaw_limit_deg") or 40),
            body_yaw_limit_deg=float(duty.get("body_yaw_limit_deg") or 160),
            look_duration_s=float(duty.get("look_duration_s") or 0.6),
            doa_deadzone_deg=float(duty.get("doa_deadzone_deg") if duty.get("doa_deadzone_deg") is not None else 8),
            motion_deadzone=float(duty.get("motion_deadzone") if duty.get("motion_deadzone") is not None else 0.18),
            wake_mask_s=float(duty.get("wake_mask_s") or 4),
            sound_triggers_motion=bool(duty.get("sound_triggers_motion", True)),
            sound_repeat_limit=max(0, int(duty.get("sound_repeat_limit", 3))),
            yaw_gain_deg=float(duty.get("yaw_gain_deg") or 35),
            pitch_gain_deg=float(duty.get("pitch_gain_deg") or 20),
            run_after_reboot=bool(duty.get("run_after_reboot", False)),
            pattern_on=str(duty.get("pattern_on") or "sweep"),
            pattern_off=str(duty.get("pattern_off") or "pet"),
        ),
        schedule=schedule,
        schedule_edited=edited,
        patrol=PatrolConfig(interval_s=float(patrol.get("interval_s") if patrol.get("interval_s") is not None else 20), poses=poses),
        scan=_scan(scan),
        person=PersonConfig(
            enabled=bool(person.get("enabled", True)),
            input_size=_size(person.get("input_size", 320)),
            threads=max(1, min(4, int(person.get("threads") or 1))),
            score=_num(person, "score", 0.45),
            min_height=_num(person, "min_height", 0.12),
            track_interval_s=max(0.2, _num(person, "track_interval_s", 0.5)),
            scan_interval_s=max(0.2, _num(person, "scan_interval_s", 1.0)),
        ),
        track=TrackConfig(
            enabled=bool(track.get("enabled", True)),
            lost_s=max(0.5, _num(track, "lost_s", 4.0)),
            deadzone=min(0.9, max(0.0, _num(track, "deadzone", 0.12))),
            gain=min(1.5, max(0.1, _num(track, "gain", 0.7))),
            move_s=max(0.3, _num(track, "move_s", 0.7)),
            visible_s=max(0.5, _num(track, "visible_s", 1.5)),
            repeat_s=max(0.0, _num(track, "repeat_s", 60.0)),
        ),
        faces=FaceConfig(
            threshold=float(faces.get("threshold") if faces.get("threshold") is not None else 0.82),
            max_samples=int(faces.get("max_samples") or 5),
        ),
        presence=_presence(presence_raw),
        web=WebConfig(host=str(web.get("host") or "0.0.0.0"), port=int(web.get("port") or 8091)),
        alert=AlertConfig(
            say=bool(alert.get("say", False)),
            unknown_text=_display_name(alert.get("unknown_text"), "Unknown person detected", previous_unknown_text()),
            known_text=_display_name(alert.get("known_text"), "{name} was seen", previous_known_text()),
        ),
        config_path=path,
    )


def _num(raw: dict, key: str, default: float) -> float:
    value = raw.get(key)
    try:
        return float(default if value is None else value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid number for {key}: {value}") from exc


def _size(value) -> int:
    try:
        size = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid person.input_size: {value}") from exc
    if size % 32 or not 160 <= size <= 416:
        raise ConfigError("person.input_size must be a multiple of 32 between 160 and 416")
    return size


def _scan(raw: dict) -> ScanConfig:
    """The sweep. Yaw is clamped to ±150° and the body to ±150° (the SDK allows ±160°)."""

    pitches = raw.get("pitches_deg")
    try:
        pitch_list = tuple(max(-10.0, min(15.0, float(p))) for p in pitches) if pitches else (0.0, 8.0, -4.0)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"Invalid scan.pitches_deg: {pitches}") from exc
    return ScanConfig(
        enabled=bool(raw.get("enabled", True)),
        yaw_min_deg=max(-150.0, min(150.0, _num(raw, "yaw_min_deg", -90.0))),
        yaw_max_deg=max(-150.0, min(150.0, _num(raw, "yaw_max_deg", 90.0))),
        step_deg=max(5.0, _num(raw, "step_deg", 30.0)),
        pitches_deg=pitch_list,
        speed_deg_s=max(5.0, min(90.0, _num(raw, "speed_deg_s", 30.0))),
        dwell_s=max(0.5, _num(raw, "dwell_s", 3.0)),
        min_move_s=max(0.3, _num(raw, "min_move_s", 0.8)),
        body_follow=bool(raw.get("body_follow", True)),
        body_limit_deg=max(0.0, min(150.0, _num(raw, "body_limit_deg", 90.0))),
        body_follow_deg=max(5.0, min(60.0, _num(raw, "body_follow_deg", 30.0))),
    )


def load_config(path: str | Path | None = None) -> AppConfig:
    chosen = path or os.environ.get(CONFIG_ENV)
    if chosen:
        file = Path(chosen).expanduser()
        if not file.is_file():
            raise ConfigError(f"Configuration file not found: {file}")
        raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
        return _load_raw(raw, file)
    home = Path.home() / ".config" / "reachy-sentry" / "config.yaml"
    local = Path("config.yaml")
    for candidate in (home, local):
        if candidate.is_file():
            raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            return _load_raw(raw, candidate)
    return from_dict({})


def _display_name(value, default: str, *previous: str) -> str:
    text = str(value).strip() if value else ""
    if not text or text in previous:
        return default
    return text


def _load_raw(raw: dict, file: Path) -> AppConfig:
    config = from_dict(raw, file)
    schedule_raw = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else None
    legacy = bool(schedule_raw and schedule_raw.get("windows") and not config.schedule.windows and not config.schedule_edited)
    if legacy:
        save_config(config, file)
    return config


def to_dict(config: AppConfig) -> dict:
    def pose(item: Pose) -> dict:
        raw = {
            "yaw": item.yaw_deg,
            "pitch": item.pitch_deg,
            "duration_s": item.duration_s,
            "hold_s": item.hold_s,
        }
        if item.body_yaw_deg is not None:
            raw["body_yaw"] = item.body_yaw_deg
        return raw

    day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    windows = []
    for window in config.schedule.windows:
        from reachy_sentry.sentry import format_clock

        windows.append(
            {
                "days": [day_names[index] for index in sorted(window.days)],
                "start": format_clock(window.start_minute),
                "end": format_clock(window.end_minute),
                **({"pattern": window.pattern} if window.pattern else {}),
            }
        )
    return {
        "robot": {
            "host": config.robot.host,
            "fallbacks": list(config.robot.fallbacks),
            "port": config.robot.port,
            "prefer_localhost": config.robot.prefer_localhost,
        },
        "homekit": {
            "name": config.homekit.name,
            "bridge_name": config.homekit.bridge_name,
            "switch_name": config.homekit.switch_name,
            "detection_name": config.homekit.detection_name,
            "port": config.homekit.port,
            "bridge": config.homekit.bridge,
            "pin": config.homekit.pin,
            "advertise_ip": config.homekit.advertise_ip,
        },
        "sentry": {
            "timezone": config.sentry.timezone,
            "sleep_when_idle": config.sentry.sleep_when_idle,
            "idle_sleep_s": config.sentry.idle_sleep_s,
            "motion_hold_s": config.sentry.motion_hold_s,
            "alert_cooldown_s": config.sentry.alert_cooldown_s,
            "mask_tail_s": config.sentry.mask_tail_s,
            "enroll_wake_s": config.sentry.enroll_wake_s,
            "head_yaw_limit_deg": config.sentry.head_yaw_limit_deg,
            "body_yaw_limit_deg": config.sentry.body_yaw_limit_deg,
            "look_duration_s": config.sentry.look_duration_s,
            "doa_deadzone_deg": config.sentry.doa_deadzone_deg,
            "motion_deadzone": config.sentry.motion_deadzone,
            "wake_mask_s": config.sentry.wake_mask_s,
            "sound_triggers_motion": config.sentry.sound_triggers_motion,
            "sound_repeat_limit": config.sentry.sound_repeat_limit,
            "yaw_gain_deg": config.sentry.yaw_gain_deg,
            "pitch_gain_deg": config.sentry.pitch_gain_deg,
            "run_after_reboot": config.sentry.run_after_reboot,
            "pattern_on": config.sentry.pattern_on,
            "pattern_off": config.sentry.pattern_off,
        },
        "schedule": {
            "timezone": config.schedule.timezone,
            "edited": bool(config.schedule_edited),
            "windows": windows,
        },
        "patrol": {"interval_s": config.patrol.interval_s, "poses": [pose(item) for item in config.patrol.poses]},
        "camera": {
            "width": config.camera.width,
            "height": config.camera.height,
            "fps": config.camera.fps,
            "bitrate_kbps": config.camera.bitrate_kbps,
            "gop_frames": config.camera.gop_frames,
            "prebuffer_s": config.camera.prebuffer_s,
            "fragment_s": config.camera.fragment_s,
            "sensitivity": config.camera.sensitivity,
            "audio": config.camera.audio,
            "audio_device": config.camera.audio_device,
            "dump_recordings": config.camera.dump_recordings,
        },
        "scan": {
            "enabled": config.scan.enabled,
            "yaw_min_deg": config.scan.yaw_min_deg,
            "yaw_max_deg": config.scan.yaw_max_deg,
            "step_deg": config.scan.step_deg,
            "pitches_deg": list(config.scan.pitches_deg),
            "speed_deg_s": config.scan.speed_deg_s,
            "dwell_s": config.scan.dwell_s,
            "min_move_s": config.scan.min_move_s,
            "body_follow": config.scan.body_follow,
            "body_limit_deg": config.scan.body_limit_deg,
            "body_follow_deg": config.scan.body_follow_deg,
        },
        "person": {
            "enabled": config.person.enabled,
            "input_size": config.person.input_size,
            "threads": config.person.threads,
            "score": config.person.score,
            "min_height": config.person.min_height,
            "track_interval_s": config.person.track_interval_s,
            "scan_interval_s": config.person.scan_interval_s,
        },
        "track": {
            "enabled": config.track.enabled,
            "lost_s": config.track.lost_s,
            "deadzone": config.track.deadzone,
            "gain": config.track.gain,
            "move_s": config.track.move_s,
            "visible_s": config.track.visible_s,
            "repeat_s": config.track.repeat_s,
        },
        "faces": {"threshold": config.faces.threshold, "max_samples": config.faces.max_samples},
        "presence": {
            "auto_sentry": config.presence.auto_sentry,
            "grace_s": config.presence.grace_s,
            "poll_s": config.presence.poll_s,
            "devices": [
                {"name": item.name, "address": item.address} for item in config.presence.devices
            ],
        },
        "web": {"host": config.web.host, "port": config.web.port},
        "alert": {
            "say": config.alert.say,
            "unknown_text": config.alert.unknown_text,
            "known_text": config.alert.known_text,
        },
    }


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    target = path or config.config_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(to_dict(config), sort_keys=False, allow_unicode=True), encoding="utf-8")
    config.config_path = target
    return target


def replace_schedule(config: AppConfig, windows: list[dict], timezone: str | None = None) -> None:
    tz_name = timezone or config.schedule.timezone
    try:
        parsed = tuple(window_from_dict(item) for item in windows)
        schedule_from_dict({"timezone": tz_name, "windows": []}, tz_name)
    except ScheduleError as exc:
        raise ConfigError(str(exc)) from exc
    config.schedule = Schedule(timezone=tz_name, windows=parsed)
    config.schedule_edited = True
    config.sentry.timezone = tz_name


def _presence(raw: dict) -> PresenceSettings:
    devices: list[PresenceDevice] = []
    for item in raw.get("devices") or []:
        if not isinstance(item, dict):
            continue
        address = str(item.get("address") or "").strip()
        name = str(item.get("name") or "").strip() or address
        if address:
            devices.append(PresenceDevice(name=name, address=address))
    grace = raw.get("grace_s")
    poll = raw.get("poll_s")
    return PresenceSettings(
        auto_sentry=bool(raw.get("auto_sentry", raw.get("auto_guard", False))),
        grace_s=max(0.0, float(300 if grace is None else grace)),
        poll_s=max(5.0, float(20 if poll is None else poll)),
        devices=devices,
    )


def replace_presence(config: AppConfig, payload: dict) -> PresenceSettings:
    if "auto_sentry" in payload:
        config.presence.auto_sentry = bool(payload.get("auto_sentry"))
    if "grace_s" in payload:
        config.presence.grace_s = max(0.0, float(payload.get("grace_s")))
    if "poll_s" in payload:
        config.presence.poll_s = max(5.0, float(payload.get("poll_s")))
    if "devices" in payload:
        parsed = _presence({"devices": list(payload.get("devices") or [])})
        config.presence.devices = parsed.devices
    return config.presence
