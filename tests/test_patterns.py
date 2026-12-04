"""Room patterns: steps, loop, sound, selection, reload, and saving a view."""

from datetime import datetime
from zoneinfo import ZoneInfo

from reachy_sentry.controller import SentryController, SentrySettings
from reachy_sentry.legacy import migrate_state_keys
from reachy_sentry.patterns import (
    PatternBook,
    PatternPlayer,
    append_step_text,
    builtin_patterns_text,
    describe_pattern,
    parse_patterns,
    step_from_view,
)
from reachy_sentry.scan import ScanConfig, scan_poses
from reachy_sentry.sentry import Schedule, Window, selected_pattern

AMSTERDAM = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 6, 3, 23, 30, tzinfo=AMSTERDAM)


def _book_text():
    return parse_patterns(builtin_patterns_text())


def test_each_builtin_pattern_is_an_explicit_step_list():
    patterns = _book_text()
    assert set(patterns) == {
        "sweep",
        "lawnmower",
        "up-down",
        "saved-viewpoints",
        "side-holds",
        "door-watch",
        "occasional-scan",
        "pet",
        "curious-pet",
        "static",
    }
    sweep = patterns["sweep"]
    poses = scan_poses(ScanConfig())
    assert len(sweep.steps) == len(poses)
    for step, pose in zip(sweep.steps, poses):
        assert step.yaw_deg == pose.yaw_deg
        assert step.pitch_deg == pose.pitch_deg
        assert step.body_yaw_deg == pose.body_yaw_deg
        assert step.move_s == pose.duration_s
        assert step.hold_s == pose.hold_s
        assert step.antennas_deg == (0.0, 0.0)
    assert sweep.on_sound is None

    lawn = patterns["lawnmower"].steps
    assert [step.pitch_deg for step in lawn[:7]] == [8.0] * 7
    assert [step.pitch_deg for step in lawn[7:]] == [-4.0] * (len(lawn) - 7)
    assert lawn[0].yaw_deg == -90 and lawn[6].yaw_deg == 90
    assert lawn[-1].yaw_deg == -90 and lawn[-1].pitch_deg == -4

    ups = patterns["up-down"].steps
    assert [step.pitch_deg for step in ups[:3]] == [0.0, 8.0, -4.0]
    assert ups[0].yaw_deg == ups[1].yaw_deg == ups[2].yaw_deg

    saved = patterns["saved-viewpoints"].steps
    assert len(saved) == 1 and saved[0].yaw_deg == 0 and saved[0].pitch_deg == 0

    sides = patterns["side-holds"].steps
    assert [step.yaw_deg for step in sides] == [step.yaw_deg for step in sweep.steps]
    assert sides[0].hold_s > sweep.steps[0].hold_s
    assert any(step.hold_s > 3 for step in sides if step.yaw_deg == 90)

    door = patterns["door-watch"].steps
    assert len(door) == 3
    assert door[0] == door[2]
    assert door[0].hold_s > door[1].hold_s
    assert door[0].yaw_deg != door[1].yaw_deg

    occasional = patterns["occasional-scan"].steps
    assert occasional[0].hold_s >= 45
    assert occasional[-1].hold_s >= 45
    assert [step.yaw_deg for step in occasional[1:-1]] == [step.yaw_deg for step in sweep.steps]

    pet = patterns["pet"]
    assert pet.on_sound is None
    assert pet.steps == patterns["curious-pet"].steps
    assert pet.glance == patterns["curious-pet"].glance
    told = describe_pattern("pet")
    assert "whole head" in told and "level" in told and "does not move" in told

    curious = patterns["curious-pet"]
    assert len(curious.steps) == 1
    rest = curious.steps[0]
    assert rest.pitch_deg == 0 and rest.z_mm == -20
    assert rest.antennas_deg == (-130.0, 130.0)
    assert all(step.yaw_deg in {None, 0.0} for step in curious.steps)
    assert curious.glance is not None
    assert curious.glance.after_s[0] < curious.glance.after_s[1]
    assert curious.glance.yaw_deg == (-40.0, 40.0)
    sound = curious.on_sound
    assert sound is not None and len(sound) == 3
    assert sound[0].pitch_deg == 0 and sound[0].z_mm == 0 and sound[0].antennas_deg == (-10.0, 10.0)
    assert sound[1].turn_to_sound and sound[1].pitch_deg == 0 and sound[1].z_mm == 0
    assert sound[2].pitch_deg == 0 and sound[2].z_mm == -20
    assert sound[2].antennas_deg == (-130.0, 130.0) and sound[2].yaw_deg == 0

    assert patterns["static"].on_sound is None
    assert len(patterns["static"].steps) == 1
    assert patterns["static"].steps[0].yaw_deg == 0
    assert "Ears down is [-130, 130]" in builtin_patterns_text()
    for name, pattern in patterns.items():
        if name in {"pet", "curious-pet"}:
            assert pattern.steps[0].z_mm == -20
            continue
        assert all(step.z_set and step.z_mm == 0 for step in pattern.steps)


