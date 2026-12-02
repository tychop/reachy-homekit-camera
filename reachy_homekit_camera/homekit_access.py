"""Log every HomeKit read and write of the recording, operating-mode and data-stream services."""

from __future__ import annotations

import base64
import contextvars
import hashlib
import logging
import time
from typing import Any

from pyhap.hap_handler import HAPServerHandler

log = logging.getLogger("reachy_guard.homekit")

# These are the services the Home hub uses to set up HomeKit Secure Video.
WATCHED_SERVICES = frozenset(
    {
        "CameraRecordingManagement",
        "CameraOperatingMode",
        "DataStreamTransportManagement",
    }
)

# How many recent events /api/status keeps (the journal has every one).
MAX_EVENTS = 40

_current_client: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "reachy_hap_client", default=None
)
_handlers_wrapped = False


def describe_value(value: Any) -> dict:
    """A short, safe summary of a characteristic value (no raw secrets beyond a hash)."""

    info: dict[str, Any] = {
        "kind": type(value).__name__,
        "decoded_ok": None,
        "double_encoded": False,
        "bytes": None,
        "sha256": None,
        "prefix": None,
    }
    if value is None:
        info["kind"] = "null"
        return info
    if isinstance(value, bool):
        info["kind"] = "bool"
        info["prefix"] = str(value)
        return info
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        info["kind"] = "number"
        info["prefix"] = str(value)
        return info
    if isinstance(value, bytes):
        raw = value
        text = None
    else:
        text = value if isinstance(value, str) else str(value)
        try:
            raw = base64.b64decode(text, validate=False)
        except Exception:  # noqa: BLE001
            info["kind"] = "string"
            info["bytes"] = len(text.encode("utf-8", "replace"))
            info["prefix"] = text[:32]
            return info
        # A short or non-TLV string that just happens to be valid base64 stays a string
        # unless it decodes to a TLV starting with a known type.
        if len(raw) < 3 or (raw and raw[0] not in {0x01, 0x02, 0x03}):
            # Still report the decode so a double-encoded offer is visible.
            if _looks_like_base64(raw):
                info["kind"] = "tlv8"
                info["decoded_ok"] = True
                info["double_encoded"] = True
                info["bytes"] = len(raw)
                info["sha256"] = hashlib.sha256(raw).hexdigest()
                info["prefix"] = raw[:16].hex()
                return info
            info["kind"] = "string"
            info["bytes"] = len(text)
            info["prefix"] = text[:32]
            return info
    info["kind"] = "tlv8"
    info["decoded_ok"] = True
    info["bytes"] = len(raw)
    info["sha256"] = hashlib.sha256(raw).hexdigest()
    info["prefix"] = raw[:16].hex()
    info["double_encoded"] = _looks_like_base64(raw)
    return info


def _looks_like_base64(raw: bytes) -> bool:
    if len(raw) < 8:
        return False
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return False
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\n\r")
    if not text or any(ch not in allowed for ch in text.strip()):
        return False
    try:
        inner = base64.b64decode(text, validate=False)
    except Exception:  # noqa: BLE001
        return False
    return len(inner) >= 3 and inner[0] in {0x01, 0x02, 0x03}


class AccessLog:
    """Counters and a short ring of recent characteristic access."""

    def __init__(self) -> None:
        self.reads: dict[str, int] = {}
        self.writes: dict[str, int] = {}
        self.events: list[dict] = []
        self.hds: list[dict] = []

    def note(
        self,
        action: str,
        service: str,
        characteristic: str,
        value: Any = None,
        via: str = "characteristics",
        host: str | None = None,
        pairing: str | None = None,
        ev: Any = None,
        has_value: bool | None = None,
    ) -> dict:
        key = f"{service}.{characteristic}"
        counts = self.reads if action == "read" else self.writes
        counts[key] = counts.get(key, 0) + 1
        summary = describe_value(value)
        event = {
            "at": time.time(),
            "action": action,
            "via": via,
            "service": service,
            "characteristic": characteristic,
            "host": host,
            "pairing": pairing,
            "ev": ev,
            "has_value": has_value if has_value is not None else value is not None,
            **{k: summary[k] for k in ("kind", "decoded_ok", "double_encoded", "bytes", "sha256", "prefix")},
        }
        self.events.append(event)
        if len(self.events) > MAX_EVENTS:
            self.events = self.events[-MAX_EVENTS:]
        if summary.get("double_encoded"):
            log.warning(
                "HomeKit %s %s.%s from %s (%s) via %s looks double-encoded (%s bytes, sha256=%s)",
                action,
                service,
                characteristic,
                host or "unknown",
                pairing or "unknown",
                via,
                summary.get("bytes"),
                summary.get("sha256"),
            )
        else:
            kind = "subscribe" if action == "write" and not event["has_value"] else action
            log.info(
                "HomeKit %s %s.%s from %s (%s) via %s ev=%s has_value=%s: %s %s bytes sha256=%s prefix=%s",
                kind,
                service,
                characteristic,
                host or "unknown",
                pairing or "unknown",
                via,
                ev,
                event["has_value"],
                summary.get("kind"),
                summary.get("bytes"),
                summary.get("sha256"),
                summary.get("prefix"),
            )
        return event

    def note_hds(self, event: str, **fields: Any) -> dict:
        """One HomeKit Data Stream recording-protocol event (open, data, close, ack)."""

        record = {"at": time.time(), "event": event, **{k: v for k, v in fields.items() if v is not None}}
        self.hds.append(record)
        if len(self.hds) > MAX_EVENTS:
            self.hds = self.hds[-MAX_EVENTS:]
        detail = " ".join(f"{k}={record[k]}" for k in record if k not in {"at", "event"})
        log.info("HDS %s %s", event, detail)
        return record

    def as_dict(self) -> dict:
        return {
            "reads": dict(self.reads),
            "writes": dict(self.writes),
            "last": list(self.events[-10:]),
            "hds": list(self.hds[-20:]),
        }


