"""Provision the shared NiuSmart defaults after a new hub activation."""

import json
import os
import re
from contextlib import contextmanager
from urllib.parse import urlsplit

import websocket

from hub_homeassistant import core_api
from hub_mqtt import mqtt_service, publish_samples
from hub_tablet import install_cards

DASHBOARDS = (
    ("niusmart-local", "NiuSmart Local", "fr"),
    ("niusmart-local-en", "NiuSmart Local EN", "en"),
)
TABLET_CARDS = ("toilets", "dashboard", "hub", "bottom", "schedules")
INPUT_UNIQUE_ID = re.compile(r"[a-z0-9_-]+_n4dih32_di(0[1-9]|[12][0-9]|3[0-2])")
DEVICE_CODE = re.compile(r"[A-Za-z0-9_-]+")


class CoreCommandError(RuntimeError):
    def __init__(self, code):
        super().__init__("Action Home Assistant refusée")
        self.code = code


@contextmanager
def core_dashboard_session():
    token = os.environ["SUPERVISOR_TOKEN"]
    socket = websocket.create_connection("ws://supervisor/core/websocket", timeout=10)
    try:
        if json.loads(socket.recv()).get("type") != "auth_required":
            raise RuntimeError("Connexion WebSocket Home Assistant indisponible")
        socket.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(socket.recv()).get("type") != "auth_ok":
            raise RuntimeError("Jeton du Supervisor refusé par Home Assistant")

        sequence = 0

        def call(command, **fields):
            nonlocal sequence
            sequence += 1
            socket.send(json.dumps({"id": sequence, "type": command, **fields}))
            result = json.loads(socket.recv())
            if result.get("id") != sequence or result.get("type") != "result":
                raise RuntimeError("Réponse WebSocket Home Assistant inattendue")
            if not result.get("success"):
                raise CoreCommandError((result.get("error") or {}).get("code"))
            return result.get("result")

        yield call
    finally:
        socket.close()


def dashboard_config(title, language):
    cards = [{"type": f"custom:niu-tablet-{name}-card", "lang": language} for name in TABLET_CARDS]
    return {"views": [{"title": title, "path": "hub", "icon": "mdi:toilet", "type": "panel",
                       "cards": [{"type": "vertical-stack", "cards": cards}]}]}


def install_dashboards(root):
    install_cards(root)
    with core_dashboard_session() as call:
        resources = {urlsplit(item["url"]).path for item in call("lovelace/resources/list")}
        missing = [f"/local/niusmart/tablet/niu-{name}-card.js" for name in TABLET_CARDS]
        for url in missing:
            if url not in resources:
                call("lovelace/resources/create", url=url, res_type="module")

        existing = {item["url_path"]: item for item in call("lovelace/dashboards/list") if item.get("url_path")}
        for path, title, language in DASHBOARDS:
            if path not in existing:
                call("lovelace/dashboards/create", url_path=path, title=title,
                     show_in_sidebar=True, icon="mdi:toilet")
            else:
                if existing[path].get("mode") == "yaml":
                    continue
                try:
                    call("lovelace/config", url_path=path)
                    continue
                except CoreCommandError as exc:
                    if exc.code != "config_not_found":
                        raise
            call("lovelace/config/save", url_path=path, config=dashboard_config(title, language))


def config_entries(root):
    path = root / ".storage/core.config_entries"
    return json.loads(path.read_text(encoding="utf-8"))["data"]["entries"] if path.is_file() else []


def connect_mqtt_integration(root):
    if any(row.get("domain") == "mqtt" for row in config_entries(root)):
        return True
    mqtt_service()  # The existing provisioning worker installs and starts Mosquitto.
    flow = core_api("config/config_entries/flow", b'{"handler":"mqtt"}')
    if flow.get("type") == "menu" and "addon" in flow.get("menu_options", []):
        flow_id = flow["flow_id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", flow_id):
            raise RuntimeError("Identifiant de configuration MQTT invalide")
        flow = core_api(f"config/config_entries/flow/{flow_id}", b'{"next_step_id":"addon"}')
    return flow.get("type") == "create_entry" or any(
        row.get("domain") == "mqtt" for row in config_entries(root)
    )


def n4dih32_discovery(hub_id, occupied):
    if not DEVICE_CODE.fullmatch(hub_id):
        raise ValueError("Identifiant MQTT du hub invalide")
    hub = hub_id.lower()
    messages = []
    for index in range(32):
        number = f"{index + 1:02d}"
        if number in occupied:
            continue
        unique_id = f"{hub}_n4dih32_di{number}"
        payload = {
            "name": f"N4DIH32 DI{number}",
            "default_entity_id": f"binary_sensor.n4dih32_di{number}",
            "unique_id": unique_id,
            "state_topic": "niusmart/data",
            "value_template": (
                "{% set values = value_json.get('data', {}).get('N4DIH32_ALL', []) %}"
                f"{{{{ values[{index}] | string if values | length > {index} else 'unknown' }}}}"
            ),
            "payload_on": "1",
            "payload_off": "0",
            "device": {"identifiers": [f"{hub}_ndih432"], "name": "NDIH-432 module"},
        }
        messages.append((f"homeassistant/binary_sensor/{unique_id}/config", json.dumps(payload), True))
    return messages


def install_inputs(root, hub_id):
    path = root / ".storage/core.entity_registry"
    entities = json.loads(path.read_text(encoding="utf-8"))["data"]["entities"] if path.is_file() else []
    # YAML from a restored profile can use an old hub prefix for the same input.
    occupied = set()
    for row in entities:
        if row.get("platform") == "mqtt":
            match = INPUT_UNIQUE_ID.fullmatch(row.get("unique_id") or "")
            if match:
                occupied.add(match[1])
    messages = n4dih32_discovery(hub_id, occupied)
    if messages:
        publish_samples(mqtt_service(), messages)
