"""Kleine JSON-toestand naast de HomeKit-persist."""

from __future__ import annotations

import json
from pathlib import Path


class SwitchState:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> bool:
        if not self.path.is_file():
            return False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return bool(raw.get("guard"))

    def save(self, on: bool) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"guard": bool(on)}), encoding="utf-8")