def client_info() -> tuple[str | None, str | None]:
    current = _current_client.get()
    if not current:
        return None, None
    address = current.get("address")
    host = address[0] if isinstance(address, (tuple, list)) and address else None
    return host, current.get("uuid")


def set_client(address: Any, uuid: Any) -> contextvars.Token:
    value = {
        "address": address,
        "uuid": str(uuid) if uuid else None,
    }
    return _current_client.set(value)


def _wrap_handlers() -> None:
    global _handlers_wrapped
    if _handlers_wrapped:
        return

    def wrap(method):
        def wrapped(self, *args, **kwargs):
            token = set_client(getattr(self, "client_address", None), getattr(self, "client_uuid", None))
            try:
                return method(self, *args, **kwargs)
            finally:
                _current_client.reset(token)

        return wrapped

    HAPServerHandler.handle_get_characteristics = wrap(HAPServerHandler.handle_get_characteristics)
    HAPServerHandler.handle_set_characteristics = wrap(HAPServerHandler.handle_set_characteristics)
    HAPServerHandler.handle_accessories = wrap(HAPServerHandler.handle_accessories)
    _handlers_wrapped = True


def _iid_map(driver) -> dict[tuple[int, int], tuple[str, str]]:
    """Map (aid, iid) to (service name, characteristic name) for watched services."""

    mapping: dict[tuple[int, int], tuple[str, str]] = {}
    accessory = getattr(driver, "accessory", None)
    accessories = [accessory]
    if accessory is not None and hasattr(accessory, "accessories"):
        accessories.extend(accessory.accessories.values())
    for item in accessories:
        if item is None:
            continue
        aid = item.aid
        for service in getattr(item, "services", []):
            name = getattr(service, "display_name", "")
            if name not in WATCHED_SERVICES:
                continue
            for char in service.characteristics:
                iid = item.iid_manager.get_iid(char)
                if iid is not None and aid is not None:
                    mapping[(aid, iid)] = (name, char.display_name)
    return mapping


def install(driver, camera) -> None:
    """Wrap the driver's characteristic and accessory reads/writes so the camera can log them."""

    _wrap_handlers()
    if getattr(driver.get_characteristics, "_reachy_logged", False):
        return

    access: AccessLog = camera.access_log
    original_get = driver.get_characteristics
    original_set = driver.set_characteristics
    original_accessories = driver.get_accessories

    def get_characteristics(char_ids, *args, **kwargs):
        response = original_get(char_ids, *args, **kwargs)
        host, pairing = client_info()
        known = _iid_map(driver)
        for item in response.get("characteristics") or []:
            key = (item.get("aid"), item.get("iid"))
            if key not in known:
                continue
            service, name = known[key]
            access.note("read", service, name, item.get("value"), via="characteristics", host=host, pairing=pairing)
        return response

    def set_characteristics(chars_query, client_addr, *args, **kwargs):
        host, pairing = client_info()
        if host is None and client_addr:
            host = client_addr[0] if isinstance(client_addr, (tuple, list)) else str(client_addr)
        known = _iid_map(driver)
        for item in (chars_query or {}).get("characteristics") or []:
            key = (item.get("aid"), item.get("iid"))
            if key not in known:
                continue
            service, name = known[key]
            access.note(
                "write",
                service,
                name,
                item.get("value"),
                via="characteristics",
                host=host,
                pairing=pairing,
                ev=item.get("ev"),
                has_value="value" in item,
            )
        return original_set(chars_query, client_addr, *args, **kwargs)

    def get_accessories(*args, **kwargs):
        response = original_accessories(*args, **kwargs)
        include_value = True
        if args:
            include_value = bool(args[0])
        include_value = kwargs.get("include_value", include_value)
        if include_value:
            host, pairing = client_info()
            known = _iid_map(driver)
            for accessory in response.get("accessories") or []:
                aid = accessory.get("aid")
                for service in accessory.get("services") or []:
                    for char in service.get("characteristics") or []:
                        key = (aid, char.get("iid"))
                        if key not in known:
                            continue
                        service_name, name = known[key]
                        access.note(
                            "read",
                            service_name,
                            name,
                            char.get("value"),
                            via="accessories",
                            host=host,
                            pairing=pairing,
                        )
        return response

    get_characteristics._reachy_logged = True  # type: ignore[attr-defined]
    driver.get_characteristics = get_characteristics
    driver.set_characteristics = set_characteristics
    driver.get_accessories = get_accessories
    install_hds_log(camera.access_log)


