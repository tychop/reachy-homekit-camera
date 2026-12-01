"""A light motion image: mean absolute difference on a downsampled gray frame."""

from __future__ import annotations

import numpy as np


def prepare(frame: np.ndarray, step: int = 4) -> np.ndarray:
    if frame.ndim != 3 or frame.shape[2] < 3:
        raise ValueError("Expected an HxWx3 image.")
    small = frame[::step, ::step]
    gray = small[:, :, 0].astype(np.int16) + small[:, :, 1].astype(np.int16) + small[:, :, 2].astype(np.int16)
    return gray


def compare(previous: np.ndarray | None, current: np.ndarray) -> tuple[float, float | None, float | None]:
    """Score 0–255, plus zwaartepunt cx/cy in −1..1 (+cx rechts, +cy omlaag)."""

    if previous is None or previous.shape != current.shape:
        return 0.0, None, None
    diff = np.abs(current - previous)
    score = float(diff.mean())
    mask = diff > 25
    count = int(mask.sum())
    if count < 8:
        return score, None, None
    ys, xs = np.nonzero(mask)
    height, width = current.shape
    cx = (float(xs.mean()) / max(1, width - 1)) * 2.0 - 1.0
    cy = (float(ys.mean()) / max(1, height - 1)) * 2.0 - 1.0
    return score, cx, cy
