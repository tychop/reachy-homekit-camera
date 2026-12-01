"""Split annex-B H.264 into access units. No assumptions about the encoder beyond start codes."""

from __future__ import annotations

from reachy_homekit_camera.prebuffer import AccessUnit


def _is_vcl(nal: bytes) -> bool:
    if not nal:
        return False
    kind = nal[0] & 0x1F
    return 1 <= kind <= 5


def _kind(nal: bytes) -> int:
    return nal[0] & 0x1F if nal else -1


class AnnexBParser:
    """Groepeert NALs. SPS/PPS vóór een VCL-NAL horen bij die access unit."""

    def __init__(self, fps: float) -> None:
        if fps <= 0:
            raise ValueError("fps moet positief zijn.")
        self.frame_duration = 1.0 / float(fps)
        self._buf = bytearray()
        self._prefix: list[bytes] = []
        self._clock = 0.0

    def feed(self, data: bytes, now: float | None = None) -> list[AccessUnit]:
        if now is not None:
            self._clock = now
        self._buf.extend(data)
        if len(self._buf) > 2_000_000:
            del self._buf[:-4]
        nals, keep = _complete_nals(bytes(self._buf))
        if keep < len(self._buf):
            del self._buf[:keep]
        return self._group(nals)

    def flush(self, now: float | None = None) -> list[AccessUnit]:
        if now is not None:
            self._clock = now
        nals, _keep = _complete_nals(bytes(self._buf), flush=True)
        self._buf.clear()
        return self._group(nals)

    def _group(self, nals: list[bytes]) -> list[AccessUnit]:
        units: list[AccessUnit] = []
        for nal in nals:
            if not nal:
                continue
            if _is_vcl(nal):
                group = self._prefix + [nal]
                self._prefix = []
                sps = next((item for item in group if _kind(item) == 7), None)
                pps = next((item for item in group if _kind(item) == 8), None)
                annex = b"".join(b"\x00\x00\x00\x01" + item for item in group)
                units.append(
                    AccessUnit(
                        annexb=annex,
                        nals=tuple(group),
                        is_keyframe=any(_kind(item) == 5 for item in group),
                        t=self._clock,
                        duration_s=self.frame_duration,
                        sps=sps,
                        pps=pps,
                    )
                )
                self._clock += self.frame_duration
            else:
                self._prefix.append(nal)
        return units


def _start_positions(data: bytes) -> list[int]:
    """Indexes where the NAL payload begins (immediately after the start code)."""

    starts: list[int] = []
    i = 0
    limit = len(data) - 3
    while i < limit:
        if data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 1:
            starts.append(i + 3)
            i += 3
            continue
        i += 1
    return starts


def _complete_nals(data: bytes, flush: bool = False) -> tuple[list[bytes], int]:
    starts = _start_positions(data)
    if not starts:
        return [], 0 if flush else len(data) and 0
    if not flush and len(starts) < 2:
        return [], _code_index(data, starts[0])
    end = len(starts) if flush else len(starts) - 1
    nals: list[bytes] = []
    for index in range(end):
        begin = starts[index]
        stop = _code_index(data, starts[index + 1]) if index + 1 < len(starts) else len(data)
        payload = data[begin:stop]
        if payload:
            nals.append(payload)
    if flush:
        return nals, len(data)
    keep = _code_index(data, starts[end]) if end < len(starts) else len(data)
    return nals, keep


def _code_index(data: bytes, payload_index: int) -> int:
    """Byte index of the start code that belongs to this payload."""

    if payload_index >= 4 and data[payload_index - 4 : payload_index] == b"\x00\x00\x00\x01":
        return payload_index - 4
    return payload_index - 3
