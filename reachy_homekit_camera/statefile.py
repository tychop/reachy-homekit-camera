"""Kleine JSON-toestand naast de HomeKit-persist."""

from __future__ import annotations

import json
from pathlib import Path


class SwitchState:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def load(self) -> bool:
        return bool(self._read().get("guard"))

    def load_detection(self) -> bool:
        raw = self._read()
        if "detection" not in raw:
            return True
        return bool(raw["detection"])

    def save(self, on: bool) -> None:
        self._write(guard=bool(on))

    def save_detection(self, on: bool) -> None:
        self._write(detection=bool(on))

    def _write(self, **updates) -> None:
        raw = self._read()
        raw.update(updates)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(raw), encoding="utf-8")
