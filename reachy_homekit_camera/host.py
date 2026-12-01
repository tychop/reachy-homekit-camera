"""Host choice: localhost on the robot, otherwise mDNS, otherwise the documented fallbacks."""

from __future__ import annotations

import os
import socket
import urllib.error
import urllib.request

from reachy_homekit_camera.legacy import previous_env

DEFAULT_HOST = "reachy-mini.local"
DOCUMENTED_FALLBACKS = ("reachy-mini.home", "reachy-mini.local")
OVERRIDE_ENV = "REACHY_GUARD_HOST"


def candidate_hosts(
    host: str = DEFAULT_HOST,
    fallbacks: tuple[str, ...] | list[str] = DOCUMENTED_FALLBACKS,
    prefer_localhost: bool = True,
    override: str | None = None,
) -> list[str]:
    """Order in which we look for a daemon.

    An explicit override (flag or environment) skips the list. Otherwise
    127.0.0.1 comes first, so an app on the robot does not depend on an
    mDNS hairpin, then `reachy-mini.local`, then the fallbacks.
    """

    forced = (override or "").strip() or os.environ.get(OVERRIDE_ENV, "").strip() or os.environ.get(previous_env("HOST"), "").strip()
    if forced:
        return [forced]
    ordered: list[str] = []
    if prefer_localhost:
        ordered.append("127.0.0.1")
    for item in (host, *fallbacks):
        text = str(item).strip()
        if text and text not in ordered:
            ordered.append(text)
    return ordered


def probe_daemon(host: str, port: int = 8000, timeout: float = 0.6) -> bool:
    """True when `/api/daemon/status` answers on this host."""

    url = f"http://{host}:{port}/api/daemon/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= getattr(response, "status", 0) < 300
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def resolve_host(
    candidates: list[str],
    probe=probe_daemon,
    port: int = 8000,
) -> str:
    """The first candidate for which `probe` is true, otherwise the first candidate."""

    if not candidates:
        return DEFAULT_HOST
    for host in candidates:
        timeout = 0.4 if host in {"127.0.0.1", "localhost"} else 1.0
        try:
            ok = probe(host, port, timeout) if _accepts_timeout(probe) else probe(host)
        except TypeError:
            ok = probe(host)
        if ok:
            return host
    return candidates[0]


def _accepts_timeout(probe) -> bool:
    return getattr(probe, "__code__", None) is not None and probe.__code__.co_argcount >= 3


def connection_mode_for(host: str) -> str:
    """SDK `connection_mode` for a chosen host."""

    if host in {"127.0.0.1", "localhost"}:
        return "localhost_only"
    return "network"


def tcp_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