def test_a_missing_field_keeps_the_current_value():
    pattern = parse_patterns(
        """
patterns:
  antennas-only:
    steps:
      - {antennas_deg: [20, -20], move_s: 0.8}
"""
    )["antennas-only"]
    step = pattern.steps[0]
    assert not step.yaw_set and not step.pitch_set and not step.body_set
    resolved = PatternPlayer(pattern).due(0.0)
    assert resolved.yaw_deg is None
    assert resolved.pitch_deg is None
    assert resolved.body_yaw_deg is None
    assert resolved.antennas_deg == (20.0, -20.0)
    assert resolved.z_mm is None


def test_loop_repeats_and_a_false_loop_holds_the_last_step():
    looping = parse_patterns(
        """
patterns:
  spin:
    steps:
      - {yaw_deg: 10, move_s: 1, hold_s: 1}
      - {yaw_deg: -10, move_s: 1, hold_s: 1}
"""
    )["spin"]
    assert looping.loop is True
    player = PatternPlayer(looping)
    assert player.due(0).yaw_deg == 10
    assert player.due(2).yaw_deg == -10
    assert player.due(4).yaw_deg == 10

    once = parse_patterns(
        """
patterns:
  park:
    loop: false
    steps:
      - {yaw_deg: 5, move_s: 1, hold_s: 1}
      - {yaw_deg: 15, move_s: 1, hold_s: 1}
"""
    )["park"]
    player = PatternPlayer(once)
    assert player.due(0).yaw_deg == 5
    assert player.due(2).yaw_deg == 15
    assert player.due(4) is None
    assert player.due(10) is None


def test_on_sound_turns_toward_the_measured_direction_and_a_missing_list_does_nothing():
    pet = _book_text()["curious-pet"]
    player = PatternPlayer(pet)
    assert player.begin_sound(0.0, 42.0) is True
    first = player.due(0.0)
    assert first.antennas_deg == (-10.0, 10.0)
    assert first.yaw_deg is None
    second = player.due(first.move_s + first.hold_s)
    assert second.yaw_deg == 42.0
    assert player.begin_sound(0.0, 10.0) is False

    static = _book_text()["static"]
    quiet = PatternPlayer(static)
    assert static.on_sound is None
    assert quiet.begin_sound(0.0, 42.0) is False
    assert quiet.due(0.0).yaw_deg == 0.0


def test_selection_rules_overlapping_windows_and_an_old_window():
    early = Window(frozenset(range(7)), 22 * 60, 8 * 60, pattern="door-watch")
    later = Window(frozenset(range(7)), 23 * 60, 6 * 60, pattern="lawnmower")
    old = Window(frozenset(range(7)), 22 * 60, 8 * 60)
    both = Schedule("Europe/Amsterdam", (early, later))
    assert selected_pattern(True, both, NOW, "sweep", "pet") == "sweep"
    assert selected_pattern(False, both, NOW, "sweep", "pet") == "lawnmower"
    closed = Schedule("Europe/Amsterdam", (Window(frozenset({0}), 9 * 60, 10 * 60),))
    midday = datetime(2026, 6, 3, 12, 0, tzinfo=AMSTERDAM)
    assert selected_pattern(False, closed, midday, "sweep", "pet") == "pet"
    assert selected_pattern(False, Schedule("Europe/Amsterdam", (old,)), NOW, "sweep", "pet") == "sweep"


