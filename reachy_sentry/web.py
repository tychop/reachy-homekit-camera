"""Local page: status, schedule, faces, and the HomeKit code."""

from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import qrcode

from reachy_sentry.config import ConfigError, replace_schedule, save_config

STATIC = Path(__file__).resolve().parent / "static"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def handle(runtime_holder: dict, method: str, path: str, body: bytes, query: dict | None = None):
    runtime = runtime_holder.get("runtime")
    if path == "/api/status":
        if runtime is None:
            return 200, {"ready": False}, "application/json"
        return 200, runtime.status(), "application/json"
    if path == "/api/motion-log" and method == "GET":
        if runtime is None:
            return 200, {"entries": []}, "application/json"
        try:
            count = int((query or {}).get("n", 500))
        except (TypeError, ValueError) as exc:
            raise ApiError("n must be an integer.") from exc
        return 200, {"entries": runtime.motion.tail(count)}, "application/json"
    if runtime is None:
        raise ApiError("The app is still starting.", 503)
    if path == "/api/snapshot.jpg" and method == "GET":
        return 200, runtime.snapshot_jpeg(), "image/jpeg"
    if path == "/api/homekit/qr.png" and method == "GET":
        status = runtime.status()
        uri = (status.get("homekit") or {}).get("uri")
        if not uri:
            raise ApiError("No setup URI. Already paired, or HomeKit has not started.", 404)
        return 200, _qr_png(uri), "image/png"
    if path == "/api/sentry" and method == "POST":
        payload = _json(body)
        runtime.set_switch(bool(payload.get("on")))
        return 200, {"on": runtime.switch_on}, "application/json"
    if path == "/api/detection" and method == "POST":
        payload = _json(body)
        runtime.set_detection(bool(payload.get("on", True)))
        return 200, {"on": runtime.detection_on}, "application/json"
    if path == "/api/run-after-reboot" and method == "POST":
        payload = _json(body)
        try:
            on = runtime.set_run_after_reboot(bool(payload.get("on")))
        except Exception as exc:  # noqa: BLE001
            raise ApiError(str(exc)) from exc
        return 200, {"on": on}, "application/json"
    if path == "/api/patterns" and method == "POST":
        payload = _json(body)
        try:
            runtime.set_patterns(str(payload.get("on") or ""), str(payload.get("off") or ""))
        except ValueError as exc:
            raise ApiError(str(exc)) from exc
        return 200, {"on": runtime.config.sentry.pattern_on, "off": runtime.config.sentry.pattern_off}, "application/json"
    if path == "/api/view" and method == "POST":
        payload = _json(body)
        try:
            runtime.save_view(str(payload.get("pattern") or "saved-viewpoints"))
        except (RuntimeError, ValueError) as exc:
            raise ApiError(str(exc)) from exc
        return 200, {"ok": True, "patterns": runtime.pattern_names()}, "application/json"
    if path == "/api/schedule" and method == "POST":
        payload = _json(body)
        try:
            replace_schedule(runtime.config, list(payload.get("windows") or []), payload.get("timezone"))
        except ConfigError as exc:
            raise ApiError(str(exc)) from exc
        runtime.controller.settings.schedule = runtime.config.schedule
        save_config(runtime.config)
        return 200, {"ok": True}, "application/json"
    if path == "/api/presence" and method == "POST":
        payload = _json(body)
        if "home" not in payload:
            raise ApiError("Send a JSON body with home set to true or false.")
        return 200, runtime.set_manual_presence(bool(payload.get("home"))), "application/json"
    if path == "/api/presence/config" and method == "POST":
        payload = _json(body)
        try:
            return 200, runtime.replace_presence_settings(payload), "application/json"
        except (ConfigError, TypeError, ValueError) as exc:
            raise ApiError(str(exc)) from exc
    if path == "/api/sensitivity" and method == "POST":
        payload = _json(body)
        value = float(payload.get("value"))
        if not 0.0 <= value <= 1.0:
            raise ApiError("Sensitivity must be between 0 and 1.")
        runtime.config.camera.sensitivity = value
        runtime.controller.settings.sensitivity = value
        save_config(runtime.config)
        return 200, {"value": value}, "application/json"
    if path == "/api/faces" and method == "POST":
        payload = _json(body)
        try:
            person_id = runtime.enroll_current(str(payload.get("name") or ""))
        except RuntimeError as exc:
            raise ApiError(str(exc)) from exc
        except ValueError as exc:
            raise ApiError(str(exc)) from exc
        return 200, {"id": person_id}, "application/json"
    if path.startswith("/api/faces/") and method == "DELETE":
        person_id = path.rsplit("/", 1)[-1]
        if not runtime.gallery.delete(person_id):
            raise ApiError("Unknown face.", 404)
        return 200, {"ok": True}, "application/json"
    if path == "/api/wake" and method == "POST":
        runtime.wake_for_enroll()
        return 200, {"ok": True}, "application/json"
    if path == "/api/test-recording" and method == "POST":
        payload = _json(body)
        seconds = payload.get("seconds", 12)
        try:
            seconds = float(seconds)
        except (TypeError, ValueError) as exc:
            raise ApiError("seconds must be a number.") from exc
        return 200, runtime.start_test_recording(seconds), "application/json"
    if path == "/api/simulate" and method == "POST":
        if not runtime.mock:
            raise ApiError("Simulation exists only in mock mode.")
        payload = _json(body)
        kind = str(payload.get("kind") or "")
        robot = runtime.robot
        if kind == "motion":
            robot.poke_motion()
        elif kind == "left":
            robot.poke_speech(0.4)
        elif kind == "right":
            robot.poke_speech(2.6)
        elif kind == "unknown":
            robot.face = "unknown"
            robot.poke_motion()
        elif kind == "known":
            robot.face = "known"
        else:
            raise ApiError("Unknown simulation.")
        return 200, {"ok": True}, "application/json"
    raise ApiError("Not found.", 404)


