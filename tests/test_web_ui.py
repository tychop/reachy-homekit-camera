"""The control page should stay English, local, and refresh only the camera image."""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "reachy_homekit_camera" / "static"


def _read(*names: str) -> str:
    return "\n".join((STATIC / name).read_text(encoding="utf-8") for name in names)


def test_control_page_has_no_home_addresses_or_reload():
    text = _read("index.html", "app.css", "app.js")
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
