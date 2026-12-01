"""Minimal fragmented MP4 for H.264, the container HKSV expects over HDS.

This follows ISO BMFF (ftyp + moov, then moof + mdat). It is not validated
against an Apple home hub; the recording path ends at these bytes.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

TIMESCALE = 90_000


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


def build_init_segment(sps: bytes, pps: bytes, width: int, height: int) -> bytes:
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
        + struct.pack(">I", 2),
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
    mvex = box(b"mvex", trex)
    moov = box(b"moov", mvhd + trak + mvex)
    return ftyp + moov


@dataclass(frozen=True)
class FrameSample:
    data: bytes
    duration: int
    is_sync: bool


def build_fragment(sequence: int, base_decode_time: int, samples: list[FrameSample]) -> bytes:
    if not samples:
        return b""
    sample_count = len(samples)
    # moof = header + mfhd + traf; traf = header + tfhd + tfdt + trun
    mfhd_size = 16
    tfhd_size = 16  # fullbox + track id, flag default-base-is-moof
    tfdt_size = 20  # version 1 + 64-bit time
    trun_size = 8 + 4 + 4 + 4 + sample_count * 12
    traf_size = 8 + tfhd_size + tfdt_size + trun_size
    moof_size = 8 + mfhd_size + traf_size
    data_offset = moof_size + 8

    mfhd = fullbox(b"mfhd", 0, 0, struct.pack(">I", sequence))
    tfhd = fullbox(b"tfhd", 0, 0x020000, struct.pack(">I", 1))
    tfdt = fullbox(b"tfdt", 1, 0, struct.pack(">Q", base_decode_time))
    trun_body = struct.pack(">II", sample_count, data_offset)
    for sample in samples:
        flags = 0x02000000 if sample.is_sync else 0x01010000
        trun_body += struct.pack(">III", sample.duration, len(sample.data), flags)
    trun = fullbox(b"trun", 0, 0x701, trun_body)
    traf = box(b"traf", tfhd + tfdt + trun)
    moof = box(b"moof", mfhd + traf)
    payload = b"".join(sample.data for sample in samples)
    mdat = box(b"mdat", payload)
    if len(moof) != moof_size:
        raise RuntimeError(f"moof size does not match: {len(moof)} != {moof_size}")
    return moof + mdat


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