def test_a_saved_guard_switch_is_copied_to_sentry():
    raw = {"guard": True, "detection": False}
    assert migrate_state_keys(raw) is True
    assert raw == {"sentry": True, "detection": False}


def test_reloading_patterns_does_not_need_a_restart_and_a_deleted_one_stays_deleted(tmp_path):
    path = tmp_path / "patterns.yaml"
    book = PatternBook(path)
    book.ensure()
    assert "static" in book.patterns
    text = path.read_text(encoding="utf-8")
    start = text.index("\n  static:\n")
    path.write_text(text[:start] + "\n", encoding="utf-8")
    assert book.reload_if_changed(force=True) is False or "static" not in book.patterns
    book.reload_if_changed(force=True)
    assert "static" not in book.patterns
    assert "sweep" in book.patterns
    book.ensure()
    assert "static" not in book.patterns

    changed = path.read_text(encoding="utf-8").replace("hold_s: 3", "hold_s: 9", 1)
    path.write_text(changed, encoding="utf-8")
    assert book.reload_if_changed() is True
    assert book.patterns["sweep"].steps[0].hold_s == 9


def test_a_broken_file_keeps_the_last_good_patterns(tmp_path):
    path = tmp_path / "patterns.yaml"
    book = PatternBook(path)
    book.ensure()
    names = set(book.patterns)
    path.write_text("patterns: [\n", encoding="utf-8")
    assert book.reload_if_changed(force=True) is False
    assert book.error
    assert set(book.patterns) == names


def test_save_this_view_keeps_comments(tmp_path):
    text = (
        "# keep this\n"
        "patterns:\n"
        "  saved-viewpoints:\n"
        "    # still here\n"
        "    loop: true\n"
        "    steps:\n"
        "      # first spot\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1.5, hold_s: 60}\n"
    )
    step = step_from_view(12.5, -3, 4, (1.0, -1.0))
    updated = append_step_text(text, "saved-viewpoints", step)
    assert "# keep this" in updated
    assert "# still here" in updated
    assert "# first spot" in updated
    assert updated.count("\n      - {") == 2
    parsed = parse_patterns(updated)["saved-viewpoints"]
    assert parsed.steps[-1].yaw_deg == 12.5
    assert parsed.steps[-1].pitch_deg == -3
    assert parsed.steps[-1].body_yaw_deg == 4


def test_a_pattern_without_on_sound_does_not_turn_toward_a_sound():
    static = _book_text()["static"]
    controller = SentryController(SentrySettings(schedule=Schedule("Europe/Amsterdam", ())))
    controller.use_pattern(static)
    head = controller._choose_head(
        0.0,
        visual=False,
        sound_offset=40.0,
        cx=None,
        cy=None,
        doa_rad=None,
        frame_w=640,
        frame_h=480,
        on_duty=False,
    )
    assert head is not None and head.kind == "pattern"
    assert head.yaw_deg == 0.0


def test_pitch_above_the_limit_is_clamped():
    pattern = parse_patterns(
        """
patterns:
  high:
    steps:
      - {pitch_deg: 40, move_s: 1}
"""
    )["high"]
    assert pattern.steps[0].pitch_deg == 15.0


def _sustain(controller, **tick):
    """Wait out the rest move, then hold a sound long enough for the gate."""

    controller.tick(NOW, 0.0, motion_score=0)
    decision = None
    for step in range(5):
        decision = controller.tick(NOW, 3.0 + step * 0.4, **tick)
    return decision


