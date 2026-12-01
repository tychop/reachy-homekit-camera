import math

import pytest

from reachy_homekit_camera.doa import doa_to_yaw, norm_to_pixel, offset_to_yaw_pitch


def test_front_is_zero_yaw():
    target = doa_to_yaw(math.pi / 2)
    assert target.desired_yaw_deg == pytest.approx(0.0)
    assert target.head_yaw_deg == pytest.approx(0.0)
    assert target.body_yaw_deg == pytest.approx(0.0)


def test_left_and_right_split_across_head_and_body():
    left = doa_to_yaw(0.0, head_limit_deg=40, body_limit_deg=160)
    assert left.desired_yaw_deg == pytest.approx(90.0)
    assert left.head_yaw_deg == pytest.approx(40.0)
    assert left.body_yaw_deg == pytest.approx(50.0)

    right = doa_to_yaw(math.pi, head_limit_deg=40, body_limit_deg=160)
    assert right.desired_yaw_deg == pytest.approx(-90.0)
    assert right.head_yaw_deg == pytest.approx(-40.0)
    assert right.body_yaw_deg == pytest.approx(-50.0)


def test_small_offset_stays_on_the_head():
    ten_degrees = math.radians(10)
    target = doa_to_yaw(math.pi / 2 - ten_degrees, head_limit_deg=40, body_limit_deg=160)
    assert target.desired_yaw_deg == pytest.approx(10.0)
    assert target.head_yaw_deg == pytest.approx(10.0)
    assert target.body_yaw_deg == pytest.approx(0.0)


def test_body_limit_clamps_the_remainder():
    target = doa_to_yaw(0.0, head_limit_deg=10, body_limit_deg=20)
    assert target.head_yaw_deg == pytest.approx(10.0)
    assert target.body_yaw_deg == pytest.approx(20.0)


def test_image_right_is_negative_yaw_and_pixel_is_in_range():
    yaw, pitch = offset_to_yaw_pitch(1.0, 1.0, yaw_gain_deg=30, pitch_gain_deg=10)
    assert yaw == pytest.approx(-30.0)
    assert pitch == pytest.approx(-10.0)
    u, v = norm_to_pixel(1.0, 1.0, 640, 480)
    assert u == 639 and v == 479
    u, v = norm_to_pixel(-1.0, -1.0, 640, 480)
    assert 1 <= u < 640 and 1 <= v < 480


def test_rejects_non_finite_angle():
    with pytest.raises(ValueError):
        doa_to_yaw(float("nan"))
