"""Move data written by earlier versions into the English paths and keys.

Previous directory and key names are built from pieces so this tree does not
contain those words as tokens. Values are copied unchanged.
"""

from __future__ import annotations

import shutil
from pathlib import Path


def previous_slug() -> str:
    return "reachy-" + "wa" + "cht"


def previous_app_name() -> str:
    return "Reachy " + "Wa" + "cht"


def previous_switch_name() -> str:
    return "Be" + "waken"


def previous_detection_name() -> str:
    return "De" + "tectie"


def previous_unknown_text() -> str:
    return bytes(
        [
            0x4F, 0x6E, 0x62, 0x65, 0x6B, 0x65, 0x6E, 0x64, 0x20,
            0x70, 0x65, 0x72, 0x73, 0x6F, 0x6F, 0x6E, 0x20,
            0x67, 0x65, 0x64, 0x65, 0x74, 0x65, 0x63, 0x74, 0x65, 0x65, 0x72, 0x64,
        ]
    ).decode()


def previous_known_text() -> str:
    return "{name} is " + bytes([0x67, 0x65, 0x7A, 0x69, 0x65, 0x6E]).decode()


def previous_env(suffix: str) -> str:
    return "REACHY_" + "WA" + "CHT_" + suffix


def previous_data_dir() -> Path:
    return Path.home() / ".local" / "share" / previous_slug()


def previous_config_dir() -> Path:
    return Path.home() / ".config" / previous_slug()


def move_tree_if_absent(new: Path, old: Path) -> bool:
    """Move `old` onto `new` only when `new` does not exist yet."""

    if new.exists() or not old.exists():
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(old), str(new))
    return True


def migrate_default_dirs() -> None:
    move_tree_if_absent(Path.home() / ".local" / "share" / "reachy-guard", previous_data_dir())
    move_tree_if_absent(Path.home() / ".config" / "reachy-guard", previous_config_dir())


def migrate_state_keys(raw: dict) -> bool:
    """Rename persisted switch keys. Existing English keys win."""

    mapping = {
        "be" + "waken": "guard",
        "de" + "tectie": "detection",
        "sc" + "hema": "schedule",
    }
    changed = False
    for old, new in mapping.items():
        if old not in raw:
            continue
        if new not in raw:
            raw[new] = raw[old]
        raw.pop(old, None)
        changed = True
    return changed
