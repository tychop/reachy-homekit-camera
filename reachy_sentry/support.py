"""First-start setup the Reachy store does not install.

The store installs the Python package. It does not install a system ffmpeg.
This module downloads a static ffmpeg when the system binary lacks libx264
or SRTP. The Run after reboot switch is the only thing that adds a user
crontab line, and turning it off removes that line. This module does not
change the daemon startup app and does not install a systemd unit.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

log = logging.getLogger("reachy_sentry.support")

# The only reachy_mini_apps entry point, and the name the daemon already starts.
APP_NAME = "reachy_sentry"
CRON_MARKER = "# reachy-sentry-autostart"
SYSTEMD_UNIT_NAME = "reachy-sentry-autostart.service"
SYSTEMD_UNIT_PATH = Path("/etc/systemd/system") / SYSTEMD_UNIT_NAME
FFMPEG_RELEASES = "https://johnvansickle.com/ffmpeg/releases/"
# John Van Sickle's release builds list libx264 and the srtp protocol.
# GPL builds from other publishers often have libx264 but not SRTP.


class SupportError(Exception):
    """Setup could not be finished. The app keeps running."""


def features_from_output(encoders: str, protocols: str) -> bool:
    """True when the ffmpeg text offers the libx264 encoder and the srtp protocol.

    ``srt`` (Haivision SRT) is not SRTP. ``libx264rgb`` is not the encoder this
    app asks for.
    """

    return _has_token(encoders, "libx264") and _has_token(protocols, "srtp")


def _has_token(text: str, token: str) -> bool:
    return any(part == token for line in text.splitlines() for part in line.split())


def ffmpeg_has_x264_and_srtp(binary: str) -> bool:
    try:
        encoders = subprocess.run(
            [binary, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        protocols = subprocess.run(
            [binary, "-hide_banner", "-protocols"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if encoders.returncode != 0 or protocols.returncode != 0:
        return False
    return features_from_output(encoders.stdout, protocols.stdout)


def release_archive_name(machine: str) -> str | None:
    """Static archive for this CPU, or None when we have no build for it."""

    machine = machine.lower()
    if machine in {"aarch64", "arm64"}:
        return "ffmpeg-release-arm64-static.tar.xz"
    if machine in {"x86_64", "amd64"}:
        return "ffmpeg-release-amd64-static.tar.xz"
    return None


def ensure_ffmpeg(
    bin_dir: Path,
    *,
    which=shutil.which,
    probe=ffmpeg_has_x264_and_srtp,
    fetch=None,
) -> Path | None:
    """Return a local ffmpeg to put on PATH, or None when the system one is enough.

    ``fetch`` writes ``bin_dir / "ffmpeg"`` and returns that path. The default
    downloads the static release. A failed download leaves the app without a
    new binary.
    """

    system = which("ffmpeg") if which else None
    if system and probe(system):
        return None
    local = bin_dir / "ffmpeg"
    if local.is_file() and probe(str(local)):
        return local
    bin_dir.mkdir(parents=True, exist_ok=True)
    downloader = fetch or _download_static_ffmpeg
    try:
        fetched = downloader(bin_dir)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not download a static ffmpeg: %s", exc)
        return None
    if fetched and Path(fetched).is_file():
        if probe(str(fetched)):
            return Path(fetched)
        Path(fetched).unlink(missing_ok=True)
    log.warning("No ffmpeg with libx264 and SRTP is available.")
    return None


def prepend_path(directory: Path) -> None:
    prefix = str(directory)
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    if parts and parts[0] == prefix:
        return
    os.environ["PATH"] = prefix + (os.pathsep + current if current else "")


def boot_script(app: str, port: int) -> str:
    """Stdlib script cron runs after boot. It does not import this package."""

    port = int(port)
    return f'''#!/usr/bin/env python3
"""Start Reachy Sentry after a power cycle.

