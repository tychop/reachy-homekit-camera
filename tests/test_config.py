from pathlib import Path

from reachy_homekit_camera.config import from_dict, load_config
from reachy_homekit_camera.host import DOCUMENTED_FALLBACKS


def test_example_uses_mdns_and_documents_the_fallbacks():
    path = Path(__file__).resolve().parents[1] / "config.example.yaml"
    config = load_config(path)
    assert config.robot.host == "reachy-mini.local"
    assert config.robot.fallbacks == DOCUMENTED_FALLBACKS
    assert "reachy-mini.local" in config.robot.fallbacks
    assert "reachy-mini.home" in config.robot.fallbacks
    assert config.robot.prefer_localhost is True
    assert config.homekit.switch_name == "Guard"
    assert config.schedule.windows


def test_defaults_match_when_the_file_is_absent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    config = from_dict({})
    assert config.robot.host == "reachy-mini.local"
    assert config.robot.fallbacks == DOCUMENTED_FALLBACKS
