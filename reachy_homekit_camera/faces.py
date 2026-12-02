"""Local faces: enroll, compare, known or unknown.

The default encoder is a cosine on a small gray crop. With OpenCV it first
looks for the largest face (the Haar cascade that ships with OpenCV).
Without OpenCV the code falls back to the center of the picture. That is
enough for the mock and for tests; on the robot, opencv-python-headless is
the detector. No network and no model download.
"""

from __future__ import annotations

import importlib.util
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


def opencv_available() -> bool:
    return importlib.util.find_spec("cv2") is not None


@dataclass
class FaceHit:
    name: str | None
    known: bool
    score: float
    person_id: str | None = None


@dataclass
class Person:
    id: str
    name: str
    embeddings: list[list[float]]
    created: str


class Gallery:
    def __init__(self, path: Path, threshold: float = 0.82, max_samples: int = 5) -> None:
        self.path = path
        self.threshold = threshold
        self.max_samples = max_samples
        self.people: list[Person] = []
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            self.people = []
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.people = [
            Person(
                id=item["id"],
                name=item["name"],
                embeddings=item["embeddings"],
                created=item.get("created") or "",
            )
            for item in raw.get("people", [])
        ]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "people": [
                {
                    "id": person.id,
                    "name": person.name,
                    "embeddings": person.embeddings,
                    "created": person.created,
                }
                for person in self.people
            ]
        }
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def enroll(self, name: str, embedding: list[float]) -> Person:
        clean = name.strip()
        if not clean:
            raise ValueError("A name is required.")
        if not embedding:
            raise ValueError("Empty embedding.")
        existing = next((person for person in self.people if person.name.lower() == clean.lower()), None)
        if existing is None:
            existing = Person(
                id=uuid.uuid4().hex[:12],
                name=clean,
                embeddings=[],
                created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            self.people.append(existing)
        existing.embeddings.append(embedding)
        if len(existing.embeddings) > self.max_samples:
            existing.embeddings = existing.embeddings[-self.max_samples :]
        self.save()
        return existing

    def delete(self, person_id: str) -> bool:
        before = len(self.people)
        self.people = [person for person in self.people if person.id != person_id]
        if len(self.people) == before:
            return False
        self.save()
        return True

    def match(self, embedding: list[float] | None) -> FaceHit:
        if not embedding or not self.people:
            return FaceHit(name=None, known=False, score=0.0)
        best_name = None
        best_id = None
        best = -1.0
        for person in self.people:
            for sample in person.embeddings:
                score = _cosine(embedding, sample)
                if score > best:
                    best = score
                    best_name = person.name
                    best_id = person.id
        if best_name is not None and best >= self.threshold:
            return FaceHit(name=best_name, known=True, score=best, person_id=best_id)
        return FaceHit(name=None, known=False, score=max(0.0, best))

    def public_list(self) -> list[dict]:
        return [
            {"id": person.id, "name": person.name, "samples": len(person.embeddings), "created": person.created}
            for person in self.people
        ]


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return -1.0
    return float(sum(x * y for x, y in zip(a, b)))


def _l2(vector: np.ndarray) -> list[float]:
    flat = vector.astype(np.float64).reshape(-1)
    flat = flat - flat.mean()
    norm = float(np.linalg.norm(flat))
    if norm < 1e-8:
        return flat.tolist()
    return (flat / norm).tolist()


def embed_bgr(frame: np.ndarray, box: tuple[int, int, int, int] | None = None) -> list[float]:
    """16×16 grayscale, L2-normalized, from a BGR crop or the center."""

    height, width = frame.shape[:2]
    if box is None:
        side = min(height, width) // 3
        x0 = max(0, width // 2 - side // 2)
        y0 = max(0, height // 2 - side // 2)
        crop = frame[y0 : y0 + side, x0 : x0 + side]
    else:
        x, y, w, h = box
        x0, y0 = max(0, x), max(0, y)
        crop = frame[y0 : y0 + h, x0 : x0 + w]
    if crop.size == 0:
        crop = frame
    gray = crop[:, :, 0].astype(np.float64) * 0.1 + crop[:, :, 1].astype(np.float64) * 0.6 + crop[:, :, 2].astype(np.float64) * 0.3
    ys = np.linspace(0, gray.shape[0] - 1, 16).astype(np.int32)
    xs = np.linspace(0, gray.shape[1] - 1, 16).astype(np.int32)
    small = gray[ys][:, xs]
    return _l2(small)


class FaceEncoder:
    """Detects one face and builds an embedding. Uses OpenCV when it is installed.

    OpenCV is imported on first use, not at construction, so the app starts
    without it. Haar runs only when embed() is called — enrollment and
    recognition of a detected person — not on every camera frame.
    """

    def __init__(self) -> None:
        self._cascade = None
        self._cv2 = None
        self._loaded = False
        self.detector = "haar" if opencv_available() else "center"

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self.detector != "haar":
            return
        try:
            import cv2

            path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            cascade = cv2.CascadeClassifier(path)
            if cascade.empty():
                self.detector = "center"
                return
            self._cascade = cascade
            self._cv2 = cv2
        except Exception:  # noqa: BLE001 - optional dependency
            self._cascade = None
            self._cv2 = None
            self.detector = "center"

    def embed(self, frame: np.ndarray) -> list[float] | None:
        self._load()
        box = self.detect(frame)
        if self.detector == "haar" and box is None:
            return None
        return embed_bgr(frame, box)

    def detect(self, frame: np.ndarray) -> tuple[int, int, int, int] | None:
        self._load()
        if self._cascade is None or self._cv2 is None:
            return None
        gray = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2GRAY)
        found = self._cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(40, 40))
        if len(found) == 0:
            return None
        x, y, w, h = max(found, key=lambda item: int(item[2]) * int(item[3]))
        return int(x), int(y), int(w), int(h)
