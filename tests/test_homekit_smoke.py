import pytest

pytest.importorskip("pyhap")

from pyhap.hksv_recording import SupportedRecordingConfiguration
from pyhap.util import base64_to_bytes

from reachy_homekit_camera.config import from_dict
from reachy_homekit_camera.homekit import make_driver, setup_uri
from reachy_homekit_camera.robot import MockRobot
from reachy_homekit_camera.runtime import Runtime
import threading


def test_camera_exposes_hksv_motion_and_the_guard_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({"homekit": {"bridge": True}}), MockRobot(), threading.Event(), "127.0.0.1")
    driver, camera, switch = make_driver(runtime)
    try:
        assert camera.get_service("CameraRTPStreamManagement") is not None
        assert camera.get_service("MotionSensor") is not None
        recording = camera.get_service("CameraRecordingManagement")
        assert recording is not None
        raw = recording.get_characteristic("SupportedCameraRecordingConfiguration").value
        decoded = SupportedRecordingConfiguration.decode(base64_to_bytes(raw))
        assert decoded.prebuffer_length_ms == 4000
        assert switch is not None
        assert switch.get_service("Switch") is not None
        assert camera.get_snapshot({}) == runtime.latest_jpeg
        uri = setup_uri(driver.accessory)
        assert uri.startswith("X-HM://")
        pin = driver.state.pincode
    finally:
        driver.loop.close()
    again, _, _ = make_driver(runtime)
    try:
        assert again.state.pincode == pin
        assert setup_uri(again.accessory) == uri
    finally:
        again.loop.close()


def test_camera_advertises_aac_lc_recording_audio_and_opus_live_audio(tmp_path, monkeypatch):
    from pyhap.hksv_recording import AudioSampleRate

    from reachy_homekit_camera.homekit import camera_options

    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    if not runtime.audio_enabled:
        pytest.skip("ffmpeg is not installed")
    driver, camera, _switch = make_driver(runtime)
    try:
        options = camera_options(runtime)
        _general, _video, audio = camera._default_recording_configs(options)
        assert [(item.codec_type.name, item.channels, item.sample_rate) for item in audio] == [
            ("AAC_LC", 1, AudioSampleRate.KHZ_32)
        ]
        assert options["audio"]["codecs"][0]["type"] == "OPUS"
        assert options["recording_audio"] is True
    finally:
        driver.loop.close()


def test_motion_event_reaches_a_subscribed_controller_and_is_reported(tmp_path, monkeypatch):
    from pyhap.accessory import get_topic

    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    driver, camera, _switch = make_driver(runtime)
    try:
        sent = []
        monkeypatch.setattr(driver, "async_send_event", lambda topic, data, sender, immediate: sent.append((topic, data)))
        topic = get_topic(camera.aid, camera.iid_manager.get_iid(camera._motion_detected_char))
        status = camera.hksv_status()
        assert status["motion_subscribers"] == 0 and status["recording_active"] is False
        assert status["recording_configured"] is False and status["camera_active"] is True
        # Without a subscriber nothing is sent (the hub has not asked for motion events).
        camera._push_motion(True)
        assert sent == [] and camera.last_motion_push["subscribers"] == 0
        camera._push_motion(False)
        # A hub that subscribes gets the event.
        driver.async_subscribe_client_topic(("203.0.113.9", 51000), topic, True)
        assert camera.hksv_status()["motion_subscribers"] == 1
        assert camera.hksv_status()["motion_subscriber_hosts"] == ["203.0.113.9"]
        camera.publish_motion(True)
        assert [item[0] for item in sent] == [topic]
        assert sent[0][1]["value"] is True
        assert camera.last_motion_push["detected"] is True and camera.last_motion_push["subscribers"] == 1
        assert runtime.status()["homekit"]["recording"] is None or "recording_active" in runtime.status()["homekit"]["recording"]
    finally:
        driver.loop.close()


