import importlib.util
import os
from pathlib import Path

import numpy as np
import pytest

from reachy_sentry.faces import FaceEncoder, Gallery, embed_bgr, opencv_available
from reachy_sentry.frames import load_image_bgr

# AI-generated frontal portrait of a fictional adult. Not a camera frame.
PORTRAIT = Path(__file__).resolve().parent / "fixtures" / "ai-generated-face.jpg"


def face(kind: str) -> np.ndarray:
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    image[:] = (30, 30, 30)
    if kind == "tycho":
        image[180:300, 250:390] = (190, 150, 120)
        image[200:230, 280:310] = (250, 250, 250)
        image[200:230, 340:370] = (250, 250, 250)
        image[250:270, 300:350] = (40, 30, 30)
    else:
        image[170:320, 220:420] = (40, 40, 180)
        image[180:300, 230:280] = (10, 10, 10)
    return image


def test_gallery_labels_known_and_unknown(tmp_path):
    gallery = Gallery(tmp_path / "faces.json", threshold=0.8)
    gallery.enroll("Tycho", embed_bgr(face("tycho")))
    same = gallery.match(embed_bgr(face("tycho")))
    other = gallery.match(embed_bgr(face("stranger")))
    assert same.known and same.name == "Tycho"
    assert not other.known
    assert gallery.public_list()[0]["name"] == "Tycho"


def test_center_encoder_returns_a_vector_without_detection():
    """The center crop does not ask Haar to find a face in a drawing."""

    encoder = FaceEncoder()
    encoder.detector = "center"
    embedding = encoder.embed(face("drawn"))
    assert embedding is not None and len(embedding) == 256



def test_faces_module_imports_cv2_only_lazily():
    source = Path(__file__).resolve().parents[1] / "reachy_sentry" / "faces.py"
    text = source.read_text(encoding="utf-8")
    header, _, rest = text.partition("class FaceEncoder")
    assert "import cv2" not in header
    assert "import cv2" in rest
    encoder = FaceEncoder()
    if opencv_available():
        assert encoder.detector == "haar"
        assert encoder._loaded is False
    else:
        assert encoder.detector == "center"
        assert encoder.embed(face("tycho")) is not None


@pytest.mark.skipif(not opencv_available(), reason="Haar needs OpenCV")
def test_haar_finds_a_face_in_the_generated_portrait():
    frame = load_image_bgr(str(PORTRAIT))
    encoder = FaceEncoder()
    assert encoder.detector == "haar"
    assert encoder.detect(frame) == (180, 205, 502, 502)
    embedding = encoder.embed(frame)
    assert embedding is not None and len(embedding) == 256


def _local_person_model() -> Path | None:
    """A verified YOLOX-nano already on disk. Never downloads."""

    from reachy_sentry.persons import MODEL_SHA256, _sha256

    names = []
    override = os.environ.get("REACHY_SENTRY_DATA")
    if override:
        names.append(Path(override) / "yolox_nano.onnx")
    names.append(Path.home() / ".local" / "share" / "reachy-sentry" / "yolox_nano.onnx")
    for path in names:
        if path.is_file() and _sha256(path) == MODEL_SHA256:
            return path
    return None


def test_person_detector_finds_the_generated_portrait_when_the_model_is_local():
    if importlib.util.find_spec("onnxruntime") is None:
        pytest.skip("onnxruntime is not installed")
    model = _local_person_model()
    if model is None:
        pytest.skip("YOLOX-nano is not on disk; this test does not download it")
    from reachy_sentry.persons import PersonDetector

    boxes = PersonDetector(model).detect(load_image_bgr(str(PORTRAIT)))
    assert boxes
    assert max(box.score for box in boxes) >= 0.5


def test_haar_embed_requires_a_detected_face_and_uses_that_box():
    encoder = FaceEncoder()
    encoder.detector = "haar"
    encoder._loaded = True
    encoder._cascade = object()
    encoder._cv2 = object()
    encoder.detect = lambda frame: None
    assert encoder.embed(face("tycho")) is None
    encoder.detect = lambda frame: (10, 10, 70, 70)
    vector = encoder.embed(face("tycho"))
    assert vector is not None and len(vector) == 256
    assert vector != embed_bgr(face("tycho"))
