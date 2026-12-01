import numpy as np

from reachy_homekit_camera.faces import FaceEncoder, Gallery, embed_bgr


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


def test_center_encoder_returns_a_vector_without_opencv():
    encoder = FaceEncoder()
    embedding = encoder.embed(face("tycho"))
    assert embedding is not None and len(embedding) == 256