def test_curious_pet_sound_reaction_runs_with_detection_off():
    from reachy_sentry.patterns import builtin_patterns

    controller = SentryController(SentrySettings(schedule=Schedule("Europe/Amsterdam", ())))
    controller.prime(True)
    controller.set_switch(False)
    controller.detection_enabled = False
    controller.use_pattern(builtin_patterns()["curious-pet"])
    decision = _sustain(controller, speech=True, doa_rad=0.4, motion_score=0, person=None)
    assert decision is not None
    assert decision.head is not None and decision.head.kind == "pattern"
    assert decision.head.pitch_deg == 0
    assert decision.head.z_mm == 0
    assert decision.head.antennas_deg == (-10.0, 10.0)
    assert not decision.motion_latched
    assert not decision.tracking
    quiet = SentryController(SentrySettings(schedule=Schedule("Europe/Amsterdam", ())))
    quiet.prime(True)
    quiet.set_switch(False)
    quiet.detection_enabled = False
    quiet.use_pattern(builtin_patterns()["curious-pet"])
    barked = _sustain(quiet, speech=False, loud=True, doa_rad=0.4, motion_score=0)
    assert barked is not None and barked.head is not None and barked.head.kind == "pattern"
    assert barked.head.pitch_deg == 0
    assert not barked.motion_latched


def test_existing_curious_pet_side_looks_are_replaced_and_other_patterns_stay(tmp_path):
    path = tmp_path / "patterns.yaml"
    path.write_text(
        "# keep outside\n"
        "patterns:\n"
        "  sweep:\n"
        "    # my sweep note\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 10, pitch_deg: 0, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1, hold_s: 3}\n"
        "  curious-pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: -4, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1.5, hold_s: 45}\n"
        "      - {yaw_deg: -20, pitch_deg: 0, body_yaw_deg: -20, antennas_deg: [12, -8], move_s: 2.5, hold_s: 4}\n"
        "      - {yaw_deg: 20, pitch_deg: 0, body_yaw_deg: 20, antennas_deg: [-8, 12], move_s: 2.5, hold_s: 4}\n"
        "    on_sound:\n"
        "      - {antennas_deg: [20, -20], move_s: 0.8}\n"
        "      - {turn_to_sound: true, move_s: 1.2, hold_s: 5}\n"
        "      - {yaw_deg: 0, pitch_deg: -4, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1.5}\n",
        encoding="utf-8",
    )
    book = PatternBook(path)
    book.ensure()
    text = path.read_text(encoding="utf-8")
    assert "# keep outside" in text
    assert "# my sweep note" in text
    assert "yaw_deg: 10" in text
    curious = book.patterns["curious-pet"]
    assert len(curious.steps) == 1
    assert curious.steps[0].pitch_deg == 0
    assert curious.steps[0].z_mm == -20
    assert curious.glance is not None
    assert not any(step.yaw_deg not in {None, 0, 0.0} for step in curious.steps)
    assert "yaw_deg: -20" not in text
    assert "z_mm: -20" in text
    assert "glance_after_s:" in text


def test_pitched_curious_pet_is_replaced_with_a_level_drop(tmp_path):
    path = tmp_path / "patterns.yaml"
    path.write_text(
        "# outside\n"
        "patterns:\n"
        "  static:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1, hold_s: 60}\n"
        "  curious-pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 12, body_yaw_deg: 0, antennas_deg: [-35, 35], move_s: 1.5, hold_s: 45}\n"
        "    on_sound:\n"
        "      - {pitch_deg: 0, antennas_deg: [25, -25], move_s: 0.8}\n"
        "      - {turn_to_sound: true, pitch_deg: 0, antennas_deg: [25, -25], move_s: 1.2, hold_s: 5}\n"
        "      - {yaw_deg: 0, pitch_deg: 12, body_yaw_deg: 0, antennas_deg: [-35, 35], move_s: 1.5}\n",
        encoding="utf-8",
    )
    book = PatternBook(path)
    book.ensure()
    text = path.read_text(encoding="utf-8")
    assert "# outside" in text
    assert "hold_s: 60" in text
    curious = book.patterns["curious-pet"]
    assert curious.steps[0].pitch_deg == 0
    assert curious.steps[0].z_mm == -20
    assert "pitch_deg: 12" not in text


