"""Fit a picture for the software encoder, and JPEG for snapshots."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def scale_bgr(frame: np.ndarray, out_w: int, out_h: int) -> np.ndarray:
    """Center-crop to the target aspect and shrink with nearest neighbour.

    Cheap on a Pi: no extra library, one software path, no second
    hardware-encoder.
    """

    if frame.ndim != 3:
        raise ValueError("Expected HxWx3.")
    height, width = frame.shape[:2]
    target = out_w / out_h
    aspect = width / height if height else target
    if aspect > target:
        crop_w = max(1, int(round(height * target)))
        x0 = max(0, (width - crop_w) // 2)
        cropped = frame[:, x0 : x0 + crop_w]
    else:
        crop_h = max(1, int(round(width / target)))
        y0 = max(0, (height - crop_h) // 2)
        cropped = frame[y0 : y0 + crop_h, :]
    ys = np.linspace(0, cropped.shape[0] - 1, out_h).astype(np.int32)
    xs = np.linspace(0, cropped.shape[1] - 1, out_w).astype(np.int32)
    return np.ascontiguousarray(cropped[ys][:, xs])


def bgr_to_jpeg(frame: np.ndarray, quality: int = 70) -> bytes:
    rgb = frame[:, :, ::-1]
    image = Image.fromarray(rgb, mode="RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def sleep_jpeg(width: int = 640, height: int = 480) -> bytes:
    """A valid JPEG even when the camera has no frame yet. Not a broken image icon."""

    image = Image.new("RGB", (width, height), (28, 36, 32))
    draw = ImageDraw.Draw(image)
    draw.rectangle((18, 18, width - 18, height - 18), outline=(196, 146, 70), width=6)
    try:
        font = ImageFont.load_default(size=64)
        small = ImageFont.load_default(size=22)
    except TypeError:
        font = ImageFont.load_default()
        small = font
    draw.text((width // 2, height // 2 - 20), "SLAAPT", fill=(236, 224, 200), font=font, anchor="mm")
    draw.text((width // 2, height // 2 + 48), "Reachy slaapt", fill=(180, 170, 150), font=small, anchor="mm")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=80)
    return buffer.getvalue()


def load_image_bgr(path: str) -> np.ndarray:
    image = Image.open(path).convert("RGB")
    rgb = np.asarray(image)
    return np.ascontiguousarray(rgb[:, :, ::-1])
