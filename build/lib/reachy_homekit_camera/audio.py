"""A short alarm sound, or spoken audio if espeak-ng is present."""

from __future__ import annotations

import math
import shutil
import subprocess
import wave
from pathlib import Path


def write_chirp(path: Path, sample_rate: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for freq, ms in ((880, 120), (0, 40), (660, 160)):
        count = int(sample_rate * ms / 1000)
        for i in range(count):
            if freq == 0:
                sample = 0
            else:
                sample = int(0.4 * 32767 * math.sin(2 * math.pi * freq * i / sample_rate))
            frames += int(sample).to_bytes(2, "little", signed=True)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(bytes(frames))
    return path


def speak_to_wav(text: str, path: Path) -> bool:
    """Write speech with espeak-ng. False if the binary is missing or fails."""

    binary = shutil.which("espeak-ng") or shutil.which("espeak")
    if not binary:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [binary, "-v", "nl", "-s", "150", "-w", str(path), text],
            check=True,
            capture_output=True,
            timeout=8,
        )
    except (subprocess.SubprocessError, OSError):
        return False
    return path.is_file() and path.stat().st_size > 44
