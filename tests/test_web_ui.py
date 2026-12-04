"""The control page should stay English, local, and refresh only the camera image."""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "reachy_sentry" / "static"


def _read(*names: str) -> str:
    return "\n".join((STATIC / name).read_text(encoding="utf-8") for name in names)


def test_pattern_pickers_show_what_the_pattern_does():
    html = _read("index.html")
    js = _read("app.js")
    assert 'id="pattern-on-help"' in html
    assert 'id="pattern-off-help"' in html
    assert 'id="pattern-running"' in html
    assert "pattern_descriptions" in js
    assert "Running " in js


def test_add_window_defaults_to_overnight_every_day():
    js = _read("app.js")
    assert 'days: [...days], start: "23:00", end: "07:00"' in js
    assert 'const days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]' in js
    assert 'start: "18:00"' not in js


def test_run_after_reboot_toggle_defaults_off():
    html = _read("index.html")
    js = _read("app.js")
    assert 'id="run-after-reboot"' in html
    assert 'aria-label="Run after reboot"' in html
    button = html.split('id="run-after-reboot"', 1)[1][:240]
    assert 'aria-checked="false"' in button
    assert "When on, Reachy Sentry starts again after a power cycle" in html
    assert "/api/run-after-reboot" in js
    assert "rebootPending" in js


def test_control_page_has_no_home_addresses_or_reload():
    text = _read("index.html", "app.css", "app.js", "schedule.js")
    assert "192.168" not in text
    assert "Tycho" not in text
    assert "location.reload" not in text
    assert "innerHTML" not in text


def test_sensitivity_slider_explains_less_and_more():
    html = _read("index.html")
    assert "How much the picture must change to count as motion" in html
    assert "Less" in html and "More" in html
    assert 'id="sensitivity-label"' in html
    assert "false-alarm" in html or "false alarm" in html or "false-alarm" in html.lower() or "shadows" in html


def test_snapshot_is_preloaded_before_the_visible_image_changes():
    js = _read("app.js")
    assert "createObjectURL" in js
    assert "new Image()" in js
    assert 'view.src = "/api/snapshot.jpg?ts="' not in js
    assert "refreshFrame" in js
    assert "pollStatus" in js


def test_sensitivity_slider_has_visible_track_styles():
    css = _read("app.css")
    js = _read("app.js")
    assert "::-webkit-slider-runnable-track" in css
    assert "::-moz-range-track" in css
    assert "::-moz-range-progress" in css
    assert "--fill" in css
    assert "setSensitivityFill" in js
    html = _read("index.html")
    assert "stack-lower" in html



def test_page_has_no_meta_refresh_and_keeps_a_dirty_schedule_draft():
    html = _read("index.html")
    js = _read("app.js", "schedule.js")
    assert "http-equiv" not in html.lower() or "refresh" not in html.lower()
    assert "location.reload" not in js
    assert "scheduleDirty" in js
    assert "shouldApplyServerSchedule" in js
    assert "scheduleFocused" not in js
    assert "How does Reachy know?" in html
    assert "POST /api/presence" in html
    assert "Private Wi-Fi" in html
    assert "person-name" in html
    # The name field is only cleared after a successful enroll, never by the poll.
    # The poll never writes the name field; it is only read and cleared on enroll.
    assert 'maybeApplyServerSchedule' in js
    assert '$("person-name").value = ""' in js
    assert 'person-name").value =' not in js.replace('$("person-name").value = ""', '')
    assert "presenceDirty" in js
