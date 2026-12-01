from pathlib import Path

import yaml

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
    assert config.schedule.windows == ()


def test_defaults_match_when_the_file_is_absent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    config = from_dict({})
    assert config.robot.host == "reachy-mini.local"
    assert config.robot.fallbacks == DOCUMENTED_FALLBACKS
    assert config.schedule.windows == ()


def test_unedited_all_day_schedule_migrates_to_empty(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "camera": {"sensitivity": 0.4},
                "schedule": {
                    "timezone": "Europe/Amsterdam",
                    "windows": [
                        {
                            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                            "start": "00:00",
                            "end": "24:00",
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.schedule.windows == ()
    assert config.camera.sensitivity == 0.4
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["schedule"]["windows"] == []
    assert saved["schedule"]["edited"] is False
    assert saved["camera"]["sensitivity"] == 0.4


def test_a_saved_schedule_is_not_migrated(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schedule": {
                    "timezone": "Europe/Amsterdam",
                    "edited": True,
                    "windows": [
                        {
                            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                            "start": "00:00",
                            "end": "24:00",
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    config = load_config(path)
    assert len(config.schedule.windows) == 1
    kept = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert kept["schedule"]["windows"]
