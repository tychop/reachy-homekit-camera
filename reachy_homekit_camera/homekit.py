"""HomeKit camera through HAP-python >= 5.1.

That release has classic HomeKit Secure Video: CameraRecordingManagement,
a linked motion sensor, and recording fragments over the HomeKit Data Stream.
Live view stays the older RTP/SRTP session. It runs in-process on the Pi,
without Node or a second media server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Callable

from pyhap.accessory import Accessory, Bridge, get_topic
from pyhap.accessory_driver import AccessoryDriver
from pyhap.camera import (
    VIDEO_CODEC_PARAM_LEVEL_TYPES,
    VIDEO_CODEC_PARAM_PROFILE_ID_TYPES,
    Camera,
)
from pyhap.const import CATEGORY_SWITCH
from pyhap.hds_recording import RecordingPacket
from pyhap.hksv_recording import (
    VideoAttributes,
    AudioCodecConfiguration,
    AudioCodecType,
    AudioSampleRate,
    MediaContainerConfiguration,
)

from reachy_homekit_camera import __version__
from reachy_homekit_camera.homekit_access import AccessLog, install as install_access_log

log = logging.getLogger("reachy_guard.homekit")


def camera_options(runtime) -> dict:
    camera = runtime.config.camera
    ip = runtime.advertise_ip
    return {
        "address": ip,
        "srtp": True,
        "stream_count": 1,
        "recording": True,
        "video": {
            "codec": {
                "profiles": [VIDEO_CODEC_PARAM_PROFILE_ID_TYPES["BASELINE"]],
                "levels": [VIDEO_CODEC_PARAM_LEVEL_TYPES["TYPE3_1"]],
            },
            "resolutions": [[camera.width, camera.height, camera.fps]],
        },
        "audio": {"codecs": [{"type": "OPUS", "samplerate": 16}]},
        # The Home app shows a "Record audio" switch for the recording. On by default.
        "recording_audio": bool(runtime.audio_enabled),
    }


class ReachyCamera(Camera):
    def __init__(self, driver, display_name: str, options: dict, runtime) -> None:
        self.runtime = runtime
        # HomeKit Secure Video cameras use a 4000 ms fragment (HAP-NodeJS, homebridge-camera-ffmpeg).
        self._fragment_ms = max(4000, int(runtime.config.camera.fragment_s * 1000))
        self._prebuffer_ms = max(4000, int(runtime.config.camera.prebuffer_s * 1000), self._fragment_ms)
        self._bitrate = int(runtime.config.camera.bitrate_kbps)
        self.last_motion_push: dict | None = None
        self.recording_sessions = 0
        self.access_log = AccessLog()
        super().__init__(options, driver, display_name)
        _stamp(self, "Reachy Mini Wireless")

    def _default_recording_configs(self, options):
        general, video, audio = super()._default_recording_configs(options)
        general.prebuffer_length_ms = self._prebuffer_ms
        general.media_containers = [MediaContainerConfiguration(fragment_length_ms=max(500, self._fragment_ms))]
        for item in video:
            item.bitrate_kbps = self._bitrate
            item.iframe_interval_ms = max(500, self._fragment_ms)
            # HomeKit Secure Video only picks a recording configuration when the camera offers what the
            # specification requires: H.264 at 1920x1080 and 1280x720, at 15 fps and at 24 or 30 fps
            # (Baseline, Main and High, levels 3.1 to 4.0). A camera that only offers its own small stream
            # (here 640x480 at 8 fps) is accepted by the Home app but never selected by the hub, so there
            # is no recording and no activity notification. The real stream stays as it is.
            item.profile = [VIDEO_CODEC_PARAM_PROFILE_ID_TYPES[name][0] for name in ("BASELINE", "MAIN", "HIGH")]
            item.level = [VIDEO_CODEC_PARAM_LEVEL_TYPES[name][0] for name in ("TYPE3_1", "TYPE3_2", "TYPE4_0")]
            # Every advertised recording resolution must use 15 or 24/30 fps. Working HAP-NodeJS
            # cameras (homebridge-camera-ffmpeg, Scrypted) offer 320x240@15 (Apple Watch), 640x480@30,
            # and 1280x720 / 1920x1080 at 15 and 30. Our live stream is 640x480@8; offering that
            # here is rejected by the hub, which then never writes SelectedCameraRecordingConfiguration.
            item.attributes = [
                VideoAttributes(320, 240, 15),
                VideoAttributes(640, 480, 30),
                VideoAttributes(1280, 720, 15),
                VideoAttributes(1280, 720, 30),
                VideoAttributes(1920, 1080, 15),
                VideoAttributes(1920, 1080, 30),
            ]
        if self.runtime.audio_enabled:
            # Exactly what the always-on AAC encoder produces: AAC-LC, mono, 32 kHz (see audio.AAC_SAMPLE_RATE).
            audio = [
                AudioCodecConfiguration(
                    codec_type=AudioCodecType.AAC_LC,
                    channels=1,
                    sample_rate=AudioSampleRate.KHZ_32,
                    max_audio_bitrate_kbps=32,
                )
            ]
        return general, video, audio

    def get_snapshot(self, image_size):  # noqa: ANN001 - HAP-signatuur
        return self.runtime.latest_jpeg

    async def start_stream(self, session_info, stream_config) -> bool:
        return bool(
            await asyncio.to_thread(self.runtime.rtp.start, session_info, stream_config, self.runtime.pipeline)
        )

    async def stop_stream(self, session_info) -> None:
        await asyncio.to_thread(self.runtime.rtp.stop, session_info, self.runtime.pipeline)

    async def reconfigure_stream(self, session_info, stream_config) -> bool:
        await self.stop_stream(session_info)
        return await self.start_stream(session_info, stream_config)

    def _recording_with_audio(self) -> bool:
        """True when the hub asked for audio in recordings and the microphone is running."""

        try:
            return bool(self.runtime.audio_enabled and self.recording_audio_active)
        except Exception:  # noqa: BLE001 - never let this stop a recording
            return False

    async def handle_recording_stream(self, stream_id: int):
        self.recording_sessions += 1
        from reachy_homekit_camera.fmp4 import describe_segment
        from reachy_homekit_camera.recording import selected_audio, selected_video

        target = selected_video(self.selected_recording_configuration, self._fragment_ms / 1000.0)
        audio_sel = selected_audio(self.selected_recording_configuration)
        with_audio = self._recording_with_audio()
        log.info(
            "The Home hub opened recording stream %s (session %d), selected video %s, audio %s (RecordingAudioActive=%s, mux_audio=%s)",
            stream_id,
            self.recording_sessions,
            f"{target.width}x{target.height}@{target.fps}" if target else "unknown",
            (
                f"{audio_sel.codec} {audio_sel.channels}ch {audio_sel.sample_rate} Hz max {audio_sel.max_bitrate_kbps} kbit/s"
                if audio_sel
                else "none"
            ),
            self.recording_audio_active,
            with_audio,
        )
        session = self.runtime.open_recording_session(
            self.selected_recording_configuration,
            audio=with_audio,
        )
        if session is None:
            log.warning("Could not start a recording encode for stream %s", stream_id)
            return
        try:
            first = True
            while True:
                packet = await asyncio.to_thread(session.next_packet)
                if packet is None:
                    return
                if first:
                    info = describe_segment(packet.data)
                    log.info(
                        "Recording stream %s mediaInitialization %s bytes boxes=%s size=%sx%s mp4a=%s",
                        stream_id,
                        info.get("bytes"),
                        info.get("boxes"),
                        info.get("width"),
                        info.get("height"),
                        b"mp4a" in packet.data,
                    )
                    first = False
                # An empty last packet is ffmpeg ending; the hub usually closes the stream itself.
                if not packet.data and packet.is_last:
                    return
                yield RecordingPacket(data=packet.data, is_last=False)
        finally:
            self.runtime.close_recording_session(session)

    def publish_motion(self, detected: bool) -> None:
        loop = getattr(self.driver, "loop", None)
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._push_motion, bool(detected))
            return
        self._push_motion(bool(detected))

    def _push_motion(self, detected: bool) -> None:
        """Flip MotionDetected and log who was subscribed to hear about it."""

        self.set_motion_detected(detected)
        status = self.hksv_status()
        self.last_motion_push = {
            "detected": detected,
            "at": time.time(),
            "subscribers": status["motion_subscribers"],
        }
        log.info(
            "HomeKit motion %s pushed to %d subscribed controller(s); recording active=%s configured=%s camera on=%s",
            "TRUE" if detected else "false",
            status["motion_subscribers"],
            status["recording_active"],
            status["recording_configured"],
            status["camera_active"],
        )

    def hksv_status(self) -> dict:
        """What the Home hub did with this camera, for /api/status and the log."""

        subscribers: list[str] = []
        try:
            char = self._motion_detected_char
            iid = self.iid_manager.get_iid(char) if char is not None else None
            if iid is not None and self.aid is not None:
                topic = get_topic(self.aid, iid)
                subscribers = sorted({str(addr[0]) for addr in self.driver.topics.get(topic, ())})
        except Exception:  # noqa: BLE001 - diagnostics must never break the tick
            log.debug("Could not read the motion subscribers", exc_info=True)
        status = {
            "recording_active": bool(self.recording_active),
            "recording_configured": self.selected_recording_configuration is not None,
            "camera_active": bool(self.homekit_camera_active),
            "hub_connections": int(self.recording_connection_count),
            "motion_subscribers": len(subscribers),
            "motion_subscriber_hosts": subscribers,
            "motion_value": bool(self._motion_detected_char.value) if self._motion_detected_char else False,
            "last_motion_push": self.last_motion_push,
            "recording_sessions": self.recording_sessions,
            "selected_video": None,
            "selected_audio": None,
            "recording_audio_active": bool(self.recording_audio_active),
            "last_recording_dump": None,
            "access": self.access_log.as_dict(),
        }
        try:
            from reachy_homekit_camera.recording import selected_audio, selected_video

            target = selected_video(self.selected_recording_configuration, self._fragment_ms / 1000.0)
            if target is not None:
                status["selected_video"] = target.as_dict()
            audio_sel = selected_audio(self.selected_recording_configuration)
            if audio_sel is not None:
                status["selected_audio"] = audio_sel.as_dict()
        except Exception:  # noqa: BLE001
            pass
        try:
            session = getattr(self.runtime, "_recording_session", None)
            dump = getattr(session, "last_dump", None) if session is not None else None
            if dump is None:
                # Last closed session's sidecar, if the debug dump is enabled.
                sidecar = self.runtime.config.data_dir() / "hksv-dump" / "session.json"
                if sidecar.is_file():
                    import json

                    dump = json.loads(sidecar.read_text(encoding="utf-8"))
            if dump:
                status["last_recording_dump"] = {
                    k: dump.get(k)
                    for k in (
                        "packets",
                        "audio_requested",
                        "audio_frames_written",
                        "audio_packets",
                        "video_packets",
                        "mean_volume_db",
                        "max_volume_db",
                        "silent",
                        "fragments_with_audio_traf",
                        "audio_pts",
                        "video_pts",
                    )
                    if k in dump
                }
        except Exception:  # noqa: BLE001
            pass
        return status

    def recording_configuration_selected(self, configuration) -> None:
        try:
            video = configuration.video
            chosen = ", ".join(f"{a.width}x{a.height}@{a.frame_rate}" for a in video.attributes)
        except Exception:  # noqa: BLE001
            chosen = "unknown"
        log.info("The Home hub selected a recording configuration: video %s", chosen)

    def recording_state_changed(self) -> None:
        log.info(
            "Home recording settings changed: recording active=%s, camera on=%s, audio=%s",
            self.recording_active,
            self.homekit_camera_active,
            self.recording_audio_active,
        )


class GuardSwitch(Accessory):
    category = CATEGORY_SWITCH

    def __init__(
        self,
        driver,
        display_name: str,
        on_change: Callable[[bool], None],
        initial: bool = False,
        model: str = "Guard switch",
    ) -> None:
        super().__init__(driver, display_name)
        service = self.add_preload_service("Switch")
        self.on_char = service.configure_char("On", value=bool(initial), setter_callback=self._set)
        self._on_change = on_change
        _stamp(self, model)

    def _set(self, value, *args, **kwargs) -> None:
        self._on_change(bool(value))


def _stamp(accessory, model: str) -> None:
    info = accessory.get_service("AccessoryInformation")
    if info is None:
        return
    for name, value in {
        "Manufacturer": "Pollen Robotics",
        "Model": model,
        "FirmwareRevision": __version__,
        "SerialNumber": "reachy-guard",
    }.items():
        try:
            info.configure_char(name, value=value)
        except Exception:  # noqa: BLE001 - a missing characteristic is not fatal
            log.debug("Characteristic %s was not set", name)


def setup_uri(accessory) -> str:
    """X-HM URI without HAP-python's optional base36 import.

    `Accessory.xhm_uri` refers to `base36`, which is imported only with the
    QR extra. Without it the URI crashes and the camera would not start.
    The bit layout is the one HAP-python uses.
    """

    pin = accessory.driver.state.pincode
    if isinstance(pin, str):
        pin = pin.encode()
    payload = 0
    payload |= 0 & 0x7
    payload <<= 4
    payload |= 0 & 0xF
    payload <<= 8
    payload |= accessory.category & 0xFF
    payload <<= 4
    payload |= 2 & 0xF
    payload <<= 27
    payload |= int(pin.replace(b"-", b""), 10) & 0x7FFFFFFF
    encoded = _base36(payload).rjust(9, "0")
    setup_id = accessory.driver.state.setup_id
    if isinstance(setup_id, bytes):
        setup_id = setup_id.decode()
    return "X-HM://" + encoded + str(setup_id)


def _base36(number: int) -> str:
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if number <= 0:
        return "0"
    chars = []
    while number:
        number, rest = divmod(number, 36)
        chars.append(digits[rest])
    return "".join(reversed(chars))


_PIN = re.compile(r"\d{3}-\d{2}-\d{3}")
_BLOCKED_PINS = {
    "000-00-000",
    "111-11-111",
    "222-22-222",
    "333-33-333",
    "444-44-444",
    "555-55-555",
    "666-66-666",
    "777-77-777",
    "888-88-888",
    "999-99-999",
    "123-45-678",
    "876-54-321",
}


def _store_names(runtime) -> tuple[str, str]:
    """HAP store and setup-code files.

    The standalone camera (the default since 0.1.16) is a new HomeKit accessory with its own identity,
    so it gets its own files. The files of the old bridge stay untouched; going back to
    `homekit.bridge: true` (or an older version) finds the old pairing again.
    """

    if runtime.config.homekit.bridge:
        return "homekit.state", "pairing.json"
    return "homekit-camera.state", "pairing-camera.json"


def _pairing_file(runtime) -> Path:
    return runtime.config.data_dir() / _store_names(runtime)[1]


def _load_or_create_pairing(runtime) -> tuple[str, str]:
    """HAP-python stores the keys, not the setup code. We store it, or the QR changes on every start."""

    from pyhap.util import generate_pincode, generate_setup_id

    path = _pairing_file(runtime)
    saved: dict = {}
    if path.is_file():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = {}
    pin = str(runtime.config.homekit.pin or saved.get("pin") or "")
    if not _PIN.fullmatch(pin) or pin in _BLOCKED_PINS:
        pin = generate_pincode().decode()
        while pin in _BLOCKED_PINS:
            pin = generate_pincode().decode()
    setup_id = str(saved.get("setup_id") or "")
    if len(setup_id) != 4:
        setup_id = generate_setup_id()
    path.write_text(json.dumps({"pin": pin, "setup_id": setup_id}), encoding="utf-8")
    return pin, setup_id


def _announce_recording_changes(driver, camera, runtime) -> None:
    """Bump the HomeKit configuration number when the offered recordings changed.

    HAP-python leaves the configuration number alone when only characteristic values change, and the
    supported recording configurations are values. The Home hub caches what it read, so after an
    update that changes them (audio in 0.1.12, the required resolutions in 0.1.14) it would keep judging
    the old offer and never select a recording configuration. A new number makes it read the camera again.
    """

    marker = runtime.config.data_dir() / "recording-offer.sha"
    try:
        current = camera._supported_recording_hash()  # noqa: SLF001 - no public accessor
        previous = marker.read_text(encoding="utf-8").strip() if marker.is_file() else ""
        if current == previous:
            return
        driver.state.increment_config_version()
        driver.persist()
        marker.write_text(current + "\n", encoding="utf-8")
        log.info("The recording offer changed: HomeKit configuration number is now %s", driver.state.config_version)
    except Exception:  # noqa: BLE001 - never stop the camera for this
        log.warning("Could not announce the recording offer", exc_info=True)


def make_driver(runtime) -> tuple[AccessoryDriver, ReachyCamera, GuardSwitch | None]:
    pin, setup_id = _load_or_create_pairing(runtime)
    driver = AccessoryDriver(
        address=runtime.advertise_ip,
        listen_address="0.0.0.0",
        port=runtime.config.homekit.port,
        persist_file=str(runtime.config.data_dir() / _store_names(runtime)[0]),
        pincode=pin.encode(),
    )
    driver.state.setup_id = setup_id
    options = camera_options(runtime)
    camera = ReachyCamera(driver, runtime.config.homekit.name, options, runtime)
    switch: GuardSwitch | None = None
    if runtime.config.homekit.bridge:
        root: Accessory = Bridge(driver, runtime.config.homekit.bridge_name)
        switch = GuardSwitch(
            driver,
            runtime.config.homekit.switch_name,
            runtime.set_switch,
            initial=runtime.switch_on,
        )
        detection = GuardSwitch(
            driver,
            runtime.config.homekit.detection_name,
            runtime.set_detection,
            initial=runtime.detection_on,
            model="Detection switch",
        )
        root.add_accessory(camera)
        root.add_accessory(switch)
        root.add_accessory(detection)
        runtime._detection_char = detection.on_char
        _stamp(root, "Reachy Guard")
    else:
        # A standalone camera accessory (aid 1, category camera), like a real HomeKit camera. Home hubs
        # do not set up Secure Video recording for a camera behind a bridge. Guard and Detection are
        # switch services on the camera itself.
        root = camera
        service = camera.add_preload_service("Switch", chars=["Name", "ConfiguredName"])
        service.configure_char("Name", value=runtime.config.homekit.switch_name)
        service.configure_char("ConfiguredName", value=runtime.config.homekit.switch_name)
        service.configure_char(
            "On",
            value=runtime.switch_on,
            setter_callback=lambda value, *a, **k: runtime.set_switch(bool(value)),
        )
        detection_service = camera.add_preload_service("Switch", chars=["Name", "ConfiguredName"])
        detection_service.configure_char("Name", value=runtime.config.homekit.detection_name)
        detection_service.configure_char("ConfiguredName", value=runtime.config.homekit.detection_name)
        runtime._detection_char = detection_service.configure_char(
            "On",
            value=runtime.detection_on,
            setter_callback=lambda value, *a, **k: runtime.set_detection(bool(value)),
        )
    driver.add_accessory(root)
    if switch is not None:
        switch.on_char.set_value(runtime.switch_on, should_notify=False)
        runtime._detection_char.set_value(runtime.detection_on, should_notify=False)
    _announce_recording_changes(driver, camera, runtime)
    install_access_log(driver, camera)
    runtime.homekit_root = root
    runtime.driver = driver
    return driver, camera, switch
