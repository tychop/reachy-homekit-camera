from pathlib import Path

import yaml

from reachy_homekit_camera.config import from_dict, load_config
from reachy_homekit_camera.host import DOCUMENTED_FALLBACKS


def test_example_uses_mdns_and_documents_the_fallbacks():
    path = Path(__file__).resolve().parents[1] / "config.example.yaml"
    config = load_config(path)
    assert config.robot.host == "reachy-mini.local"
    assert config.robot.fallbacks == DOCUMENTED_FALLBACKS
    assert config.robot.fallbacks == ("reachy-mini.home",)
    assert config.robot.prefer_localhost is True
    assert config.homekit.switch_name == "Guard"
    assert config.homekit.bridge_name == "Reachy Guard"
    assert config.homekit.detection_name == "Detection"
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


def test_previous_data_dir_moves_once_and_switch_keys_keep_their_values(tmp_path, monkeypatch):
    from reachy_homekit_camera.legacy import migrate_state_keys, move_tree_if_absent, previous_slug
    from reachy_homekit_camera.statefile import SwitchState

    monkeypatch.setenv("HOME", str(tmp_path))
    old = tmp_path / ".local" / "share" / previous_slug()
    old.mkdir(parents=True)
    (old / "pairing.json").write_text('{"pin":"111-11-222","setup_id":"ABCD"}', encoding="utf-8")
    (old / "homekit.state").write_text("state", encoding="utf-8")
    raw = {"be" + "waken": True, "de" + "tectie": False}
    assert migrate_state_keys(raw) is True
    assert raw == {"guard": True, "detection": False}
    new = tmp_path / ".local" / "share" / "reachy-guard"
    assert move_tree_if_absent(new, old) is True
    assert (new / "pairing.json").is_file()
    assert (new / "homekit.state").read_text(encoding="utf-8") == "state"
    assert not old.exists()
    assert move_tree_if_absent(new, old) is False
    state = SwitchState(new / "switch.json")
    state._dump({"be" + "waken": True, "de" + "tectie": False})
    assert state.load_guard() is True
    assert state.load_detection() is False
    import json

    saved = json.loads(state.path.read_text(encoding="utf-8"))
    assert saved == {"guard": True, "detection": False}



def test_example_presence_is_empty_and_uses_placeholders_only():
    path = Path(__file__).resolve().parents[1] / "config.example.yaml"
    text = path.read_text(encoding="utf-8")
    assert "192.168" not in text
    config = load_config(path)
    assert config.presence.auto_guard is False
    assert config.presence.grace_s == 300
    assert config.presence.devices == []
    assert "phone.home.example" in text


def test_presence_defaults_when_omitted(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    config = from_dict({})
    assert config.presence.auto_guard is False
    assert config.presence.grace_s == 300
    assert config.presence.devices == []
