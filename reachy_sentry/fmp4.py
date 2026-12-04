"""Minimal fragmented MP4 for H.264, the container HKSV expects over HDS.

This follows ISO BMFF (ftyp + moov, then moof + mdat). It is not validated
against an Apple home hub; the recording path ends at these bytes.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

TIMESCALE = 90_000
VIDEO_TRACK_ID = 1
AUDIO_TRACK_ID = 2


@dataclass(frozen=True)
class AudioTrack:
    """AAC audio track: AudioSpecificConfig bytes, sample rate in Hz, channel count."""

    config: bytes
    sample_rate: int = 32_000
    channels: int = 1


def box(tag: bytes, payload: bytes) -> bytes:
    if len(tag) != 4:
        raise ValueError(tag)
    return struct.pack(">I4s", 8 + len(payload), tag) + payload


def fullbox(tag: bytes, version: int, flags: int, payload: bytes) -> bytes:
    head = struct.pack(">I", (version << 24) | flags)
    return box(tag, head + payload)


def avcc(sps: bytes, pps: bytes) -> bytes:
    if len(sps) >= 4:
        profile, compat, level = sps[1], sps[2], sps[3]
    else:
        profile, compat, level = 0x42, 0x00, 0x1F
    body = bytes([1, profile, compat, level, 0xFF, 0xE1])
    body += struct.pack(">H", len(sps)) + sps
    body += bytes([1]) + struct.pack(">H", len(pps)) + pps
    return body


def au_to_avcc(nals: tuple[bytes, ...] | list[bytes]) -> bytes:
    out = bytearray()
    for nal in nals:
        out += struct.pack(">I", len(nal))
        out += nal
    return bytes(out)


def _avc1(width: int, height: int, sps: bytes, pps: bytes) -> bytes:
    reserved = b"\x00" * 6
    data_ref = struct.pack(">H", 1)
    visual = struct.pack(">HH", 0, 0) + b"\x00" * 12
    visual += struct.pack(">HH", width, height)
    visual += struct.pack(">II", 0x00480000, 0x00480000)
    visual += struct.pack(">I", 0)
    visual += struct.pack(">H", 1)
    visual += b"\x00" * 32
    visual += struct.pack(">HH", 0x0018, 0xFFFF)
    return box(b"avc1", reserved + data_ref + visual + box(b"avcC", avcc(sps, pps)))


def _esds(config: bytes) -> bytes:
    """MPEG-4 elementary stream descriptor for AAC (object type 0x40)."""

    decoder_specific = bytes([0x05, len(config)]) + config
    decoder_config = bytes([0x04, 13 + len(decoder_specific), 0x40, 0x15]) + b"\x00\x00\x00"
    decoder_config += struct.pack(">II", 0, 0) + decoder_specific
    sl_config = bytes([0x06, 0x01, 0x02])
    es = struct.pack(">HB", AUDIO_TRACK_ID, 0) + decoder_config + sl_config
    return fullbox(b"esds", 0, 0, bytes([0x03, len(es)]) + es)


def _mp4a(config: bytes, sample_rate: int, channels: int) -> bytes:
    body = b"\x00" * 6 + struct.pack(">H", 1)
    body += b"\x00" * 8 + struct.pack(">HHHH", channels, 16, 0, 0)
    body += struct.pack(">I", sample_rate << 16)
    return box(b"mp4a", body + _esds(config))


def _audio_trak(audio: AudioTrack) -> bytes:
    tkhd = fullbox(
        b"tkhd",
        0,
        0x7,
        struct.pack(">II", 0, 0)
        + struct.pack(">I", AUDIO_TRACK_ID)
        + struct.pack(">I", 0)
        + struct.pack(">I", 0)
        + b"\x00" * 8
        + struct.pack(">HHHH", 0, 0, 0x0100, 0)
        + struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
        + struct.pack(">II", 0, 0),
    )
    mdhd = fullbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, audio.sample_rate, 0, 0x55C4, 0))
    hdlr = fullbox(b"hdlr", 0, 0, struct.pack(">I", 0) + b"soun" + b"\x00" * 12 + b"SoundHandler\x00")
    smhd = fullbox(b"smhd", 0, 0, struct.pack(">HH", 0, 0))
    dref = fullbox(b"dref", 0, 0, struct.pack(">I", 1) + fullbox(b"url ", 0, 1, b""))
    stsd = fullbox(
        b"stsd", 0, 0, struct.pack(">I", 1) + _mp4a(audio.config, audio.sample_rate, audio.channels)
    )
    stbl = box(
        b"stbl",
        stsd
        + fullbox(b"stts", 0, 0, struct.pack(">I", 0))
        + fullbox(b"stsc", 0, 0, struct.pack(">I", 0))
        + fullbox(b"stsz", 0, 0, struct.pack(">II", 0, 0))
        + fullbox(b"stco", 0, 0, struct.pack(">I", 0)),
    )
    minf = box(b"minf", smhd + box(b"dinf", dref) + stbl)
    return box(b"trak", tkhd + box(b"mdia", mdhd + hdlr + minf))


def build_init_segment(sps: bytes, pps: bytes, width: int, height: int, audio: AudioTrack | None = None) -> bytes:
    ftyp = box(b"ftyp", b"iso5" + struct.pack(">I", 0) + b"iso5" + b"avc1" + b"mp41")
    mvhd = fullbox(
        b"mvhd",
        0,
        0,
        struct.pack(">IIII", 0, 0, TIMESCALE, 0)
        + struct.pack(">IH", 0x00010000, 0x0100)
        + b"\x00" * 10
        + struct.pack(
            ">9I",
            0x00010000,
            0,
            0,
            0,
            0x00010000,
            0,
            0,
            0,
            0x40000000,
        )
        + b"\x00" * 24
        + struct.pack(">I", 3 if audio else 2),
    )
    tkhd = fullbox(
        b"tkhd",
        0,
        0x7,
        struct.pack(">II", 0, 0)
        + struct.pack(">I", 1)
        + struct.pack(">I", 0)
        + struct.pack(">I", 0)
        + b"\x00" * 8
        + struct.pack(">HHHH", 0, 0, 0, 0)
        + struct.pack(
            ">9I",
            0x00010000,
            0,
            0,
            0,
            0x00010000,
            0,
            0,
            0,
            0x40000000,
        )
        + struct.pack(">II", width << 16, height << 16),
    )
    mdhd = fullbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, TIMESCALE, 0, 0x55C4, 0))
    hdlr = fullbox(b"hdlr", 0, 0, struct.pack(">I", 0) + b"vide" + b"\x00" * 12 + b"VideoHandler\x00")
    vmhd = fullbox(b"vmhd", 0, 1, struct.pack(">HH", 0, 0))
    dref = fullbox(b"dref", 0, 0, struct.pack(">I", 1) + fullbox(b"url ", 0, 1, b""))
    dinf = box(b"dinf", dref)
    stsd = fullbox(b"stsd", 0, 0, struct.pack(">I", 1) + _avc1(width, height, sps, pps))
    stts = fullbox(b"stts", 0, 0, struct.pack(">I", 0))
    stsc = fullbox(b"stsc", 0, 0, struct.pack(">I", 0))
    stsz = fullbox(b"stsz", 0, 0, struct.pack(">II", 0, 0))
    stco = fullbox(b"stco", 0, 0, struct.pack(">I", 0))
    stbl = box(b"stbl", stsd + stts + stsc + stsz + stco)
    minf = box(b"minf", vmhd + dinf + stbl)
    mdia = box(b"mdia", mdhd + hdlr + minf)
    trak = box(b"trak", tkhd + mdia)
    trex = fullbox(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, 0, 0, 0))
    traks = trak
    if audio:
        traks += _audio_trak(audio)
        trex += fullbox(b"trex", 0, 0, struct.pack(">IIIII", AUDIO_TRACK_ID, 1, 0, 0, 0))
    mvex = box(b"mvex", trex)
    moov = box(b"moov", mvhd + traks + mvex)
    return ftyp + moov


@dataclass(frozen=True)
class FrameSample:
    data: bytes
    duration: int
    is_sync: bool


def _traf(track_id: int, base_decode_time: int, samples: list[FrameSample], data_offset: int) -> bytes:
    tfhd = fullbox(b"tfhd", 0, 0x020000, struct.pack(">I", track_id))
    tfdt = fullbox(b"tfdt", 1, 0, struct.pack(">Q", base_decode_time))
    trun_body = struct.pack(">II", len(samples), data_offset)
    for sample in samples:
        flags = 0x02000000 if sample.is_sync else 0x01010000
        trun_body += struct.pack(">III", sample.duration, len(sample.data), flags)
    trun = fullbox(b"trun", 0, 0x701, trun_body)
    return box(b"traf", tfhd + tfdt + trun)


def build_fragment(
    sequence: int,
    base_decode_time: int,
    samples: list[FrameSample],
    audio_base_decode_time: int = 0,
    audio_samples: list[FrameSample] | None = None,
) -> bytes:
    """One moof + mdat. The audio samples (track 2, if any) follow the video samples in the mdat."""

    if not samples:
        return b""
    tracks = [(VIDEO_TRACK_ID, base_decode_time, samples)]
    if audio_samples:
        tracks.append((AUDIO_TRACK_ID, audio_base_decode_time, audio_samples))
    mfhd = fullbox(b"mfhd", 0, 0, struct.pack(">I", sequence))
    # The trun data offsets depend on the moof size, so size it once with zero offsets.
    moof_size = len(box(b"moof", mfhd + b"".join(_traf(t, b, s_, 0) for t, b, s_ in tracks)))
    offset = moof_size + 8
    trafs = b""
    for track_id, base, track_samples in tracks:
        trafs += _traf(track_id, base, track_samples, offset)
        offset += sum(len(sample.data) for sample in track_samples)
    moof = box(b"moof", mfhd + trafs)
    if len(moof) != moof_size:
        raise RuntimeError(f"moof size does not match: {len(moof)} != {moof_size}")
    payload = b"".join(sample.data for _, _, track_samples in tracks for sample in track_samples)
    return moof + box(b"mdat", payload)


def samples_from_units(units, fps: int) -> tuple[list[FrameSample], int]:
    duration = max(1, TIMESCALE // max(1, fps))
    samples = [
        FrameSample(data=au_to_avcc(unit.nals), duration=duration, is_sync=unit.is_keyframe)
        for unit in units
    ]
    return samples, duration * len(samples)


def iter_boxes(data: bytes):
    offset = 0
    while offset + 8 <= len(data):
        size = struct.unpack(">I", data[offset : offset + 4])[0]
        tag = data[offset + 4 : offset + 8]
        if size < 8 or offset + size > len(data):
            break
        yield tag, data[offset + 8 : offset + size]
        offset += size


def walk_boxes(data: bytes, path: tuple[bytes, ...] = ()):
    """Yield (path, payload) for every box, including nested ones."""

    for tag, payload in iter_boxes(data):
        here = path + (tag,)
        yield here, payload
        yield from walk_boxes(payload, here)


def describe_segment(data: bytes) -> dict:
    """Top-level box names, byte length, and the video track size if present."""

    if not data:
        return {"boxes": "", "bytes": 0, "width": None, "height": None}
    tags = [tag.decode("ascii", "replace") for tag, _ in iter_boxes(data)]
    width = height = None
    for path, payload in walk_boxes(data):
        if path and path[-1] == b"tkhd" and len(payload) >= 8:
            # Version-0 tkhd: width and height are 16.16 fixed at the end.
            w = int.from_bytes(payload[-8:-4], "big") >> 16
            h = int.from_bytes(payload[-4:], "big") >> 16
            if w > 0 and h > 0:
                width, height = w, h
                break
    return {"boxes": ",".join(tags), "bytes": len(data), "width": width, "height": height}


def describe_fragment(data: bytes) -> dict:
    """Top-level boxes and per-traf sample counts for one moof+mdat packet."""

    tags = [tag.decode("ascii", "replace") for tag, _ in iter_boxes(data)]
    trafs: list[dict] = []
    for path, payload in walk_boxes(data):
        if not path or len(payload) < 8:
            continue
        name = path[-1]
        if name == b"tfhd":
            trafs.append(
                {
                    "track_id": int.from_bytes(payload[4:8], "big"),
                    "tfhd_flags": int.from_bytes(payload[1:4], "big"),
                }
            )
        elif name == b"tfdt" and trafs:
            if payload[0] == 1 and len(payload) >= 12:
                trafs[-1]["tfdt"] = int.from_bytes(payload[4:12], "big")
            else:
                trafs[-1]["tfdt"] = int.from_bytes(payload[4:8], "big")
        elif name == b"trun" and trafs:
            trafs[-1]["samples"] = int.from_bytes(payload[4:8], "big")
    # ffmpeg (and our muxer) uses track 1 for video and track 2 for audio.
    has_audio = any(int(t.get("track_id") or 0) == AUDIO_TRACK_ID for t in trafs)
    if not has_audio and len(trafs) >= 2:
        has_audio = True
    return {
        "boxes": ",".join(tags),
        "bytes": len(data),
        "traf_count": len(trafs),
        "has_audio_traf": has_audio,
        "trafs": trafs,
    }


def describe_audio_track(data: bytes) -> dict:
    """Sample rate, channels and AAC object type from an init segment, if present."""

    info = {"mp4a": b"mp4a" in data, "esds": b"esds" in data, "sample_rate": None, "channels": None, "aac_object_type": None}
    for path, payload in walk_boxes(data):
        if path and path[-1] == b"mp4a" and len(payload) >= 28:
            # ISO 14496-12 AudioSampleEntry: 6+2 reserved/data-ref, 8 reserved, then channels and rate.
            info["channels"] = int.from_bytes(payload[16:18], "big")
            info["sample_rate"] = int.from_bytes(payload[24:28], "big") >> 16
        if path and path[-1] == b"esds" and len(payload) >= 8:
            cfg = _audio_specific_config(payload)
            if cfg:
                info.update(cfg)
    return info


def _audio_specific_config(esds: bytes) -> dict | None:
    """Pull AAC AudioSpecificConfig from an esds box payload (includes version/flags)."""

    marker = esds.find(b"\x05")
    # The DecoderSpecificInfo tag is 0x05; search after the DecoderConfig tag 0x04 when possible.
    start = 0
    found = None
    while True:
        marker = esds.find(b"\x05", start)
        if marker < 0 or marker + 2 >= len(esds):
            break
        length = esds[marker + 1]
        # length may be a short length (1 byte, high bit clear)
        if length & 0x80:
            start = marker + 1
            continue
        cfg = esds[marker + 2 : marker + 2 + length]
        if len(cfg) >= 2:
            found = cfg
            break
        start = marker + 1
    if not found:
        return None
    bits = int.from_bytes(found[:2], "big")
    object_type = (bits >> 11) & 0x1F
    rate_index = (bits >> 7) & 0x0F
    channels = (bits >> 3) & 0x0F
    rates = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]
    rate = rates[rate_index] if rate_index < len(rates) else None
    return {"aac_object_type": object_type, "sample_rate": rate or None, "channels": channels or None}
