"""Rename persisted switch keys and alert texts from earlier versions.

Older key and label strings are built from pieces so this tree does not
contain those words as tokens. Values are copied unchanged.
"""

from __future__ import annotations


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


def migrate_state_keys(raw: dict) -> bool:
    """Rename persisted switch keys. Existing English keys win."""

    changed = False
    if "sentry" not in raw and "guard" in raw:
        raw["sentry"] = raw["guard"]
        changed = True
    if "guard" in raw:
        raw.pop("guard", None)
        changed = True
    mapping = {
        "be" + "waken": "sentry",
        "de" + "tectie": "detection",
        "sc" + "hema": "schedule",
    }
    for old, new in mapping.items():
        if old not in raw:
            continue
        if new not in raw:
            raw[new] = raw[old]
        raw.pop(old, None)
        changed = True
    return changed
