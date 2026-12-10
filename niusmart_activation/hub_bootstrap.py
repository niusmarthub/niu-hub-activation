"""Provision the shared NiuSmart defaults for an activated hub."""

import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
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
BMS_SOURCE = Path("/usr/local/share/niu_bms_ble")
BMS_ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
CONFIG_FLOW = "config/config_entries/flow"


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
    version = re.match(r"(\d+)\.(\d+)\.(\d+)", core_api("config").get("version", ""))
    supports_kiosk = version and tuple(map(int, version.groups())) >= (2026, 10, 1)
    with core_dashboard_session() as call:
        resources = {urlsplit(item["url"]).path for item in call("lovelace/resources/list")}
        missing = [f"/local/niusmart/tablet/niu-{name}-card.js" for name in TABLET_CARDS]
        if supports_kiosk and not any(path.rsplit("/", 1)[-1] == "kiosk-mode.js" for path in resources):
            missing.append("/local/niusmart/tablet/kiosk-mode.js?v=16.0.0")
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


def config_flow_path(flow):
    flow_id = flow.get("flow_id")
    if not isinstance(flow_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", flow_id):
        raise RuntimeError("Identifiant de configuration Home Assistant invalide")
    return f"{CONFIG_FLOW}/{flow_id}"


def discovered_config_flow(domain, source):
    with core_dashboard_session() as call:
        flows = call("config_entries/flow/progress")
    matches = [flow for flow in flows
               if flow.get("handler") == domain and flow.get("context", {}).get("source") == source]
    return core_api(config_flow_path(matches[0])) if len(matches) == 1 else None


def connect_bluetooth_integration(root):
    entries = [row for row in config_entries(root) if row.get("domain") == "bluetooth"]
    if entries:
        if any(row.get("disabled_by") is None for row in entries):
            return True
        if len(entries) == 1 and entries[0].get("disabled_by") == "user":
            with core_dashboard_session() as call:
                result = call("config_entries/disable", entry_id=entries[0]["entry_id"], disabled_by=None)
            return result.get("require_restart") is False
        return False
    flow = discovered_config_flow("bluetooth", "integration_discovery")
    if flow is None:
        flow = core_api(CONFIG_FLOW, b'{"handler":"bluetooth"}')
    if flow.get("type") == "form" and flow.get("step_id") == "single_adapter":
        flow = core_api(config_flow_path(flow), b"{}")
    return flow.get("type") == "create_entry" or flow.get("reason") == "already_configured"


async def bluetooth_adapter_status(enable_if_off=False):
    from asyncio import timeout
    from dbus_fast import BusType, Message, MessageFlag, MessageType, Variant
    from dbus_fast.aio import MessageBus

    try:
        async with timeout(3):
            bus = MessageBus(bus_type=BusType.SYSTEM)
            try:
                await bus.connect()
                reply = await bus.call(Message(
                    destination="org.bluez", path="/",
                    interface="org.freedesktop.DBus.ObjectManager",
                    member="GetManagedObjects",
                    flags=MessageFlag.NONE if enable_if_off else MessageFlag.NO_AUTOSTART,
                ))
                if reply.message_type == MessageType.ERROR:
                    return {"state": {
                        "org.freedesktop.DBus.Error.ServiceUnknown": "bluez_unavailable",
                        "org.freedesktop.DBus.Error.NameHasNoOwner": "bluez_unavailable",
                        "org.freedesktop.DBus.Error.AccessDenied": "access_denied",
                    }.get(reply.error_name, "unavailable")}

                adapters = {}
                for path, interfaces in sorted(reply.body[0].items()):
                    if "org.bluez.Adapter1" in interfaces:
                        powered = interfaces["org.bluez.Adapter1"].get("Powered")
                        adapters[path] = powered.value if powered is not None else None

                recovery = None
                if enable_if_off and len(adapters) == 1:
                    path, powered = next(iter(adapters.items()))
                    if powered is False:
                        result = await bus.call(Message(
                            destination="org.bluez", path=path,
                            interface="org.freedesktop.DBus.Properties",
                            member="Set", signature="ssv",
                            body=["org.bluez.Adapter1", "Powered", Variant("b", True)],
                            flags=MessageFlag.NO_AUTOSTART,
                        ))
                        recovery = "failed" if result.message_type == MessageType.ERROR else "requested"
                return {
                    "state": "detected" if adapters else "no_adapter",
                    "adapters": [{"name": path.rsplit("/", 1)[-1], "powered": powered}
                                 for path, powered in adapters.items()],
                    "recovery": recovery,
                }
            finally:
                bus.disconnect()
    except FileNotFoundError:
        return {"state": "dbus_missing"}
    except PermissionError:
        return {"state": "access_denied"}


def install_bms(root, source=BMS_SOURCE):
    target = root / "custom_components" / "bms_ble"
    if target.exists() or target.is_symlink():
        return False
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as workspace:
        staging = Path(workspace) / "bms_ble"
        shutil.copytree(source, staging)
        if not target.exists() and not target.is_symlink():
            staging.rename(target)
    return True


def configure_bms(root, addresses):
    expected = {address.strip().upper() for address in addresses}
    if not all(BMS_ADDRESS.fullmatch(address) for address in expected):
        raise ValueError("Adresse de batterie Bluetooth invalide")
    enrolled = {str(entry.get("unique_id")).upper() for entry in config_entries(root)
                if entry.get("domain") == "bms_ble"}
    for address in sorted(expected - enrolled):
        try:
            flow = core_api("config/config_entries/flow", b'{"handler":"bms_ble"}')
        except HTTPError as exc:
            if exc.code == 404:
                exc.close()
                return "redémarrage de Home Assistant requis"
            raise
        if flow.get("type") != "form" or flow.get("step_id") != "user":
            return "batteries en attente"
        choices = next((field.get("selector", {}).get("select", {}).get("options", [])
                        for field in flow.get("data_schema", []) if field.get("name") == "address"), [])
        discovered = {item["value"].upper(): item["value"] for item in choices
                      if isinstance(item, dict) and isinstance(item.get("value"), str)}
        flow_path = config_flow_path(flow)
        if address not in discovered:
            # Close a flow that did not find the assigned battery.
            core_api(flow_path, method="DELETE")
            continue
        result = core_api(flow_path, json.dumps({"address": discovered[address]}).encode())
        if result.get("type") == "create_entry" or result.get("reason") == "already_configured":
            enrolled.add(address)
    return "prêt" if expected <= enrolled else "batteries en attente"


def connect_mqtt_integration(root):
    if any(row.get("domain") == "mqtt" for row in config_entries(root)):
        return True
    mqtt_service()  # The existing provisioning worker installs and starts Mosquitto.
    flow = discovered_config_flow("mqtt", "hassio")
    if flow is None:
        flow = core_api(CONFIG_FLOW, b'{"handler":"mqtt"}')
    if flow.get("type") == "menu" and "addon" in flow.get("menu_options", []):
        flow = core_api(config_flow_path(flow), b'{"next_step_id":"addon"}')
    if flow.get("type") == "form" and flow.get("step_id") == "hassio_confirm":
        flow = core_api(config_flow_path(flow), b"{}")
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
