"""Person detection on the robot with YOLOX-nano (Apache-2.0) through onnxruntime.

The model (about 3.6 MB) is downloaded once into the data directory and its
SHA-256 is checked; after that nothing leaves the robot. Without onnxruntime
or the model, detection is simply off and the guard falls back to motion.

The published model has a fixed 416×416 input. `resize_model` rewrites the
two input dimensions and the output row count in place (same protobuf varint
length, so no other bytes move), which lets a smaller input such as 320 run
about twice as fast on the CM4.

Only COCO class 0 (person) is used. Inference runs in its own thread on the
newest camera frame, a few times per second, so the camera loop never waits.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger("reachy_sentry.persons")

MODEL_URL = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx"
MODEL_SHA256 = "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d"
MODEL_FILE = "yolox_nano.onnx"
INPUT_SIZE = 416
STRIDES = (8, 16, 32)
PAD_VALUE = 114


@dataclass(frozen=True)
class PersonBox:
    """One person in frame pixels."""

    x: float
    y: float
    w: float
    h: float
    score: float

    def aim(self, width: int, height: int) -> tuple[float, float]:
        """Normalized aim point (−1…1): the box center, raised toward the head."""

        cx = (self.x + self.w / 2.0) / max(1, width) * 2.0 - 1.0
        cy = (self.y + self.h * 0.3) / max(1, height) * 2.0 - 1.0
        return float(np.clip(cx, -1, 1)), float(np.clip(cy, -1, 1))

    def as_list(self) -> list[int]:
        return [int(self.x), int(self.y), int(self.w), int(self.h)]


@dataclass(frozen=True)
class Sighting:
    """The best person in one analysed frame."""

    box: PersonBox
    cx: float
    cy: float
    captured_mono: float
    count: int


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def output_rows(size: int) -> int:
    return sum((size // stride) ** 2 for stride in STRIDES)


def resize_model(data: bytes, size: int) -> bytes:
    """Same model with an input of size×size (a multiple of 32, 160…416)."""

    if size % 32 or not 160 <= size <= INPUT_SIZE:
        raise ValueError("The person model input must be a multiple of 32 between 160 and 416.")
    if size == INPUT_SIZE:
        return data

    def dims(*values: int) -> bytes:
        return b"".join(b"\x0a" + bytes([1 + len(_varint(v))]) + b"\x08" + _varint(v) for v in values)

    old_in, new_in = dims(INPUT_SIZE, INPUT_SIZE), dims(size, size)
    old_out, new_out = dims(output_rows(INPUT_SIZE), 85), dims(output_rows(size), 85)
    if len(old_in) != len(new_in) or len(old_out) != len(new_out):
        raise ValueError("Resizing would change the protobuf layout.")
    if data.count(old_in) != 1 or data.count(old_out) != 1:
        raise ValueError("The model does not have the expected YOLOX-nano shapes.")
    return data.replace(old_in, new_in).replace(old_out, new_out)


def ensure_model(
    directory: Path, size: int = INPUT_SIZE, url: str = MODEL_URL, sha256: str = MODEL_SHA256
) -> Path | None:
    """Return the verified model path for this input size, downloading it once. None when unavailable."""

    directory = Path(directory)
    path = directory / MODEL_FILE
    sized = path if size == INPUT_SIZE else directory / f"yolox_nano_{size}.onnx"
    if sized.is_file() and path.is_file() and _sha256(path) == sha256:
        return sized
    if not (path.is_file() and _sha256(path) == sha256):
        if not _download(path, url, sha256):
            return None
    if sized != path:
        _write(sized, resize_model(path.read_bytes(), size))
    return sized


def _download(path: Path, url: str, sha256: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - fixed https URL
            data = response.read()
    except Exception as exc:  # noqa: BLE001
        log.warning("Person model download failed: %s", exc)
        return False
    if hashlib.sha256(data).hexdigest() != sha256:
        log.error("Person model checksum does not match; not using it")
        return False
    _write(path, data)
    log.info("Person model saved to %s", path)
    return True


def _write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".part")
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def preprocess(frame_bgr: np.ndarray, size: int = INPUT_SIZE) -> tuple[np.ndarray, float]:
    """Letterbox into size×size (BGR, 0…255 floats, no normalization), as YOLOX expects."""

    height, width = frame_bgr.shape[:2]
    ratio = min(size / height, size / width)
    new_w, new_h = max(1, int(width * ratio)), max(1, int(height * ratio))
    resized = np.asarray(Image.fromarray(frame_bgr).resize((new_w, new_h), Image.BILINEAR))
    canvas = np.full((size, size, 3), PAD_VALUE, dtype=np.uint8)
    canvas[:new_h, :new_w] = resized
    tensor = canvas.transpose(2, 0, 1)[None].astype(np.float32)
    return np.ascontiguousarray(tensor), ratio


def _grids(size: int) -> tuple[np.ndarray, np.ndarray]:
    grids, strides = [], []
    for stride in STRIDES:
        cells = size // stride
        ys, xs = np.meshgrid(np.arange(cells), np.arange(cells), indexing="ij")
        grids.append(np.stack((xs, ys), axis=-1).reshape(-1, 2))
        strides.append(np.full((cells * cells, 1), stride))
    return np.concatenate(grids).astype(np.float32), np.concatenate(strides).astype(np.float32)


def decode(
    output: np.ndarray,
    ratio: float,
    size: int = INPUT_SIZE,
    score_threshold: float = 0.45,
    nms_threshold: float = 0.45,
) -> list[PersonBox]:
    """Raw YOLOX head output (N×85) to person boxes in original pixels, after NMS."""

    pred = np.asarray(output, dtype=np.float32).reshape(-1, 85)
    grid, stride = _grids(size)
    if pred.shape[0] != grid.shape[0]:
        raise ValueError(f"Unexpected YOLOX output with {pred.shape[0]} rows")
    scores = pred[:, 4] * pred[:, 5]
    keep = scores >= score_threshold
    if not np.any(keep):
        return []
    pred, scores, grid, stride = pred[keep], scores[keep], grid[keep], stride[keep]
    centers = (pred[:, :2] + grid) * stride
    sizes = np.exp(np.clip(pred[:, 2:4], -10, 10)) * stride
    boxes = np.concatenate((centers - sizes / 2, sizes), axis=1) / ratio
    order = _nms(boxes, scores, nms_threshold)
    return [PersonBox(*map(float, boxes[i]), float(scores[i])) for i in order]


def _nms(boxes: np.ndarray, scores: np.ndarray, threshold: float) -> list[int]:
    x1, y1 = boxes[:, 0], boxes[:, 1]
    x2, y2 = x1 + boxes[:, 2], y1 + boxes[:, 3]
    areas = boxes[:, 2] * boxes[:, 3]
    order = list(np.argsort(-scores))
    keep: list[int] = []
    while order:
        best = order.pop(0)
        keep.append(int(best))
        rest = np.array(order, dtype=np.int64)
        if rest.size == 0:
            break
        w = np.maximum(0, np.minimum(x2[best], x2[rest]) - np.maximum(x1[best], x1[rest]))
        h = np.maximum(0, np.minimum(y2[best], y2[rest]) - np.maximum(y1[best], y1[rest]))
        iou = w * h / np.maximum(1e-6, areas[best] + areas[rest] - w * h)
        order = [int(i) for i, value in zip(rest, iou) if value < threshold]
    return keep


class PersonDetector:
    def __init__(
        self, model_path: Path, threads: int = 1, score_threshold: float = 0.45, size: int = INPUT_SIZE
    ) -> None:
        import onnxruntime as ort

        self.size = int(size)
        options = ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.score_threshold = float(score_threshold)

    def detect(self, frame_bgr: np.ndarray) -> list[PersonBox]:
        tensor, ratio = preprocess(frame_bgr, self.size)
        output = self.session.run(None, {self.input_name: tensor})[0]
        return decode(output, ratio, self.size, score_threshold=self.score_threshold)


class PersonWatcher:
    """Background thread: detect people on the newest still frame.

    `frame_source()` returns (frame, captured_mono) or None. `pace()` returns
    the seconds to wait before the next frame (short while tracking, longer
    while scanning) or None to skip while the head is moving, because a frame
    taken mid-move is blurred and the box would point at an old direction.
    `latest()` gives the newest Sighting (None when nobody was in the newest
    analysed frame) and that frame's capture time.
    """

    def __init__(
        self,
        frame_source,
        model_dir: Path,
        pace=None,
        size: int = 320,
        threads: int = 1,
        score_threshold: float = 0.45,
        min_height_fraction: float = 0.12,
    ) -> None:
        self.frame_source = frame_source
        self.model_dir = Path(model_dir)
        self.pace = pace or (lambda: 1.0)
        self.size = int(size)
        self.threads = int(threads)
        self.score_threshold = float(score_threshold)
        self.min_height_fraction = float(min_height_fraction)
        self.detector: PersonDetector | None = None
        self.error = ""
        self.running = False
        self.inference_ms = 0.0
        self.analysed = 0
        self._latest: Sighting | None = None
        self._analysed_mono = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="person-detect", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._thread = None
        self.running = False

    def latest(self) -> tuple[Sighting | None, float]:
        with self._lock:
            return self._latest, self._analysed_mono

    def status(self) -> dict:
        return {
            "running": self.running,
            "error": self.error,
            "input": self.size,
            "inference_ms": round(self.inference_ms, 1),
            "analysed": self.analysed,
        }

    def _load(self) -> bool:
        try:
            import onnxruntime  # noqa: F401
        except Exception:  # noqa: BLE001
            self.error = "onnxruntime is not installed"
            return False
        try:
            path = ensure_model(self.model_dir, self.size)
        except Exception as exc:  # noqa: BLE001
            path = None
            self.error = f"person model preparation failed: {exc}"
        if path is None:
            self.error = self.error or "person model is not available"
            return False
        try:
            self.detector = PersonDetector(path, self.threads, self.score_threshold, self.size)
        except Exception as exc:  # noqa: BLE001
            self.error = f"person model did not load: {exc}"
            return False
        self.error = ""
        return True

    def analyse(self, frame: np.ndarray, captured: float) -> Sighting | None:
        """Detect on one frame and publish the result."""

        started = time.monotonic()
        try:
            boxes = self.detector.detect(frame) if self.detector else []
        except Exception as exc:  # noqa: BLE001
            self.error = f"detect failed: {exc}"
            log.exception("Person detection failed")
            boxes = []
        self.inference_ms = (time.monotonic() - started) * 1000.0
        self.analysed += 1
        height, width = frame.shape[:2]
        boxes = [box for box in boxes if box.h >= self.min_height_fraction * height]
        sighting = None
        if boxes:
            best = max(boxes, key=lambda box: box.score * box.w * box.h)
            cx, cy = best.aim(width, height)
            sighting = Sighting(best, cx, cy, captured, len(boxes))
        with self._lock:
            self._latest = sighting
            self._analysed_mono = captured
        return sighting

    def _run(self) -> None:
        while not self._stop.is_set() and not self._load():
            log.warning("Person detection unavailable: %s (retrying in 10 min)", self.error)
            self._stop.wait(600)
        last = -1.0
        while not self._stop.is_set():
            self.running = True
            wait = self.pace()
            item = self.frame_source()
            if wait is None or item is None or item[1] == last:
                self._stop.wait(0.1)
                continue
            frame, captured = item
            last = captured
            started = time.monotonic()
            self.analyse(frame, captured)
            self._stop.wait(max(0.05, float(wait) - (time.monotonic() - started)))
