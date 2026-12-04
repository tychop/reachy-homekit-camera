"""Presence state machine: grace period, flapping, and manual override."""

from reachy_sentry.presence import PresenceEngine, plan_auto_sentry


class Clock:
    def __init__(self, start: float = 0.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> float:
        self.value += seconds
        return self.value


def test_home_is_immediate_and_away_waits_for_the_grace_period():
    clock = Clock()
    engine = PresenceEngine(grace_s=300, now=clock)
    assert engine.state == "unknown"
    assert engine.evaluate(False, has_devices=True, now=clock()) is None
    assert engine.state == "unknown"
    clock.advance(299)
    assert engine.evaluate(False, has_devices=True, now=clock()) is None
    assert engine.state == "unknown"
    clock.advance(1)
    assert engine.evaluate(False, has_devices=True, now=clock()) == "away"
    assert engine.state == "away"
    assert engine.evaluate(True, device="Phone", has_devices=True, now=clock()) == "home"
    assert engine.state == "home"
    assert engine.last_device == "Phone"


def test_flapping_replies_do_not_flip_to_away_inside_the_grace_period():
    clock = Clock()
    engine = PresenceEngine(grace_s=300, now=clock)
    assert engine.evaluate(True, device="Phone", has_devices=True, now=clock()) == "home"
    clock.advance(10)
    assert engine.evaluate(False, has_devices=True, now=clock()) is None
    assert engine.state == "home"
    clock.advance(10)
    assert engine.evaluate(True, device="Phone", has_devices=True, now=clock()) is None
    assert engine.state == "home"
    clock.advance(299)
    assert engine.evaluate(False, has_devices=True, now=clock()) is None
    assert engine.state == "home"
    clock.advance(2)
    assert engine.evaluate(False, has_devices=True, now=clock()) == "away"
    assert engine.state == "away"


def test_no_devices_stays_unknown_and_does_not_auto_sentry():
    clock = Clock()
    engine = PresenceEngine(grace_s=30, now=clock)
    clock.advance(120)
    assert engine.evaluate(False, has_devices=False, now=clock()) is None
    assert engine.state == "unknown"
    assert plan_auto_sentry(engine, None, False, False) == {}


def test_manual_override_is_immediate_and_the_next_lan_answer_wins():
    clock = Clock()
    engine = PresenceEngine(grace_s=300, now=clock)
    assert engine.set_manual(False, now=clock()) == "away"
    assert engine.state == "away"
    assert engine.source == "manual"
    clock.advance(5)
    assert engine.evaluate(True, device="Phone", has_devices=True, now=clock()) == "home"
    assert engine.source == "lan"
    assert engine.set_manual(True, now=clock()) is None
    assert engine.state == "home"
    assert engine.source == "manual"


def test_auto_sentry_only_turns_off_what_it_turned_on():
    clock = Clock()
    engine = PresenceEngine(grace_s=30, now=clock)
    clock.advance(30)
    away = engine.evaluate(False, has_devices=True, now=clock())
    # Guard was already on; Detection was off.
    changes = plan_auto_sentry(engine, away, switch_on=True, detection_on=False)
    assert changes == {"detection": True}
    assert engine.auto_owned == {"detection"}
    clock.advance(1)
    home = engine.evaluate(True, device="Phone", has_devices=True, now=clock())
    changes = plan_auto_sentry(engine, home, switch_on=True, detection_on=True)
    assert changes == {"detection": False}
    assert engine.auto_owned == set()


def test_manual_switch_clears_auto_ownership():
    clock = Clock()
    engine = PresenceEngine(grace_s=30, now=clock)
    clock.advance(30)
    away = engine.evaluate(False, has_devices=True, now=clock())
    changes = plan_auto_sentry(engine, away, switch_on=False, detection_on=False)
    assert changes == {"sentry": True, "detection": True}
    engine.note_manual_switch("sentry")
    assert engine.auto_owned == {"detection"}
    home = engine.evaluate(True, device="Phone", has_devices=True, now=clock())
    changes = plan_auto_sentry(engine, home, switch_on=True, detection_on=True)
    assert changes == {"detection": False}
    assert "sentry" not in changes
