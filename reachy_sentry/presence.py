"""LAN presence and auto-sentry when away.

The robot decides whether someone is home by checking devices listed in the
local config file. This module ships with no home addresses.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

_MAC = re.compile(r"^(?:[0-9a-f]{2}([-:]))(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}$", re.I)


def is_mac(address: str) -> bool:
    return bool(_MAC.match((address or "").strip()))


def normalize_mac(address: str) -> str:
    return (address or "").replace("-", ":").lower()


@dataclass
class PresenceDevice:
    name: str
    address: str


@dataclass
class PresenceSettings:
    auto_sentry: bool = False
    grace_s: float = 300.0
    poll_s: float = 20.0
    devices: list[PresenceDevice] = field(default_factory=list)


class PresenceEngine:
    """Home on the first reply; away only after the grace period with no reply."""

    def __init__(self, grace_s: float = 300.0, now=time.monotonic) -> None:
        self.grace_s = max(0.0, float(grace_s))
        self._now = now
        self.state = "unknown"
        self.last_seen: float | None = None
        self.last_seen_wall: float | None = None
        self.last_device: str | None = None
        self.source: str | None = None
        self.auto_owned: set[str] = set()
        self.started = now()

    def evaluate(
        self,
        reachable: bool,
        *,
        device: str | None = None,
        has_devices: bool = True,
        source: str = "lan",
        now: float | None = None,
        wall: float | None = None,
    ) -> str | None:
        """Apply one observation. Returns a state transition, or None."""

        moment = self._now() if now is None else now
        if source == "lan" and not has_devices:
            return None
        if reachable:
            self.last_seen = moment
            self.last_seen_wall = time.time() if wall is None else wall
            if device:
                self.last_device = device
            self.source = source
            return self._set("home")
        return self._maybe_away(moment, source)

    def set_manual(self, home: bool, now: float | None = None, wall: float | None = None) -> str | None:
        moment = self._now() if now is None else now
        if home:
            return self.evaluate(True, device=None, has_devices=True, source="manual", now=moment, wall=wall)
        self.source = "manual"
        return self._set("away")

    def note_manual_switch(self, which: str) -> None:
        self.auto_owned.discard(which)

    def _maybe_away(self, now: float, source: str) -> str | None:
        reference = self.started if self.last_seen is None else self.last_seen
        if now - reference < self.grace_s:
            return None
        self.source = source
        return self._set("away")

    def _set(self, state: str) -> str | None:
        if self.state == state:
            return None
        self.state = state
        return state

    def public(self, now: float | None = None) -> dict:
        moment = self._now() if now is None else now
        age = None if self.last_seen is None else max(0.0, moment - self.last_seen)
        return {
            "state": self.state,
            "last_seen_age_s": None if age is None else round(age, 1),
            "last_seen": self.last_seen_wall,
            "last_device": self.last_device,
            "source": self.source,
            "auto_owned": sorted(self.auto_owned),
        }


def plan_auto_sentry(engine: PresenceEngine, transition: str | None, switch_on: bool, detection_on: bool) -> dict[str, bool]:
    """Which Sentry/Detection changes away-mode should make, if any."""

    if transition == "away":
        changes: dict[str, bool] = {}
        if not switch_on:
            changes["sentry"] = True
            engine.auto_owned.add("sentry")
        if not detection_on:
            changes["detection"] = True
            engine.auto_owned.add("detection")
        return changes
    if transition == "home":
        changes = {}
        if "sentry" in engine.auto_owned:
            changes["sentry"] = False
            engine.auto_owned.discard("sentry")
        if "detection" in engine.auto_owned:
            changes["detection"] = False
            engine.auto_owned.discard("detection")
        return changes
    return {}


def probe_device(address: str, timeout_s: float = 1.0) -> bool:
    """True when the device answers a ping or is REACHABLE in the neighbor table."""

    target = (address or "").strip()
    if not target:
        return False
    if is_mac(target):
        return mac_is_reachable(target) or _ping_ip_for_mac(target, timeout_s)
    if _ping(target, timeout_s):
        return True
    return host_is_reachable(target)


def _ping(host: str, timeout_s: float) -> bool:
    try:
        wait = max(1, int(timeout_s))
        result = subprocess.run(
            ["ping", "-c", "1", "-W", str(wait), host],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout_s + 1.0,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _neighbor_rows() -> list[str]:
    rows: list[str] = []
    try:
        output = subprocess.run(
            ["ip", "neigh", "show"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if output.returncode == 0 and output.stdout:
            rows.extend(output.stdout.splitlines())
    except (OSError, subprocess.TimeoutExpired):
        pass
    arp = Path("/proc/net/arp")
    if arp.is_file():
        try:
            rows.extend(arp.read_text(encoding="utf-8").splitlines()[1:])
        except OSError:
            pass
    return rows


def _row_is_live(row: str) -> bool:
    lower = row.lower()
    if any(word in lower for word in ("failed", "incomplete", "none")):
        return False
    if any(word in lower for word in ("reachable", "delay", "probe", "stale")):
        # STALE is not a fresh answer; only treat REACHABLE/DELAY/PROBE as live.
        return "stale" not in lower
    # /proc/net/arp: flags 0x2 means a complete entry; still not proof of liveness.
    return False


def mac_is_reachable(mac: str) -> bool:
    needle = normalize_mac(mac)
    alt = needle.replace(":", "-")
    for row in _neighbor_rows():
        lower = row.lower()
        if needle in lower or alt in lower:
            if _row_is_live(row):
                return True
    return False


def host_is_reachable(host: str) -> bool:
    token = host.strip().lower()
    for row in _neighbor_rows():
        if token in row.lower() and _row_is_live(row):
            return True
    return False


def _ping_ip_for_mac(mac: str, timeout_s: float) -> bool:
    needle = normalize_mac(mac)
    for row in _neighbor_rows():
        if needle not in row.lower() and needle.replace(":", "-") not in row.lower():
            continue
        parts = row.split()
        if parts and _looks_like_ip(parts[0]):
            if _ping(parts[0], timeout_s):
                return True
    return False


def _looks_like_ip(value: str) -> bool:
    if ":" in value and any(ch.isalpha() or ch == ":" for ch in value):
        return True
    bits = value.split(".")
    if len(bits) != 4:
        return False
    try:
        return all(0 <= int(bit) <= 255 for bit in bits)
    except ValueError:
        return False


class PresenceWatcher:
    """Background probes; calls on_transition('home'|'away') when the state changes."""

    def __init__(self, settings: PresenceSettings, engine: PresenceEngine, on_transition, prober=probe_device) -> None:
        self.settings = settings
        self.engine = engine
        self._on_transition = on_transition
        self._prober = prober
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="reachy-presence", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def apply_settings(self, settings: PresenceSettings) -> None:
        with self._lock:
            self.settings = settings
            self.engine.grace_s = max(0.0, float(settings.grace_s))

    def _loop(self) -> None:
        # A first pass soon after start, then the configured interval.
        delay = 1.0
        while not self._stop.wait(delay):
            delay = max(5.0, float(self.settings.poll_s))
            try:
                self.poll()
            except Exception:  # noqa: BLE001
                log.exception("Presence probe failed")

    def poll(self) -> str | None:
        with self._lock:
            devices = list(self.settings.devices)
        seen_name = None
        reachable = False
        for device in devices:
            try:
                if self._prober(device.address):
                    reachable = True
                    seen_name = device.name or device.address
                    break
            except Exception:  # noqa: BLE001
                log.debug("Probe failed for a presence device")
        transition = self.engine.evaluate(reachable, device=seen_name, has_devices=bool(devices), source="lan")
        if transition:
            self._on_transition(transition)
        return transition
