"""A light motion image: mean absolute difference on a downsampled gray frame."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def prepare(frame: np.ndarray, step: int = 4) -> np.ndarray:
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise ValueError("Expected an HxWx3 image.")
    small = frame[::step, ::step]
    gray = small[:, :, 0].astype(np.int16) + small[:, :, 1].astype(np.int16) + small[:, :, 2].astype(np.int16)
    return gray


@dataclass(frozen=True)
class MotionView:
    score: float
    cx: float | None
    cy: float | None
    bbox: list[int] | None
    region: str | None


def region_name(cx: float, cy: float) -> str:
    horizontal = "links" if cx < -0.33 else "rechts" if cx > 0.33 else "midden"
    vertical = "boven" if cy < -0.33 else "onder" if cy > 0.33 else "midden"
    return f"{horizontal}-{vertical}"


def compare(previous: np.ndarray | None, current: np.ndarray) -> tuple[float, float | None, float | None]:
    """Score 0–255, plus zwaartepunt cx/cy in −1..1 (+cx rechts, +cy omlaag)."""

    view = measure(previous, current)
    return view.score, view.cx, view.cy


def measure(
    previous: np.ndarray | None,
    current: np.ndarray,
    step: int = 4,
    frame_height: int | None = None,
    frame_width: int | None = None,
) -> MotionView:
    """The same score and centroid as `compare`, plus a bbox in the full frame."""

    if previous is None or previous.shape != current.shape:
        return MotionView(0.0, None, None, None, None)
    diff = np.abs(current - previous)
    score = float(diff.mean())
    mask = diff > 25
    count = int(mask.sum())
    if count < 8:
        return MotionView(score, None, None, None, None)
    ys, xs = np.nonzero(mask)
    height, width = current.shape
    cx = (float(xs.mean()) / max(1, width - 1)) * 2.0 - 1.0
    cy = (float(ys.mean()) / max(1, height - 1)) * 2.0 - 1.0
    full_h = frame_height or height * step
    full_w = frame_width or width * step
    x0 = int(xs.min()) * step
    y0 = int(ys.min()) * step
    x1 = min(full_w, (int(xs.max()) + 1) * step)
    y1 = min(full_h, (int(ys.max()) + 1) * step)
    bbox = [x0, y0, max(1, x1 - x0), max(1, y1 - y0)]
    return MotionView(score, cx, cy, bbox, region_name(cx, cy))
