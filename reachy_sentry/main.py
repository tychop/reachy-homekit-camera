"""Reachy Mini app: HomeKit camera, schedule, and guarding."""

from __future__ import annotations

import logging
import threading

from reachy_sentry.config import AppConfig
from reachy_sentry.host import connection_mode_for, resolve_host
from reachy_sentry.runtime import Runtime
from reachy_sentry.web import mount_fastapi, serve_http

log = logging.getLogger("reachy_sentry")

try:
    from reachy_mini import ReachyMini, ReachyMiniApp

    HAS_SDK = True
except ImportError:  # the app also runs without a robot, via --mock
    HAS_SDK = False
    ReachyMini = None

    class ReachyMiniApp:  # type: ignore[no-redef]
        custom_app_url = None

        def __init__(self, running_on_wireless: bool = False) -> None:
            self.stop_event = threading.Event()
            self.settings_app = None
            self.media_backend = "default"
            self.logger = logging.getLogger("reachy_sentry")


class ReachySentry(ReachyMiniApp):
    """Daemon entry point. `python -m reachy_sentry.main` calls wrapped_run."""

    # Quoted literal. The daemon reads this from the file; an f-string does not match.
    custom_app_url: str | None = "http://0.0.0.0:8091"

    def __init__(self, config: AppConfig | None = None, running_on_wireless: bool = False) -> None:
        from reachy_sentry.config import load_config

        self.config = config or load_config()
        self.holder: dict = {}
        self.resolved_host = ""
        if HAS_SDK:
            super().__init__(running_on_wireless=running_on_wireless)
            if self.settings_app is not None:
                mount_fastapi(self.settings_app, self.holder)
        else:
            ReachyMiniApp.__init__(self, running_on_wireless=running_on_wireless)

    def run(self, reachy_mini, stop_event: threading.Event) -> None:
        from reachy_sentry.robot import SdkRobot

        host = self.resolved_host or _resolve(self.config, None)
        robot = SdkRobot(reachy_mini, f"http://{host}:{self.config.robot.port}")
        launch(self.config, robot, stop_event, own_http=False, holder=self.holder)

    def wrapped_run(self) -> None:
        if not HAS_SDK:
            raise SystemExit(
                "reachy_mini is not installed. On a computer without the robot: "
                "python -m reachy_sentry --mock"
            )
        from reachy_sentry.support import prepare_robot

        prepare_robot(self.config)
        self.resolved_host = _resolve(self.config, None)
        log.info("Daemon host %s (%s)", self.resolved_host, connection_mode_for(self.resolved_host))
        server_thread = _start_settings_server(self)
        try:
            with ReachyMini(
                host=self.resolved_host,
                port=self.config.robot.port,
                connection_mode=connection_mode_for(self.resolved_host),
                media_backend=self.media_backend,
                automatic_body_yaw=True,
            ) as reachy_mini:
                self.run(reachy_mini, self.stop_event)
        finally:
            self.stop_event.set()
            if server_thread is not None:
                server_thread.join(timeout=5)


def _resolve(config: AppConfig, override: str | None) -> str:
    from reachy_sentry.host import candidate_hosts

    candidates = candidate_hosts(
        config.robot.host,
        config.robot.fallbacks,
        config.robot.prefer_localhost,
        override,
    )
    host = resolve_host(candidates, port=config.robot.port)
    log.info("Robot candidates %s -> %s", candidates, host)
    return host


def _start_settings_server(app: ReachySentry) -> threading.Thread | None:
    if app.settings_app is None:
        return None
    import uvicorn
    from urllib.parse import urlparse

    parsed = urlparse(app.custom_app_url)
    server = uvicorn.Server(uvicorn.Config(app.settings_app, host=parsed.hostname, port=parsed.port))

    def run() -> None:
        worker = threading.Thread(target=server.run, name="reachy-uvicorn", daemon=True)
        worker.start()
        app.stop_event.wait()
        server.should_exit = True
        worker.join(timeout=3)

    thread = threading.Thread(target=run, name="reachy-settings", daemon=True)
    thread.start()
    return thread


def advertise_ip(config: AppConfig) -> str:
    if config.homekit.advertise_ip:
        return str(config.homekit.advertise_ip)
    try:
        from pyhap import util

        return str(util.get_local_address())
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def launch(config: AppConfig, robot, stop: threading.Event, own_http: bool, holder: dict) -> None:
    runtime = Runtime(config, robot, stop, advertise_ip(config))
    holder["runtime"] = runtime
    server = None
    if own_http:
        server = serve_http(holder, config.web.host, config.web.port, stop)
        log.info("Page at http://%s:%s", config.web.host, config.web.port)
    runtime.start_background()
    try:
        runtime.run_homekit()
    finally:
        runtime.close()
        if server is not None:
            server.shutdown()


def run_mock(config: AppConfig) -> None:
    from reachy_sentry.robot import MockRobot

    stop = threading.Event()
    robot = MockRobot(config.camera.width, config.camera.height)
    launch(config, robot, stop, own_http=True, holder={})


if __name__ == "__main__":
    from reachy_sentry.cli import main

    main()