def _json(body: bytes) -> dict:
    if not body:
        return {}
    try:
        data = json.loads(body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ApiError("Invalid JSON.") from exc
    if not isinstance(data, dict):
        raise ApiError("Expected a JSON object.")
    return data


def _qr_png(uri: str) -> bytes:
    image = qrcode.make(uri)
    from io import BytesIO

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def mount_fastapi(app, holder: dict) -> None:
    from fastapi import Request, Response
    from fastapi.responses import JSONResponse, StreamingResponse

    async def api(rest: str, request: Request) -> Response:
        body = await request.body()
        try:
            query = {key: values[-1] for key, values in parse_qs(request.url.query).items()}
            status, payload, content_type = handle(holder, request.method, "/api/" + rest, body, query)
        except ApiError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        if content_type == "application/json":
            return JSONResponse(payload, status_code=status)
        return Response(content=payload, media_type=content_type, status_code=status)

    stream_stop = threading.Event()

    def stream():
        def gen():
            while not stream_stop.is_set():
                runtime = holder.get("runtime")
                frame = runtime.snapshot_jpeg() if runtime else b""
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                stream_stop.wait(0.25)

        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    # The specific route goes before the catch-all, or {rest:path} swallows it.
    app.add_api_route("/api/stream.mjpg", stream, methods=["GET"])

    # `from __future__ import annotations` stores this as the string "Request".
    # FastAPI looks that name up in the module globals, does not find it (the
    # import is local here), and then requires ?request= on every call: HTTP 422.
    api.__annotations__["request"] = Request
    app.add_api_route("/api/{rest:path}", api, methods=["GET", "POST", "DELETE"])


class _Handler(BaseHTTPRequestHandler):
    holder: dict = {}
    stop_event: threading.Event = threading.Event()

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch()

    def log_message(self, fmt: str, *args) -> None:
        return

    def _dispatch(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/stream.mjpg":
            self._mjpeg()
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
        if path.startswith("/api/"):
            try:
                status, payload, content_type = handle(self.holder, self.command, path, body, query)
            except ApiError as exc:
                raw = json.dumps({"error": str(exc)}).encode("utf-8")
                self._send(exc.status, raw, "application/json")
                return
            if content_type == "application/json":
                raw = json.dumps(payload).encode("utf-8")
            else:
                raw = payload
            self._send(status, raw, content_type)
            return
        self._static(path)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path: str) -> None:
        if path in {"/", ""}:
            target = (STATIC / "index.html").resolve()
        elif path.startswith("/static/"):
            target = (STATIC / path[len("/static/") :]).resolve()
            if STATIC.resolve() not in target.parents:
                self._send(404, b"not found", "text/plain; charset=utf-8")
                return
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        if not target.is_file():
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), mime)

    def _mjpeg(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        while not self.stop_event.is_set():
            runtime = self.holder.get("runtime")
            frame = runtime.snapshot_jpeg() if runtime else b""
            try:
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                break
            if self.stop_event.wait(0.25):
                break


def serve_http(holder: dict, host: str, port: int, stop_event: threading.Event) -> ThreadingHTTPServer:
    handler = type("ReachyHandler", (_Handler,), {"holder": holder, "stop_event": stop_event})
    server = ThreadingHTTPServer((host, port), handler)
    thread = threading.Thread(target=server.serve_forever, name="reachy-http", daemon=True)
    thread.start()
    return server