def test_recording_offers_what_homekit_secure_video_requires(tmp_path, monkeypatch):
    import pyhap.hksv_recording as hksv

    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    driver, camera, _switch = make_driver(runtime)
    try:
        raw = camera.get_service("CameraRecordingManagement").get_characteristic("SupportedVideoRecordingConfiguration").value
        video = hksv.decode_supported_video(base64_to_bytes(raw))
        offered = {(a.width, a.height, a.frame_rate) for item in video for a in item.attributes}
        # The hub only selects a recording configuration when these are offered, all at 15 or 30 fps.
        assert offered == {
            (320, 240, 15),
            (640, 480, 30),
            (1280, 720, 15),
            (1280, 720, 30),
            (1920, 1080, 15),
            (1920, 1080, 30),
        }
        assert all(fps in {15, 30} for _, _, fps in offered)
        assert (640, 480, 8) not in offered
        assert len(video[0].profile) == 3 and len(video[0].level) == 3
        general = hksv.SupportedRecordingConfiguration.decode(
            base64_to_bytes(
                camera.get_service("CameraRecordingManagement")
                .get_characteristic("SupportedCameraRecordingConfiguration")
                .value
            )
        )
        assert general.prebuffer_length_ms >= 4000
        assert general.media_containers[0].fragment_length_ms >= 4000
    finally:
        driver.loop.close()


