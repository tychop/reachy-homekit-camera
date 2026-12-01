import pytest

from reachy_homekit_camera.prebuffer import AccessUnit, Prebuffer


def unit(t, key=False):
    return AccessUnit(annexb=b"\x00", nals=(b"\x65" if key else b"\x41",), is_keyframe=key, t=t, duration_s=0.5)


def test_snapshot_starts_at_a_keyframe_and_drops_old_frames():
    buffer = Prebuffer(seconds=2.0)
    buffer.add(unit(0.0, key=True))
    buffer.add(unit(1.0))
    buffer.add(unit(2.0, key=True))
    buffer.add(unit(3.0))
    buffer.add(unit(3.5))
    shot = buffer.snapshot()
    assert shot[0].is_keyframe
    assert shot[0].t == 2.0
    assert all(item.t >= 2.0 for item in shot)
    assert buffer.duration() == pytest.approx((3.5 - 2.0) + 0.5)


def test_no_keyframe_means_no_preroll():
    buffer = Prebuffer(2.0)
    buffer.add(unit(0.0, key=False))
    assert buffer.snapshot() == []