def _hds_host(connection: Any) -> str | None:
    transport = getattr(connection, "_transport", None)
    if transport is None:
        return None
    try:
        peer = transport.get_extra_info("peername")
    except Exception:  # noqa: BLE001
        return None
    if isinstance(peer, (tuple, list)) and peer:
        return str(peer[0])
    return None


def _reason_name(value: Any) -> Any:
    if value is None:
        return None
    try:
        from pyhap.hds_recording import RecordingReason

        return RecordingReason(int(value)).name
    except Exception:  # noqa: BLE001
        return value


def _box_names(data: bytes) -> dict:
    from reachy_homekit_camera.fmp4 import describe_segment

    return describe_segment(data)


_hds_wrapped = False


def install_hds_log(access_log: AccessLog) -> None:
    """Wrap HAP-python's dataSend handlers so the journal and /api/status see the HDS flow."""

    global _hds_wrapped
    from pyhap.hds_recording import RecordingStreamManager

    RecordingStreamManager._reachy_access_log = access_log  # type: ignore[attr-defined]
    if _hds_wrapped:
        return
    _hds_wrapped = True

    def log_for(manager) -> AccessLog | None:
        return getattr(manager, "_reachy_access_log", None) or getattr(
            RecordingStreamManager, "_reachy_access_log", None
        )

    orig_open = RecordingStreamManager._handle_open
    orig_close = RecordingStreamManager._handle_close
    orig_ack = RecordingStreamManager._handle_ack
    orig_send = RecordingStreamManager._send_fragment
    orig_stop = RecordingStreamManager._stop

    def handle_open(self, message):
        body = message.message if isinstance(message.message, dict) else {}
        sink = log_for(self)
        if sink is not None:
            sink.note_hds(
                "open",
                host=_hds_host(self._connection),
                stream_id=body.get("streamId"),
                type=body.get("type"),
                target=body.get("target"),
                request_id=getattr(message, "id", None),
            )
        status, payload = orig_open(self, message)
        if sink is not None:
            reason = payload.get("status") if isinstance(payload, dict) else None
            sink.note_hds(
                "open_response",
                host=_hds_host(self._connection),
                stream_id=body.get("streamId") or self._stream_id,
                status=status,
                reason=_reason_name(reason) if status not in (0, None) else None,
                accepted=status == 0,
            )
        return status, payload

    def handle_close(self, message):
        body = message.message if isinstance(message.message, dict) else {}
        sink = log_for(self)
        if sink is not None and self._is_current_stream(message):
            sink.note_hds(
                "close",
                host=_hds_host(self._connection),
                stream_id=body.get("streamId"),
                reason=_reason_name(body.get("reason")),
                reason_code=body.get("reason"),
                status=body.get("status"),
                by="hub",
            )
        return orig_close(self, message)

    def handle_ack(self, message):
        body = message.message if isinstance(message.message, dict) else {}
        sink = log_for(self)
        if sink is not None and self._is_current_stream(message):
            sink.note_hds(
                "ack",
                host=_hds_host(self._connection),
                stream_id=body.get("streamId"),
                by="hub",
            )
        return orig_ack(self, message)

    async def send_fragment(self, fragment, sequence_number, initialization, is_last):
        sink = log_for(self)
        if sink is not None:
            info = _box_names(fragment)
            sink.note_hds(
                "data",
                host=_hds_host(self._connection),
                stream_id=self._stream_id,
                data_type="mediaInitialization" if initialization else "mediaFragment",
                data_sequence=sequence_number,
                data_total_size=len(fragment),
                is_last=bool(is_last),
                boxes=info.get("boxes"),
                width=info.get("width"),
                height=info.get("height"),
                end_of_stream=bool(is_last),
            )
        return await orig_send(self, fragment, sequence_number, initialization, is_last)

    def stop(self):
        was_streaming = self.streaming
        stream_id = self._stream_id
        result = orig_stop(self)
        sink = log_for(self)
        # A connection drop stops the stream without a dataSend.close from the hub.
        if sink is not None and was_streaming and self._closed:
            last = sink.hds[-1] if sink.hds else {}
            if last.get("event") not in {"close", "ack", "connection_close"} or last.get("stream_id") != stream_id:
                sink.note_hds(
                    "connection_close",
                    host=_hds_host(self._connection),
                    stream_id=stream_id,
                    by="connection",
                )
        return result

    RecordingStreamManager._handle_open = handle_open
    RecordingStreamManager._handle_close = handle_close
    RecordingStreamManager._handle_ack = handle_ack
    RecordingStreamManager._send_fragment = send_fragment
    RecordingStreamManager._stop = stop