def test_curious_pet_glances_are_random_and_stay_low():
    import random

    from reachy_sentry.patterns import PatternPlayer, builtin_patterns

    pattern = builtin_patterns()["curious-pet"]
    first = PatternPlayer(pattern, rng=random.Random(1))
    second = PatternPlayer(pattern, rng=random.Random(2))
    rest = first.due(0.0)
    other_rest = second.due(0.0)
    assert rest is not None and rest.z_mm == -20 and rest.pitch_deg == 0
    assert other_rest is not None and other_rest.z_mm == -20
    assert first.due(first.next_mono + 0.1) is None
    assert first.idle_until is not None and second.idle_until is not None
    assert first.idle_until != second.idle_until
    gap = first.idle_until - first.next_mono
    assert pattern.glance is not None
    assert pattern.glance.after_s[0] <= gap <= pattern.glance.after_s[1]
    glance = first.due(first.idle_until)
    assert glance is not None
    assert glance.pitch_deg == 0 and glance.z_mm == -20
    assert pattern.glance.yaw_deg[0] <= glance.yaw_deg <= pattern.glance.yaw_deg[1]
    assert abs(glance.yaw_deg) <= 40
    assert abs(glance.antennas_deg[0] + 130) >= 30
    back = first.due(first.next_mono)
    assert back is not None and back.yaw_deg == 0 and back.z_mm == -20
    assert back.antennas_deg == (-130.0, 130.0)
    other_glance = second.due(second.idle_until)
    assert other_glance is not None and other_glance.yaw_deg != glance.yaw_deg


def test_old_pet_block_is_replaced_and_other_patterns_stay(tmp_path):
    path = tmp_path / "patterns.yaml"
    path.write_text(
        "# keep\n"
        "patterns:\n"
        "  static:\n"
        "    # still here\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1, hold_s: 60}\n"
        "  pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: -4, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1.5, hold_s: 30}\n"
        "    on_sound:\n"
        "      - {antennas_deg: [20, -20], move_s: 0.8}\n"
        "      - {turn_to_sound: true, move_s: 1.2, hold_s: 5}\n"
        "      - {yaw_deg: 0, pitch_deg: -4, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1.5}\n",
        encoding="utf-8",
    )
    book = PatternBook(path)
    book.ensure()
    text = path.read_text(encoding="utf-8")
    assert "# keep" in text
    assert "# still here" in text
    assert "hold_s: 60" in text
    pet = book.patterns["pet"]
    assert pet.on_sound is None
    assert pet.steps[0].z_mm == -20 and pet.steps[0].pitch_deg == 0
    assert pet.steps[0].antennas_deg == (-130.0, 130.0)
    assert pet.glance is not None and pet.glance.after_s == (8.0, 32.0)
    assert "pitch_deg: -4" not in text
    assert "turn_to_sound" not in text
    quiet = PatternPlayer(pet)
    assert quiet.begin_sound(0.0, 10.0) is False


def test_saved_short_ear_pet_blocks_update_and_a_hand_edit_stays(tmp_path):
    path = tmp_path / "patterns.yaml"
    path.write_text(
        "# outside\n"
        "patterns:\n"
        "  sweep:\n"
        "    # mine\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 4, pitch_deg: 1, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1, hold_s: 3}\n"
        "  pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-35, 35], move_s: 1.5, hold_s: 2}\n"
        "    glance_after_s: [8, 32]\n"
        "    glance_yaw_deg: [-15, 15]\n"
        "    glance_antenna_deg: [4, 12]\n"
        "    glance_move_s: 1.2\n"
        "    glance_hold_s: 2.5\n"
        "  curious-pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-35, 35], move_s: 1.5, hold_s: 2}\n"
        "    on_sound:\n"
        "      - {pitch_deg: 0, z_mm: 0, antennas_deg: [25, -25], move_s: 0.8}\n"
        "      - {turn_to_sound: true, pitch_deg: 0, z_mm: 0, antennas_deg: [25, -25], move_s: 1.2, hold_s: 5}\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-35, 35], move_s: 1.5}\n"
        "    glance_after_s: [8, 32]\n"
        "    glance_yaw_deg: [-15, 15]\n"
        "    glance_antenna_deg: [4, 12]\n"
        "    glance_move_s: 1.2\n"
        "    glance_hold_s: 2.5\n"
        "  static:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 7, pitch_deg: 0, body_yaw_deg: 0, antennas_deg: [1, 1], move_s: 1, hold_s: 9}\n",
        encoding="utf-8",
    )
    book = PatternBook(path)
    book.ensure()
    text = path.read_text(encoding="utf-8")
    assert "# outside" in text and "# mine" in text
    assert "yaw_deg: 4" in text and "yaw_deg: 7" in text
    assert book.patterns["pet"].steps[0].antennas_deg == (-130.0, 130.0)
    assert book.patterns["pet"].on_sound is None
    assert book.patterns["curious-pet"].steps[0].antennas_deg == (-130.0, 130.0)
    assert book.patterns["curious-pet"].on_sound[0].antennas_deg == (-10.0, 10.0)
    assert "antennas_deg: [-35, 35]" not in text

    edited = tmp_path / "edited.yaml"
    edited.write_text(
        "patterns:\n"
        "  pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-35, 35], move_s: 1.5, hold_s: 2}\n"
        "    glance_after_s: [8, 32]\n"
        "    glance_yaw_deg: [-12, 12]\n"
        "    glance_antenna_deg: [4, 12]\n"
        "    glance_move_s: 1.2\n"
        "    glance_hold_s: 2.5\n",
        encoding="utf-8",
    )
    kept = PatternBook(edited)
    kept.ensure()
    assert kept.patterns["pet"].steps[0].antennas_deg == (-35.0, 35.0)
    assert kept.patterns["pet"].glance.yaw_deg == (-12.0, 12.0)