def test_changed_recording_offer_bumps_the_homekit_configuration_number_once(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    versions = []
    for _ in range(3):
        driver, _camera, _switch = make_driver(runtime)
        versions.append(driver.state.config_version)
        driver.loop.close()
    assert versions[1] == versions[0]  # unchanged offer, unchanged number
    assert versions[2] == versions[0]
    (tmp_path / "recording-offer.sha").write_text("old\n")
    driver, _camera, _switch = make_driver(runtime)
    try:
        assert driver.state.config_version == versions[0] + 1
        assert (tmp_path / "recording-offer.sha").read_text().strip() != "old"
    finally:
        driver.loop.close()


def test_recording_audio_offer_matches_hap_nodejs_byte_for_byte(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    if not runtime.audio_enabled:
        pytest.skip("ffmpeg is not installed")
    driver, camera, _switch = make_driver(runtime)
    try:
        recording = camera.get_service("CameraRecordingManagement")
        audio = base64_to_bytes(recording.get_characteristic("SupportedAudioRecordingConfiguration").value)
        # HAP-NodeJS tlv.encode for {type: AAC_LC, audioChannels: 1, bitrateMode: VARIABLE, samplerate: KHZ_32},
        # the only recording audio homebridge-camera-ffmpeg and Scrypted offer.
        assert audio.hex(" ") == "01 0e 01 01 00 02 09 01 01 01 02 01 00 03 01 03"
        general = base64_to_bytes(recording.get_characteristic("SupportedCameraRecordingConfiguration").value)
        # prebuffer 4000 ms (int32), triggers motion (8 bytes), fragmented MP4 with a 4000 ms fragment.
        assert general.hex(" ") == "01 04 a0 0f 00 00 02 08 01 00 00 00 00 00 00 00 03 0b 01 01 00 02 06 01 04 a0 0f 00 00"
    finally:
        driver.loop.close()


def test_default_is_a_standalone_camera_with_its_own_identity(tmp_path, monkeypatch):
    from pyhap.const import CATEGORY_CAMERA

    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    # An existing bridge pairing must stay untouched (rollback keeps working).
    (tmp_path / "pairing.json").write_text('{"pin": "031-45-154", "setup_id": "ABCD"}')
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    driver, camera, switch = make_driver(runtime)
    try:
        assert switch is None and driver.accessory is camera
        assert camera.aid == 1 and camera.category == CATEGORY_CAMERA == 17
        types = [service.display_name for service in camera.services]
        for needed in (
            "CameraRTPStreamManagement",
            "CameraRecordingManagement",
            "CameraOperatingMode",
            "MotionSensor",
            "DataStreamTransportManagement",
            "Microphone",
        ):
            assert needed in types
        switches = [service for service in camera.services if service.display_name == "Switch"]
        assert [service.get_characteristic("Name").value for service in switches] == ["Guard", "Detection"]
        switches[0].get_characteristic("On").client_update_value(True)
        assert runtime.switch_on is True
        switches[1].get_characteristic("On").client_update_value(False)
        assert runtime.detection_on is False
        assert (tmp_path / "homekit-camera.state").is_file() and (tmp_path / "pairing-camera.json").is_file()
        assert (tmp_path / "pairing.json").read_text() == '{"pin": "031-45-154", "setup_id": "ABCD"}'
        assert not (tmp_path / "homekit.state").exists()
        assert setup_uri(driver.accessory).startswith("X-HM://")
    finally:
        driver.loop.close()


def test_recording_characteristic_reads_and_writes_are_logged(tmp_path, monkeypatch):
    import json

    from pyhap.const import HAP_REPR_AID, HAP_REPR_CHARS, HAP_REPR_IID, HAP_REPR_VALUE
    from pyhap.util import base64_to_bytes, to_hap_json

    from reachy_homekit_camera import homekit_access

    monkeypatch.setenv("REACHY_GUARD_DATA", str(tmp_path))
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
    driver, camera, _switch = make_driver(runtime)
    try:
        service = camera.get_service("CameraRecordingManagement")
        video = service.get_characteristic("SupportedVideoRecordingConfiguration")
        selected = service.get_characteristic("SelectedCameraRecordingConfiguration")
        active = service.get_characteristic("Active")
        video_iid = camera.iid_manager.get_iid(video)
        selected_iid = camera.iid_manager.get_iid(selected)
        active_iid = camera.iid_manager.get_iid(active)

        # The value put on the wire is the stored base64 string, not a second encoding of it.
        payload = json.loads(to_hap_json({"value": video.value}))
        assert payload["value"] == video.value
        raw = base64_to_bytes(payload["value"])
        assert raw[:1] == b"\x01" and not homekit_access.describe_value(video.value)["double_encoded"]

        token = homekit_access.set_client(("203.0.113.10", 51000), "11111111-2222-3333-4444-555555555555")
        try:
            driver.get_characteristics([f"1.{video_iid}"])
            driver.get_accessories()
            driver.set_characteristics(
                {HAP_REPR_CHARS: [{HAP_REPR_AID: 1, HAP_REPR_IID: active_iid, HAP_REPR_VALUE: 1}]},
                ("203.0.113.10", 51000),
            )
            # A write is logged even when the new value is only observed by the wrapper,
            # before HAP-python tries to decode a real configuration.
            camera.access_log.note(
                "write",
                "CameraRecordingManagement",
                "SelectedCameraRecordingConfiguration",
                "AQID",
                host="203.0.113.10",
                pairing="11111111-2222-3333-4444-555555555555",
            )
        finally:
            homekit_access._current_client.reset(token)

        status = camera.hksv_status()["access"]
        assert status["reads"]["CameraRecordingManagement.SupportedVideoRecordingConfiguration"] == 2
        assert status["writes"]["CameraRecordingManagement.Active"] == 1
        assert status["writes"]["CameraRecordingManagement.SelectedCameraRecordingConfiguration"] == 1
        events = camera.access_log.events
        video_reads = [item for item in events if item["characteristic"] == "SupportedVideoRecordingConfiguration"]
        assert {item["via"] for item in video_reads} == {"characteristics", "accessories"}
        assert all(item["host"] == "203.0.113.10" for item in events)
        assert all(item["pairing"] == "11111111-2222-3333-4444-555555555555" for item in events)
        assert any(item["action"] == "write" and item["characteristic"] == "SelectedCameraRecordingConfiguration" for item in events)
        # The accessories snapshot also includes the other recording TLVs.
        assert "CameraRecordingManagement.SupportedCameraRecordingConfiguration" in status["reads"]
        assert "CameraOperatingMode.HomeKitCameraActive" in status["reads"]
        assert "DataStreamTransportManagement.SupportedDataStreamTransportConfiguration" in status["reads"]
        runtime.camera = camera
        view = runtime.status()
        assert view["homekit"]["recording"]["access"]["reads"]
    finally:
        driver.loop.close()


def test_describe_value_detects_a_double_encoded_tlv():
    from pyhap.util import to_base64_str

    from reachy_homekit_camera.homekit_access import describe_value

    raw = bytes.fromhex("01 0e 01 01 00 02 09 01 01 01 02 01 00 03 01 03")
    once = to_base64_str(raw)
    twice = to_base64_str(once.encode())
    ok = describe_value(once)
    bad = describe_value(twice)
    assert ok["kind"] == "tlv8" and ok["decoded_ok"] and not ok["double_encoded"] and ok["bytes"] == len(raw)
    assert bad["double_encoded"] is True and bad["kind"] == "tlv8"
    assert describe_value(1)["kind"] == "number"
    assert describe_value(True)["prefix"] == "True"
