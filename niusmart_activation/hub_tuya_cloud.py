"""Read-only Tuya Cloud fallback through Home Assistant's device/entity registries.

Never use names to associate devices: Tuya identifiers must match the NiuSmart inventory.
The bridge does not send cloud commands or change Home Assistant configuration.
"""
import os
import re
from math import isfinite
from datetime import datetime, timezone

import websocket
from hub_event_queue import check_identity, post_json

INVALID = {"unknown", "unavailable", "none", ""}
CLOUD_MAX_AGE = 1800
CACHE_MAX_AGE = 86400
ALIAS = {
    "va_temperature": ("temperature",),
    "humidity_value": ("humidity",),
    "va_humidity": ("humidity",),
    "battery_percentage": ("battery",),
    "liquid_depth": ("distance", "profondeur"),
    "liquid_level_percent": ("niveau_du_liquide", "liquid_level"),
}


def _ws_request(commands):
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    ws = websocket.create_connection(
        "ws://supervisor/core/websocket", timeout=10,
        http_proxy_host=None,
    )
    try:
        greeting = __import__("json").loads(ws.recv())
        if greeting.get("type") != "auth_required":
            return None
        ws.send(__import__("json").dumps({"type": "auth", "access_token": token}))
        if __import__("json").loads(ws.recv()).get("type") != "auth_ok":
            return None
        results = []
        for index, command in enumerate(commands, 1):
            ws.send(__import__("json").dumps({"id": index, "type": command}))
            response = __import__("json").loads(ws.recv())
            if response.get("id") != index or not response.get("success"):
                return None
            results.append(response.get("result", []))
        return results
    finally:
        ws.close()


def _raw_value(value, dp):
    if value in INVALID:
        return None
    kind = dp.get("type")
    if kind == "Boolean":
        return {"on": True, "off": False}.get(value.lower())
    try:
        numeric = float(value)
        if not __import__("math").isfinite(numeric):
            return None
        scale = dp.get("scale", 0)
        if not isinstance(scale, int) or not 0 <= scale <= 9:
            scale = 0
        return round(numeric * (10 ** scale))
    except (TypeError, ValueError):
        return value if len(value) < 128 else None


def read_cloud_states(feed):
    """Return fresh and cached datapoints for verified Tuya entities."""
    response = _ws_request(["config/device_registry/list", "config/entity_registry/list", "get_states"])
    if response is None:
        return {}, {}
    devices, entities, states = response
    expected = {item["tuya_device_id"]: item for item in feed.get("modules", [])}
    matched = {}
    for device in devices:
        identifiers = device.get("identifiers") or []
        ids = [identifier[1] for identifier in identifiers
               if isinstance(identifier, (list, tuple)) and len(identifier) == 2
               and identifier[0] == "tuya" and identifier[1] in expected]
        if len(ids) == 1:
            matched[device["id"]] = ids[0]
    by_entity = {state.get("entity_id"): state for state in states}
    now = datetime.now(timezone.utc)
    fresh, cached = {}, {}
    reported = {}
    for entity in entities:
        device_id = matched.get(entity.get("device_id"))
        if not device_id or entity.get("platform") != "tuya" or entity.get("disabled_by"):
            continue
        state = by_entity.get(entity.get("entity_id"))
        if not state or str(state.get("state", "")).lower() in INVALID:
            continue
        try:
            timestamp = state.get("last_reported") or state["last_updated"]
            stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            age = (now - stamp).total_seconds()
            if not -60 <= age < CACHE_MAX_AGE:
                continue
        except (KeyError, ValueError, TypeError):
            continue
        module = expected[device_id]
        candidates = []
        uid = str(entity.get("unique_id") or "").lower()
        entity_name = str(entity.get("entity_id") or "").lower()
        device_class = str(entity.get("device_class") or entity.get("original_device_class") or "").lower()
        for dp in module.get("datapoints") or []:
            code = str(dp.get("status_code") or "").lower()
            dp_id = str(dp.get("dp_id") or "")
            if not code or not dp_id.isdigit() or re.fullmatch(r"(?:switch|relay)(?:_\d+)?", code):
                continue
            aliases = ALIAS.get(code, ())
            if uid.endswith(code) or any(uid.endswith(alias) for alias in aliases):
                candidates.append((3, dp))
            elif device_class and device_class in aliases:
                candidates.append((2, dp))
            elif any(entity_name.endswith("_" + alias) for alias in aliases):
                candidates.append((1, dp))
        if not candidates:
            continue
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            continue
        dp = candidates[0][1]
        value = _raw_value(str(state["state"]), dp)
        if value is None:
            continue
        dp_id = str(dp["dp_id"])
        key = device_id, dp_id
        if key in reported and reported[key] >= stamp:
            continue
        reported[key] = stamp
        if age <= CLOUD_MAX_AGE:
            fresh.setdefault(device_id, {})[dp_id] = value
            cached.get(device_id, {}).pop(dp_id, None)
        else:
            cached.setdefault(device_id, {})[dp_id] = value
    return fresh, cached


def read_portal_states(config, feed):
    reply = post_json(config["api_base_url"], config, "hub_tuya_cloud_api.php", {}, timeout=22)
    check_identity(reply, config)
    states = reply.get("states")
    if not isinstance(states, dict):
        raise ValueError("Invalid Smart Life measurement response")
    result = {}
    for module in feed["modules"]:
        device_id = module["tuya_device_id"]
        values = states.get(device_id)
        if not isinstance(values, dict):
            continue
        datapoints = {}
        for dp in module.get("datapoints") or []:
            code = dp.get("status_code")
            dp_id = str(dp.get("dp_id", ""))
            if (not isinstance(code, str) or not dp_id.isdigit()
                    or re.fullmatch(r"(?:switch|relay)(?:_\d+)?", code.lower())):
                continue
            value = values.get(code)
            if (type(value) in (bool, int) or (type(value) is float and isfinite(value))
                    or (isinstance(value, str) and value.lower() not in INVALID and len(value) < 128)):
                datapoints[dp_id] = value
        if datapoints:
            result[device_id] = datapoints
    return result


def read_cloud_sources(config, feed, on_portal_error, *, on_portal_result=None):
    try:
        portal = read_portal_states(config, feed)
    except (OSError, RuntimeError, ValueError) as exc:
        on_portal_error(exc)
        portal = {}
    else:
        if on_portal_result:
            on_portal_result(len(portal))
    if len(portal) == len(feed["modules"]):
        return portal, {}
    try:
        fresh, cached = read_cloud_states(feed)
    except (OSError, websocket.WebSocketException, ValueError):
        if not portal:
            raise
        return portal, {}
    return {**fresh, **portal}, cached
