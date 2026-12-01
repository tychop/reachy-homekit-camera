from reachy_homekit_camera.fmp4 import build_fragment, build_init_segment, iter_boxes
from reachy_homekit_camera.fmp4 import FrameSample
from reachy_homekit_camera.nal import AnnexBParser


def annex(*nals: bytes) -> bytes:
    return b"".join(b"\x00\x00\x00\x01" + nal for nal in nals)


def test_annex_b_groups_parameter_sets_with_the_keyframe():
    parser = AnnexBParser(fps=8)
    data = annex(b"\x67\x42\x00\x1e", b"\x68\xce", b"\x65\x88", b"\x41\x9a")
    units = parser.feed(data)
    units += parser.flush()
    assert len(units) == 2
    assert units[0].is_keyframe and units[0].sps.startswith(b"\x67")
    assert units[0].pps.startswith(b"\x68")
    assert not units[1].is_keyframe


def test_fragment_boxes_and_sample_bytes():
    sps = b"\x67\x42\x00\x1e\xab"
    pps = b"\x68\xce\x06"
    init = build_init_segment(sps, pps, 640, 480)
    tags = [tag for tag, _ in iter_boxes(init)]
    assert tags[:2] == [b"ftyp", b"moov"]
    sample = FrameSample(data=b"\x00\x00\x00\x01", duration=3000, is_sync=True)
    fragment = build_fragment(1, 0, [sample])
    boxes = list(iter_boxes(fragment))
    assert [tag for tag, _ in boxes] == [b"moof", b"mdat"]
    assert boxes[1][1] == sample.data
