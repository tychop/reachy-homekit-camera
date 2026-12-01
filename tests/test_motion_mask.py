from reachy_homekit_camera.motion_mask import MotionMask


def test_motion_during_movement_is_suppressed_and_allowed_after_the_tail():
    mask = MotionMask(tail_s=0.5)
    mask.begin_movement(now=10.0, duration_s=1.0)
    assert mask.active(10.0)
    assert not mask.allow(10.4, detected=True)
    assert mask.active(11.49)
    assert not mask.active(11.5)
    assert mask.allow(11.5, detected=True)
    assert not mask.allow(11.5, detected=False)


def test_a_later_movement_extends_the_mask():
    mask = MotionMask(tail_s=0.2)
    mask.begin_movement(0.0, 1.0)
    assert mask.blocked_until == 1.2
    mask.begin_movement(0.5, 2.0)
    assert mask.blocked_until == 2.7
    mask.begin_movement(0.1, 0.2)
    assert mask.blocked_until == 2.7
