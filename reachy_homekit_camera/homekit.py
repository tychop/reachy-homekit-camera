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
from pathlib import Path
from typing import Callable

from pyhap.accessory import Accessory, Bridge
from pyhap.accessory_driver import AccessoryDriver
from pyhap.camera import (
    VIDEO_CODEC_PARAM_LEVEL_TYPES,
    VIDEO_CODEC_PARAM_PROFILE_ID_TYPES,
    Camera,
)
from pyhap.const import CATEGORY_SWITCH
from pyhap.hds_recording import RecordingPacket
from pyhap.hksv_recording import (
    AudioCodecConfiguration,
    AudioCodecType,
    AudioSampleRate,
    MediaContainerConfiguration,
)

from reachy_homekit_camera import __version__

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
        self._prebuffer_ms = int(runtime.config.camera.prebuffer_s * 1000)
        self._fragment_ms = int(runtime.config.camera.fragment_s * 1000)
        self._bitrate = int(runtime.config.camera.bitrate_kbps)
        super().__init__(options, driver, display_name)
        _stamp(self, "Reachy Mini Wireless")

    def _default_recording_configs(self, options):
        general, video, audio = super()._default_recording_configs(options)
        general.prebuffer_length_ms = self._prebuffer_ms
        general.media_containers = [MediaContainerConfiguration(fragment_length_ms=max(500, self._fragment_ms))]
        for item in video:
            item.bitrate_kbps = self._bitrate
            item.iframe_interval_ms = max(500, self._fragment_ms)
            item.profile = [VIDEO_CODEC_PARAM_PROFILE_ID_TYPES["BASELINE"][0]]
            item.level = [VIDEO_CODEC_PARAM_LEVEL_TYPES["TYPE3_1"][0]]
        if self.runtime.audio_enabled:
            # Exactly what the always-on AAC encoder produces: AAC-LC, mono, 16 kHz.
            audio = [
                AudioCodecConfiguration(
                    codec_type=AudioCodecType.AAC_LC,
                    channels=1,
                    sample_rate=AudioSampleRate.KHZ_16,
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
        pipeline = self.runtime.pipeline
        init = None
        preroll: list[bytes] = []
        subscription = None
        for _ in range(40):
            init, preroll, subscription = pipeline.subscribe_recording(audio=self._recording_with_audio())
            if init:
                break
            pipeline.unsubscribe_recording(subscription)
            subscription = None
            await asyncio.sleep(0.1)
        if subscription is None or init is None:
            return
        try:
            yield RecordingPacket(data=init)
            for fragment in preroll:
                yield RecordingPacket(data=fragment)
            while True:
                item = await asyncio.to_thread(subscription.queue.get)
                if item is None:
                    yield RecordingPacket(data=b"", is_last=True)
                    return
                yield RecordingPacket(data=item)
        finally:
            pipeline.unsubscribe_recording(subscription)

    def publish_motion(self, detected: bool) -> None:
        loop = getattr(self.driver, "loop", None)
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self.set_motion_detected, bool(detected))
            return
        self.set_motion_detected(bool(detected))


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


def _pairing_file(runtime) -> Path:
    return runtime.config.data_dir() / "pairing.json"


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


def make_driver(runtime) -> tuple[AccessoryDriver, ReachyCamera, GuardSwitch | None]:
    pin, setup_id = _load_or_create_pairing(runtime)
    driver = AccessoryDriver(
        address=runtime.advertise_ip,
        listen_address="0.0.0.0",
        port=runtime.config.homekit.port,
        persist_file=str(runtime.config.data_dir() / "homekit.state"),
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
        root = camera
        service = camera.add_preload_service("Switch")
        service.configure_char(
            "On",
            value=runtime.switch_on,
            setter_callback=lambda value, *a, **k: runtime.set_switch(bool(value)),
        )
        detection_service = camera.add_preload_service("Switch")
        runtime._detection_char = detection_service.configure_char(
            "On",
            value=runtime.detection_on,
            setter_callback=lambda value, *a, **k: runtime.set_detection(bool(value)),
        )
    driver.add_accessory(root)
    if switch is not None:
        switch.on_char.set_value(runtime.switch_on, should_notify=False)
        runtime._detection_char.set_value(runtime.detection_on, should_notify=False)
    runtime.homekit_root = root
    runtime.driver = driver
    return driver, camera, switch
