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
    runtime = Runtime(from_dict({}), MockRobot(), threading.Event(), "127.0.0.1")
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