def test_saved_patterns_without_height_command_normal_height(tmp_path):
    path = tmp_path / "patterns.yaml"
    path.write_text(
        "# keep this note\n"
        "patterns:\n"
        "  sweep:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: -90, pitch_deg: 0, body_yaw_deg: -90, antennas_deg: [0, 0], move_s: 1, hold_s: 3}\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -8, antennas_deg: [0, 0], move_s: 1, hold_s: 3}\n"
        "  lawnmower:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: -90, pitch_deg: 8, body_yaw_deg: -90, antennas_deg: [0, 0], move_s: 1, hold_s: 3}\n"
        "  static:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, antennas_deg: [0, 0], move_s: 1, hold_s: 60}\n"
        "  pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-130, 130], move_s: 1.5, hold_s: 2}\n"
        "    glance_after_s: [8, 32]\n"
        "    glance_yaw_deg: [-40, 40]\n"
        "    glance_antenna_deg: [30, 55]\n"
        "    glance_move_s: 1.5\n"
        "    glance_hold_s: 5\n"
        "  curious-pet:\n"
        "    loop: true\n"
        "    steps:\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-130, 130], move_s: 1.5, hold_s: 2}\n"
        "    on_sound:\n"
        "      - {pitch_deg: 0, z_mm: 0, antennas_deg: [-10, 10], move_s: 0.8}\n"
        "      - {turn_to_sound: true, pitch_deg: 0, z_mm: 0, move_s: 1.2, hold_s: 5}\n"
        "      - {yaw_deg: 0, pitch_deg: 0, body_yaw_deg: 0, z_mm: -20, antennas_deg: [-130, 130], move_s: 1.5}\n"
        "    glance_after_s: [8, 32]\n"
        "    glance_yaw_deg: [-40, 40]\n"
        "    glance_antenna_deg: [30, 55]\n"
        "    glance_move_s: 1.5\n"
        "    glance_hold_s: 5\n",
        encoding="utf-8",
    )
    book = PatternBook(path)
    book.ensure()
    text = path.read_text(encoding="utf-8")
    assert "# keep this note" in text
    assert book.patterns["sweep"].steps[0].z_mm == 0
    assert book.patterns["sweep"].steps[1].z_mm == -8
    assert book.patterns["lawnmower"].steps[0].z_mm == 0
    assert book.patterns["static"].steps[0].z_mm == 0
    assert book.patterns["pet"].steps[0].z_mm == -20
    assert book.patterns["curious-pet"].steps[0].z_mm == -20
    assert book.patterns["curious-pet"].on_sound[0].z_mm == 0
    assert book.patterns["curious-pet"].on_sound[2].z_mm == -20
    assert "z_mm: -8" in text
    assert text.count("z_mm: 0") >= 2
