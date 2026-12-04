"""Motion log. Does not change control; it only writes what already happens.

File: ``~/.local/share/reachy-sentry/motion.jsonl``. One JSON object per line.
Above about 5 MB the file is trimmed to the newest half.

``kind`` is one of:

- ``command`` — a move sent to the robot
- ``pose`` — measured pose, about 5 Hz
- ``detector`` — one decision of the detection loop
- ``patrol`` — a patrol transition (``waypoint`` or ``defer``)
- ``sound`` — a sound that actually played
- ``ik`` — an IK error or collision from an exception
- ``exception`` — another error during a move or a pose sample
"""

from __future__ import annotations

import json
import logging
import math
import threading
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("reachy_sentry.motion")

MAX_BYTES = 5_000_000


def rpy_deg_from_matrix(matrix) -> tuple[float, float, float]:
    """Roll, pitch, yaw in degrees, the inverse of ``Rotation.from_euler('xyz')``.

    Scipy applies intrinsic Euler ``xyz`` as ``R = Rx(roll) @ Ry(pitch) @ Rz(yaw)``.
    ``create_head_pose`` uses that convention.
    """

    r00 = float(matrix[0][0])
    r01 = float(matrix[0][1])
    r02 = float(matrix[0][2])
    r12 = float(matrix[1][2])
    r22 = float(matrix[2][2])
    pitch = math.asin(max(-1.0, min(1.0, r02)))
    if abs(math.cos(pitch)) > 1e-6:
        roll = math.atan2(-r12, r22)
        yaw = math.atan2(-r01, r00)
    else:
        roll = math.atan2(-float(matrix[1][2]), float(matrix[1][1]))
        yaw = 0.0
    return tuple(math.degrees(angle) for angle in (roll, pitch, yaw))  # type: ignore[return-value]


def is_ik_error(text: str) -> bool:
    lowered = text.lower()
    return "ik " in lowered or "ik:" in lowered or "collision" in lowered or "not achievable" in lowered


class MotionLog:
    def __init__(self, path: Path, max_bytes: int = MAX_BYTES) -> None:
        self.path = path
        self.max_bytes = max(4096, int(max_bytes))
        self._lock = threading.Lock()

    def note(self, record: dict, summary: str | None = None) -> None:
        self.write(record)
        if summary:
            log.info("%s", summary)

    def write(self, record: dict) -> None:
        payload = dict(record)
        payload.setdefault("ts", datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
        line = json.dumps(payload, ensure_ascii=False, default=_json_default) + "\n"
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
                if self.path.stat().st_size > self.max_bytes:
                    self._trim_locked()
            except OSError:
                log.warning("Writing the motion log failed", exc_info=True)

    def _trim_locked(self) -> None:
        data = self.path.read_bytes()
        keep = data[-(self.max_bytes // 2) :]
        newline = keep.find(b"\n")
        if newline >= 0:
            keep = keep[newline + 1 :]
        temporary = self.path.with_suffix(".jsonl.tmp")
        temporary.write_bytes(keep)
        temporary.replace(self.path)

    def tail(self, n: int = 500) -> list[dict]:
        count = max(1, min(int(n), 5000))
        with self._lock:
            if not self.path.is_file():
                return []
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []
        chosen = lines[-count:]
        records = []
        for line in chosen:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                records.append(item)
        return records


def _json_default(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    raise TypeError(type(value).__name__)