The daemon startup-app hook runs on wake and on an antenna tap. It does not
run when the board boots. This script waits for the daemon and starts the app
when the slot is free. Another running app is left alone.
"""

import json
import time
import urllib.error
import urllib.request

APP = {app!r}
PORT = {port}
BASE = "http://127.0.0.1:" + str(PORT)


def _get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=3) as response:
            return response.read()
    except Exception:
        return b""


def _ready(raw):
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return False
    if isinstance(data, dict) and data.get("ready") is True:
        return True
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, dict) and value.get("ready") is True:
                return True
    return False


for _ in range(90):
    if _ready(_get("/api/daemon/status")):
        break
    time.sleep(2)
else:
    raise SystemExit(1)

time.sleep(5)
for _ in range(5):
    status = _get("/api/apps/current-app-status").strip()
    if status and status != b"null":
        raise SystemExit(0)
    request = urllib.request.Request(
        BASE + "/api/apps/start-app/" + APP,
        data=b"",
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=10).read()
    except urllib.error.HTTPError:
        time.sleep(10)
        continue
    except Exception:
        time.sleep(10)
        continue
    raise SystemExit(0)
raise SystemExit(1)
'''


def _is_reboot_line(line: str) -> bool:
    return CRON_MARKER in line


def crontab_with_boot(existing: str, script: Path, executable: str) -> str:
    """Crontab text with one @reboot line. Every other line is kept."""

    kept = [line for line in existing.splitlines() if not _is_reboot_line(line)]
    while kept and kept[-1] == "":
        kept.pop()
    command = f"@reboot {shlex.quote(executable)} {shlex.quote(str(script))} {CRON_MARKER}"
    kept.append(command)
    return "\n".join(kept) + "\n"


def crontab_without_boot(existing: str) -> str:
    """Crontab text with the Reachy Sentry @reboot line removed. Other lines stay."""

    kept = [line for line in existing.splitlines() if not _is_reboot_line(line)]
    while kept and kept[-1] == "":
        kept.pop()
    if not kept:
        return ""
    return "\n".join(kept) + "\n"


def install_reboot_cron(
    script_path: Path,
    script_text: str,
    *,
    executable: str | None = None,
    read_crontab=None,
    write_crontab=None,
) -> str:
    """Write the boot script and ensure the user crontab points at it.

    Returns ``already`` or ``installed``. Raises SupportError when crontab
    cannot be read or written. Does not call sudo.
    """

    executable = executable or sys.executable
    read_crontab = read_crontab or _read_crontab
    write_crontab = write_crontab or _write_crontab
    script_path.parent.mkdir(parents=True, exist_ok=True)
    current_text = script_path.read_text(encoding="utf-8") if script_path.is_file() else None
    if current_text != script_text:
        script_path.write_text(script_text, encoding="utf-8")
        os.chmod(script_path, 0o755)
    existing = read_crontab()
    desired = crontab_with_boot(existing, script_path, executable)
    if existing == desired:
        return "already"
    write_crontab(desired)
    return "installed"


def systemd_autostart_present(unit_path: Path | None = None, run=None) -> bool:
    """True when the existing boot oneshot is installed. Does not change it."""

    path = SYSTEMD_UNIT_PATH if unit_path is None else unit_path
    if path.is_file():
        return True
    if run is None:
        run = subprocess.run
    try:
        result = run(
            ["systemctl", "is-enabled", SYSTEMD_UNIT_NAME],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    state = (getattr(result, "stdout", "") or "").strip()
    return state in {"enabled", "static", "linked", "alias", "indirect"}


def apply_reboot(
    enabled: bool,
    script_path: Path,
    port: int,
    *,
    executable: str | None = None,
    read_crontab=None,
    write_crontab=None,
) -> str:
    """Create or remove the one marked @reboot line. Does nothing when off and the line is absent."""

    executable = executable or sys.executable
    read_crontab = read_crontab or _read_crontab
    write_crontab = write_crontab or _write_crontab
    existing = read_crontab()
    if not enabled:
        if not any(_is_reboot_line(line) for line in existing.splitlines()):
            return "absent"
        write_crontab(crontab_without_boot(existing))
        return "removed"
    script_text = boot_script(APP_NAME, port)
    script_path.parent.mkdir(parents=True, exist_ok=True)
    current_text = script_path.read_text(encoding="utf-8") if script_path.is_file() else None
    if current_text != script_text:
        script_path.write_text(script_text, encoding="utf-8")
        os.chmod(script_path, 0o755)
    desired = crontab_with_boot(existing, script_path, executable)
    if existing == desired:
        return "already"
    write_crontab(desired)
    return "installed"


def prepare_robot(config) -> None:
    """ffmpeg, and the saved Run after reboot choice. Does not change the daemon startup app."""

    try:
        root = config.data_dir()
    except Exception as exc:  # noqa: BLE001
        log.warning("Robot setup did not finish: %s", exc)
        return
    try:
        binary = ensure_ffmpeg(root / "bin")
        if binary is not None:
            prepend_path(binary.parent)
            log.info("Using ffmpeg at %s", binary)
    except Exception as exc:  # noqa: BLE001
        log.warning("ffmpeg setup did not finish: %s", exc)
    enabled = bool(getattr(getattr(config, "sentry", None), "run_after_reboot", False))
    try:
        outcome = apply_reboot(enabled, root / "reachy-sentry-autostart.py", config.robot.port)
        log.info("Run after reboot is %s (%s)", "on" if enabled else "off", outcome)
    except Exception as exc:  # noqa: BLE001
        log.warning("Run after reboot was not applied: %s", exc)


def _download_static_ffmpeg(bin_dir: Path) -> Path | None:
    name = release_archive_name(platform.machine())
    if name is None:
        log.warning("No static ffmpeg build for %s", platform.machine())
        return None
    url = FFMPEG_RELEASES + name
    log.info("Downloading static ffmpeg from %s", url)
    archive = _urlopen_bytes(url, timeout=180)
    digest = _urlopen_bytes(url + ".md5", timeout=30).decode("utf-8", "replace").split()[0]
    if hashlib.md5(archive).hexdigest() != digest.lower():
        raise SupportError("static ffmpeg checksum did not match")
    binary = _extract_ffmpeg(archive)
    destination = bin_dir / "ffmpeg"
    temporary = bin_dir / "ffmpeg.tmp"
    temporary.write_bytes(binary)
    os.chmod(temporary, 0o755)
    temporary.replace(destination)
    return destination


def _urlopen_bytes(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "ReachySentry"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _extract_ffmpeg(archive: bytes) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:xz") as tar:
        member = None
        for item in tar.getmembers():
            path = Path(item.name)
            if item.issym() or item.islnk() or path.is_absolute() or ".." in path.parts:
                continue
            if path.name == "ffmpeg" and item.isfile():
                member = item
                break
        if member is None:
            raise SupportError("static ffmpeg archive has no ffmpeg binary")
        extracted = tar.extractfile(member)
        if extracted is None:
            raise SupportError("static ffmpeg archive entry is empty")
        return extracted.read()


def _read_crontab() -> str:
    if shutil.which("crontab") is None:
        raise SupportError("crontab is not installed")
    result = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if result.returncode == 0:
        return result.stdout
    err = f"{result.stderr or ''}{result.stdout or ''}"
    if "no crontab" in err.lower():
        return ""
    raise SupportError(err.strip() or "crontab -l failed")


def _write_crontab(text: str) -> None:
    result = subprocess.run(["crontab", "-"], input=text, text=True, capture_output=True)
    if result.returncode != 0:
        raise SupportError((result.stderr or "").strip() or "crontab failed")
